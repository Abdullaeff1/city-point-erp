"""Təsdiqlənmiş alışlar — Finance work queue derived from Management approvals.

Source of truth is the existing ``procurement.commitment`` ``ApprovalRequest``
(APPROVED, priced, verified monetary basis). Nothing is stored here: queue
membership, supplier allocations, PO/receipt/invoice/payment state are read
from the existing procurement, AP invoice and settlement records on every call.
A notification is only a pointer to this queue and never a source of membership.

Read-only: this module never creates a PO, receipt, invoice, liability,
payment or journal entry.

Closure rules reused (no new business rules):
* ``PRLineAward.is_active=False`` on an unissued award releases that unused
  allocation (history kept) — see ``release_award`` in the procurement desk.
* ``POStatus.CANCELLED`` / ``POStatus.CLOSED`` PO: no further receipt expected;
  a cancelled PO's authority counts as released.
* Settlement stays on ``SupplierInvoiceService`` (RECOGNIZED invoice, bank
  reference, per-supplier ceiling in ``payment_consumed``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Sum
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.billing.models import (
    SupplierInvoiceLine,
    SupplierInvoiceStatus,
    SupplierPayment,
)
from apps.procurement.models import (
    POLine,
    POStatus,
    PRLineAward,
    PurchaseOrder,
    PurchaseRequest,
)
from apps.procurement.services import WF_PROCUREMENT_COMMITMENT, ProcurementService
from apps.workflows.models import ApprovalRequest, ApprovalStatus

logger = logging.getLogger(__name__)

ZERO = Decimal("0.00")
QZERO = Decimal("0.000")
_RESERVING = (SupplierInvoiceStatus.MATCHED, SupplierInvoiceStatus.RECOGNIZED)
_PO_NO_RECEIPT = (POStatus.CANCELLED, POStatus.CLOSED)

OWNER_FINANCE = "finance"
OWNER_SUPPLY = "supply"

NOTIFY_KEY_PREFIX = "finance.approved_purchase."


def _money(value) -> Decimal:
    try:
        return Decimal(str(value if value not in (None, "") else "0")).quantize(
            Decimal("0.01")
        )
    except (InvalidOperation, ValueError, TypeError):
        return ZERO


def _qty(value) -> Decimal:
    try:
        return Decimal(str(value if value not in (None, "") else "0"))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")


# ---------------------------------------------------------------------------
# Eligibility — the existing financial authorization is the source of truth
# ---------------------------------------------------------------------------


def is_financial_authorization(payload: dict | None) -> bool:
    """True only for a priced commitment with verified monetary provenance.

    Process-only PR approvals (``procurement.pr``), pending and rejected
    decisions never reach this check (different workflow or status).
    """
    ceiling = ProcurementService.verified_spending_ceiling(payload)
    return ceiling is not None and ceiling > 0


def eligible_commitments(*, pr_ids=None) -> list[ApprovalRequest]:
    ct = ContentType.objects.get_for_model(PurchaseRequest)
    qs = ApprovalRequest.objects.filter(
        workflow_code=WF_PROCUREMENT_COMMITMENT,
        status=ApprovalStatus.APPROVED,
        entity_type=ct,
        entity_id__isnull=False,
    )
    if pr_ids is not None:
        qs = qs.filter(entity_id__in=list(pr_ids))
    rows = []
    for req in qs.select_related("decided_by").order_by("decided_at", "id"):
        if is_financial_authorization(req.payload):
            rows.append(req)
    return rows


def allocation_slices(payload: dict) -> list[dict]:
    """Per-supplier shares of one approval (split bundle or legacy single supplier)."""
    suppliers = payload.get("suppliers") or []
    if suppliers:
        return [dict(s) for s in suppliers]
    return [
        {
            "supplier_id": payload.get("supplier_id"),
            "supplier_name": payload.get("supplier_name") or "",
            "amount": payload.get("amount"),
            "fingerprint": payload.get("fingerprint"),
            "award_ids": payload.get("award_ids") or [],
            "consumed_po_id": payload.get("consumed_po_id"),
            "payment_consumed": payload.get("payment_consumed") or "0.00",
        }
    ]


# ---------------------------------------------------------------------------
# Result shapes (template friendly)
# ---------------------------------------------------------------------------


@dataclass
class NextAction:
    key: str
    label: str
    owner: str
    owner_label: str
    url: str = ""
    context: str = ""

    @property
    def is_finance(self) -> bool:
        return self.owner == OWNER_FINANCE


@dataclass
class Allocation:
    approval_id: int
    supplier_id: int | None
    supplier_name: str
    authorized: Decimal
    grants_payment_authority: bool
    authority_available: Decimal | None
    authority_consumed: Decimal
    released: bool = False
    pos: list[dict] = field(default_factory=list)
    invoices: list[dict] = field(default_factory=list)
    payments: list[dict] = field(default_factory=list)
    recognized: Decimal = ZERO
    paid: Decimal = ZERO
    open_payable: Decimal = ZERO
    ordered_qty: Decimal = QZERO
    received_qty: Decimal = QZERO
    outstanding_qty: Decimal = QZERO
    uninvoiced_qty: Decimal = QZERO
    actions: list[NextAction] = field(default_factory=list)

    @property
    def is_open(self) -> bool:
        return bool(self.actions)

    @property
    def has_po(self) -> bool:
        return bool(self.pos)

    @property
    def state_label(self) -> str:
        if self.released:
            return _("Buraxılıb")
        if self.is_open:
            return _("Açıq")
        return _("Tamamlanıb")


@dataclass
class ApprovedPurchase:
    pr: PurchaseRequest
    code: str
    title: str
    purpose: str
    approvers: list[str]
    approved_at: object
    approvals: list[dict]
    currency: str
    approved_total: Decimal
    allocations: list[Allocation]
    search_text: str = ""

    @property
    def recognized_total(self) -> Decimal:
        return sum((a.recognized for a in self.allocations), ZERO)

    @property
    def paid_total(self) -> Decimal:
        return sum((a.paid for a in self.allocations), ZERO)

    @property
    def open_payable_total(self) -> Decimal:
        return sum((a.open_payable for a in self.allocations), ZERO)

    @property
    def authority_available_total(self) -> Decimal:
        return sum((a.authority_available or ZERO for a in self.allocations), ZERO)

    @property
    def actions(self) -> list[NextAction]:
        out: list[NextAction] = []
        for alloc in self.allocations:
            out.extend(alloc.actions)
        return out

    @property
    def finance_actions(self) -> list[NextAction]:
        return [a for a in self.actions if a.is_finance]

    @property
    def supply_actions(self) -> list[NextAction]:
        return [a for a in self.actions if not a.is_finance]

    @property
    def is_open(self) -> bool:
        return any(a.is_open for a in self.allocations)

    @property
    def status_label(self) -> str:
        return _("Açıq") if self.is_open else _("Tamamlanıb")

    @property
    def detail_url(self) -> str:
        return reverse("finance:approved_purchase_detail", kwargs={"code": self.code})


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def _supplier_name(payload_slice: dict, parties: dict, sid) -> str:
    party = parties.get(sid)
    if party is not None:
        return party.display_name
    return (payload_slice.get("supplier_name") or "").strip() or "—"


def build_purchases(*, pr_ids=None) -> list[ApprovedPurchase]:
    """Assemble every eligible purchase (optionally limited to ``pr_ids``)."""
    commitments = eligible_commitments(pr_ids=pr_ids)
    if not commitments:
        return []
    pr_map = PurchaseRequest.objects.in_bulk({c.entity_id for c in commitments})
    commitments = [c for c in commitments if c.entity_id in pr_map]
    if not commitments:
        return []

    # --- bulk-load related records -------------------------------------
    award_ids: set[int] = set()
    consumed_po_ids: set[int] = set()
    supplier_ids: set[int] = set()
    for req in commitments:
        for sl in allocation_slices(req.payload or {}):
            for aid in sl.get("award_ids") or []:
                try:
                    award_ids.add(int(aid))
                except (TypeError, ValueError):
                    continue
            if sl.get("consumed_po_id"):
                consumed_po_ids.add(int(sl["consumed_po_id"]))
            try:
                if sl.get("supplier_id"):
                    supplier_ids.add(int(sl["supplier_id"]))
            except (TypeError, ValueError):
                continue
    awards = {
        row["pk"]: row
        for row in PRLineAward.objects.filter(pk__in=award_ids).values(
            "pk", "is_active", "po_line__po_id"
        )
    }
    po_ids = set(consumed_po_ids)
    for row in awards.values():
        if row["po_line__po_id"]:
            po_ids.add(row["po_line__po_id"])
    from apps.parties.models import Party

    parties = Party.objects.in_bulk(supplier_ids)
    pos = {
        p.pk: p
        for p in PurchaseOrder.objects.filter(pk__in=po_ids).select_related(
            "supplier_party"
        )
    }
    po_lines: dict[int, list[POLine]] = {}
    for ln in POLine.objects.filter(po_id__in=po_ids).order_by("po_id", "id"):
        po_lines.setdefault(ln.po_id, []).append(ln)
    po_line_ids = [ln.pk for rows in po_lines.values() for ln in rows]
    touching = list(
        SupplierInvoiceLine.objects.filter(po_line_id__in=po_line_ids).select_related(
            "supplier_invoice"
        )
    )
    invoice_ids = {row.supplier_invoice_id for row in touching}
    invoice_lines: dict[int, list[SupplierInvoiceLine]] = {}
    for row in SupplierInvoiceLine.objects.filter(
        supplier_invoice_id__in=invoice_ids
    ).select_related("po_line"):
        invoice_lines.setdefault(row.supplier_invoice_id, []).append(row)
    invoices = {row.supplier_invoice_id: row.supplier_invoice for row in touching}
    paid_by_invoice = {
        row["supplier_invoice_id"]: _money(row["s"])
        for row in SupplierPayment.objects.filter(supplier_invoice_id__in=invoice_ids)
        .values("supplier_invoice_id")
        .annotate(s=Sum("amount"))
    }
    payment_rows: dict[int, list[SupplierPayment]] = {}
    for pay in SupplierPayment.objects.filter(
        supplier_invoice_id__in=invoice_ids
    ).order_by("paid_at", "id"):
        payment_rows.setdefault(pay.supplier_invoice_id, []).append(pay)
    reserved_by_po_line: dict[int, Decimal] = {}
    for row in touching:
        if row.supplier_invoice.status in _RESERVING:
            reserved_by_po_line[row.po_line_id] = reserved_by_po_line.get(
                row.po_line_id, Decimal("0")
            ) + _qty(row.qty_invoiced)

    ctx = {
        "awards": awards,
        "pos": pos,
        "po_lines": po_lines,
        "invoices": invoices,
        "invoice_lines": invoice_lines,
        "paid_by_invoice": paid_by_invoice,
        "payment_rows": payment_rows,
        "reserved": reserved_by_po_line,
        "parties": parties,
    }

    # --- group by purchase ---------------------------------------------
    by_pr: dict[int, list[ApprovalRequest]] = {}
    for req in commitments:
        by_pr.setdefault(req.entity_id, []).append(req)

    purchases: list[ApprovedPurchase] = []
    for pr_id, reqs in by_pr.items():
        pr = pr_map[pr_id]
        allocations: list[Allocation] = []
        approvals: list[dict] = []
        approvers: list[str] = []
        total = ZERO
        purpose = ""
        for req in reqs:
            payload = req.payload or {}
            name = req.decided_by.display_name if req.decided_by_id else "—"
            if name not in approvers:
                approvers.append(name)
            approvals.append(
                {
                    "approver": name,
                    "decided_at": req.decided_at,
                    "amount": _money(payload.get("amount")),
                }
            )
            purpose = purpose or (payload.get("purchase_reason") or "").strip()
            for sl in allocation_slices(payload):
                alloc = _build_allocation(req, payload, sl, ctx, pr)
                allocations.append(alloc)
                total += alloc.authorized
        allocations.sort(key=lambda a: (a.supplier_name.lower(), a.approval_id))
        purpose = purpose or (pr.notes or "").strip() or pr.title
        haystack = [pr.code, pr.title, purpose, *approvers]
        for alloc in allocations:
            haystack.append(alloc.supplier_name)
            haystack.extend(p["code"] for p in alloc.pos)
            for inv in alloc.invoices:
                haystack.extend([inv["code"], inv["number"]])
        purchases.append(
            ApprovedPurchase(
                pr=pr,
                code=pr.code,
                title=pr.title,
                purpose=purpose,
                approvers=approvers,
                approved_at=min(
                    (r.decided_at for r in reqs if r.decided_at), default=None
                ),
                approvals=approvals,
                currency="AZN",
                approved_total=total,
                allocations=allocations,
                search_text=" ".join(str(x) for x in haystack if x).lower(),
            )
        )
    purchases.sort(
        key=lambda p: (p.approved_at is not None, p.approved_at), reverse=True
    )
    return purchases


def _build_allocation(req, payload, sl, ctx, pr) -> Allocation:
    try:
        sid = int(sl["supplier_id"]) if sl.get("supplier_id") else None
    except (TypeError, ValueError):
        sid = None
    authorized = _money(sl.get("amount"))
    grants = ProcurementService.commitment_grants_payment_authority(payload)
    consumed = ProcurementService.payment_consumed_for_supplier(
        payload, supplier_id=sid
    )

    po_id_set: list[int] = []
    if sl.get("consumed_po_id"):
        po_id_set.append(int(sl["consumed_po_id"]))
    slice_award_rows = []
    for aid in sl.get("award_ids") or []:
        try:
            row = ctx["awards"].get(int(aid))
        except (TypeError, ValueError):
            row = None
        if row is None:
            continue
        slice_award_rows.append(row)
        if row["po_line__po_id"] and row["po_line__po_id"] not in po_id_set:
            po_id_set.append(row["po_line__po_id"])
    released = (
        not po_id_set
        and bool(slice_award_rows)
        and all(not r["is_active"] for r in slice_award_rows)
    )

    alloc = Allocation(
        approval_id=req.pk,
        supplier_id=sid,
        supplier_name=_supplier_name(sl, ctx["parties"], sid),
        authorized=authorized,
        grants_payment_authority=grants,
        authority_available=None,
        authority_consumed=consumed,
        released=released,
    )

    live_pos = [ctx["pos"][i] for i in po_id_set if i in ctx["pos"]]
    cancelled_all = bool(live_pos) and all(
        p.status == POStatus.CANCELLED for p in live_pos
    )
    if released or cancelled_all:
        alloc.released = True
    if grants:
        alloc.authority_available = (
            ZERO
            if alloc.released
            else ProcurementService.remaining_payment_authority(
                payload, supplier_id=sid
            )
        )

    po_id_in_alloc = {p.pk for p in live_pos}
    first_po_with_uninvoiced = None
    for po in live_pos:
        expects_receipt = po.status not in _PO_NO_RECEIPT
        line_rows = []
        for ln in ctx["po_lines"].get(po.pk, []):
            ordered = _qty(ln.qty)
            received = _qty(ln.received_qty)
            reserved = ctx["reserved"].get(ln.pk, Decimal("0"))
            uninvoiced = max(received - reserved, Decimal("0"))
            outstanding = (
                max(ordered - received, Decimal("0"))
                if (expects_receipt and ln.sku_id)
                else Decimal("0")
            )
            line_rows.append(
                {
                    "description": ln.description,
                    "ordered": ordered,
                    "received": received,
                    "invoiced": reserved,
                    "uninvoiced": uninvoiced,
                    "outstanding": outstanding,
                    "unit_price": _money(ln.unit_price),
                }
            )
            alloc.ordered_qty += ordered
            alloc.received_qty += received
            alloc.outstanding_qty += outstanding
            alloc.uninvoiced_qty += uninvoiced
            if uninvoiced > 0 and first_po_with_uninvoiced is None:
                first_po_with_uninvoiced = po
        alloc.pos.append(
            {
                "code": po.code,
                "status": po.status,
                "status_label": po.get_status_display(),
                "lines": line_rows,
            }
        )

    # --- invoices touching this allocation's POs -----------------------
    hold = draft = matched = 0
    first_matched = first_hold = first_draft = first_open = None
    seen: set[int] = set()
    for inv_id, inv in ctx["invoices"].items():
        lines = ctx["invoice_lines"].get(inv_id, [])
        mine = [ln for ln in lines if ln.po_line.po_id in po_id_in_alloc]
        if not mine or inv_id in seen:
            continue
        seen.add(inv_id)
        attributable = sum((ln.line_gross for ln in mine), Decimal("0.00")).quantize(
            Decimal("0.01")
        )
        total_gross = sum((ln.line_gross for ln in lines), Decimal("0.00")).quantize(
            Decimal("0.01")
        )
        share = (attributable / total_gross) if total_gross > 0 else Decimal("1")
        inv_paid = _money(ctx["paid_by_invoice"].get(inv_id, ZERO))
        paid_here = (inv_paid * share).quantize(Decimal("0.01"))
        status = inv.status
        open_here = ZERO
        if status == SupplierInvoiceStatus.RECOGNIZED:
            alloc.recognized += attributable
            alloc.paid += paid_here
            open_here = (attributable - paid_here).quantize(Decimal("0.01"))
            alloc.open_payable += open_here
            if open_here > 0 and first_open is None:
                first_open = inv
        elif status == SupplierInvoiceStatus.HOLD:
            hold += 1
            first_hold = first_hold or inv
        elif status == SupplierInvoiceStatus.DRAFT:
            draft += 1
            first_draft = first_draft or inv
        elif status == SupplierInvoiceStatus.MATCHED:
            matched += 1
            first_matched = first_matched or inv
        alloc.invoices.append(
            {
                "code": inv.code,
                "number": inv.supplier_invoice_no,
                "status": status,
                "status_label": inv.get_status_display(),
                "hold_reason": inv.hold_reason if status == SupplierInvoiceStatus.HOLD else "",
                "amount": attributable,
                "paid": paid_here if status == SupplierInvoiceStatus.RECOGNIZED else ZERO,
                "open": open_here,
                "qty": sum((_qty(ln.qty_invoiced) for ln in mine), Decimal("0")),
                "url": reverse("finance:payable_detail", kwargs={"code": inv.code}),
            }
        )
        if status == SupplierInvoiceStatus.RECOGNIZED:
            for pay in ctx["payment_rows"].get(inv_id, []):
                alloc.payments.append(
                    {
                        "invoice_code": inv.code,
                        "paid_at": pay.paid_at,
                        "amount": _money(pay.amount),
                        "reference": pay.reference,
                    }
                )

    alloc.actions = _next_actions(
        alloc,
        pr=pr,
        hold=(hold, first_hold),
        draft=(draft, first_draft),
        matched=(matched, first_matched),
        first_open=first_open,
        first_po_with_uninvoiced=first_po_with_uninvoiced,
    )
    return alloc


def _next_actions(
    alloc: Allocation,
    *,
    pr,
    hold,
    draft,
    matched,
    first_open,
    first_po_with_uninvoiced,
) -> list[NextAction]:
    finance_label = _("Maliyyə")
    supply_label = _("Təchizat")
    supplier = alloc.supplier_name
    actions: list[NextAction] = []
    if alloc.released:
        return actions
    if not alloc.has_po:
        actions.append(
            NextAction(
                key="await_po",
                label=_("Sifariş gözlənilir"),
                owner=OWNER_SUPPLY,
                owner_label=supply_label,
                context=supplier,
            )
        )
        return actions

    hold_n, first_hold = hold
    draft_n, first_draft = draft
    matched_n, first_matched = matched
    if hold_n:
        actions.append(
            NextAction(
                key="check_hold",
                label=_("Uyğunsuzluğu yoxla"),
                owner=OWNER_FINANCE,
                owner_label=finance_label,
                url=reverse("finance:payable_detail", kwargs={"code": first_hold.code}),
                context=f"{supplier} · {first_hold.code}",
            )
        )
    if draft_n:
        actions.append(
            NextAction(
                key="check_draft",
                label=_("Fakturanı yoxla"),
                owner=OWNER_FINANCE,
                owner_label=finance_label,
                url=reverse("finance:payable_detail", kwargs={"code": first_draft.code}),
                context=f"{supplier} · {first_draft.code}",
            )
        )
    if matched_n:
        actions.append(
            NextAction(
                key="recognize",
                label=_("Fakturanı tanı"),
                owner=OWNER_FINANCE,
                owner_label=finance_label,
                url=reverse(
                    "finance:payable_detail", kwargs={"code": first_matched.code}
                ),
                context=f"{supplier} · {first_matched.code}",
            )
        )
    if alloc.uninvoiced_qty > 0 and not (hold_n or draft_n) and first_po_with_uninvoiced:
        po = first_po_with_uninvoiced
        url = reverse("finance:payable_create")
        if alloc.supplier_id:
            url += f"?supplier_party={alloc.supplier_id}&po={po.code}&from={pr.code}"
        actions.append(
            NextAction(
                key="enter_invoice",
                label=_("Fakturanı daxil et"),
                owner=OWNER_FINANCE,
                owner_label=finance_label,
                url=url,
                context=f"{supplier} · {po.code}",
            )
        )
    if alloc.open_payable > 0 and first_open is not None:
        pay_label = (
            _("Ödənişi qeyd et")
            if (alloc.authority_available or ZERO) > 0
            else _("Ödəniş sorğusu göndər")
        )
        actions.append(
            NextAction(
                key="pay",
                label=pay_label,
                owner=OWNER_FINANCE,
                owner_label=finance_label,
                url=reverse("finance:payable_detail", kwargs={"code": first_open.code}),
                context=f"{supplier} · {first_open.code}",
            )
        )
    if alloc.outstanding_qty > 0:
        po_codes = ", ".join(p["code"] for p in alloc.pos if p["status"] not in _PO_NO_RECEIPT)
        actions.append(
            NextAction(
                key="await_receipt",
                label=_("Mal qəbulu gözlənilir"),
                owner=OWNER_SUPPLY,
                owner_label=supply_label,
                context=f"{supplier} · {po_codes}",
            )
        )
    return actions


# ---------------------------------------------------------------------------
# Queue API (list / counts / detail)
# ---------------------------------------------------------------------------

STATUS_OPEN = "open"
STATUS_DONE = "done"
STATUS_ALL = "all"
STATUS_CHOICES = (STATUS_OPEN, STATUS_DONE, STATUS_ALL)

# Subset filters for the Accountant home (must match dashboard cards).
FOCUS_INVOICE = "invoice"  # eligible received qty → Faktura gözlənilir
FOCUS_RECEIPT = "receipt"  # no eligible qty yet → Mal qəbulu gözlənilir
FOCUS_CHOICES = (FOCUS_INVOICE, FOCUS_RECEIPT)


def normalize_status(value: str | None) -> str:
    value = (value or "").strip().lower()
    return value if value in STATUS_CHOICES else STATUS_OPEN


def normalize_focus(value: str | None) -> str:
    value = (value or "").strip().lower()
    return value if value in FOCUS_CHOICES else ""


def purchase_has_action(purchase: ApprovedPurchase, key: str) -> bool:
    return any(a.key == key for a in purchase.actions)


def filter_purchases(
    purchases,
    *,
    status: str = STATUS_OPEN,
    q: str = "",
    focus: str = "",
):
    status = normalize_status(status)
    focus = normalize_focus(focus)
    out = []
    needle = (q or "").strip().lower()
    for purchase in purchases:
        if status == STATUS_OPEN and not purchase.is_open:
            continue
        if status == STATUS_DONE and purchase.is_open:
            continue
        if needle and needle not in purchase.search_text:
            continue
        if focus == FOCUS_INVOICE and not purchase_has_action(purchase, "enter_invoice"):
            continue
        if focus == FOCUS_RECEIPT:
            # Pure waiting: still needs receipt, no eligible qty for invoice entry.
            if not purchase_has_action(purchase, "await_receipt"):
                continue
            if purchase_has_action(purchase, "enter_invoice"):
                continue
        out.append(purchase)
    return out


def queue_counts(purchases=None) -> dict:
    purchases = build_purchases() if purchases is None else purchases
    open_n = sum(1 for p in purchases if p.is_open)
    return {
        STATUS_OPEN: open_n,
        STATUS_DONE: len(purchases) - open_n,
        STATUS_ALL: len(purchases),
        FOCUS_INVOICE: len(
            filter_purchases(purchases, status=STATUS_OPEN, focus=FOCUS_INVOICE)
        ),
        FOCUS_RECEIPT: len(
            filter_purchases(purchases, status=STATUS_OPEN, focus=FOCUS_RECEIPT)
        ),
    }


def open_purchase_count() -> int:
    """Dashboard count — identical to ``filter_purchases(status=open)`` length."""
    return len(filter_purchases(build_purchases(), status=STATUS_OPEN))


def invoice_ready_purchase_count(purchases=None) -> int:
    purchases = build_purchases() if purchases is None else purchases
    return len(filter_purchases(purchases, status=STATUS_OPEN, focus=FOCUS_INVOICE))


def receipt_wait_purchase_count(purchases=None) -> int:
    purchases = build_purchases() if purchases is None else purchases
    return len(filter_purchases(purchases, status=STATUS_OPEN, focus=FOCUS_RECEIPT))

def get_purchase(code: str) -> ApprovedPurchase | None:
    pr = PurchaseRequest.objects.filter(code=code).first()
    if pr is None:
        return None
    rows = build_purchases(pr_ids=[pr.pk])
    return rows[0] if rows else None


def purchases_for_invoice(invoice) -> list[ApprovedPurchase]:
    """Queue purchases whose POs this AP invoice is matched against (back-link)."""
    pr_ids = set(
        SupplierInvoiceLine.objects.filter(supplier_invoice_id=invoice.pk)
        .exclude(po_line__po__pr_id=None)
        .values_list("po_line__po__pr_id", flat=True)
    )
    if not pr_ids:
        return []
    return build_purchases(pr_ids=pr_ids)


# ---------------------------------------------------------------------------
# Notification (pointer only — never a source of queue membership)
# ---------------------------------------------------------------------------


def eligible_accountants():
    from django.contrib.auth import get_user_model

    from apps.accounts.models import Role
    from apps.rbac.services import user_has_permission

    User = get_user_model()
    for user in User.objects.filter(role=Role.ACCOUNTANT, is_active=True).order_by("pk"):
        if user.can_access_finance_portal() and user_has_permission(user, "finance.view"):
            yield user


def notify_accountants_of_approved_commitment(approval_id) -> list:
    """One in-app notification per eligible Accountant for a committed approval.

    Idempotent through ``Notification`` (user, event_key); safe to replay. Runs in
    the caller's transaction, so a rolled-back approval leaves nothing behind.
    Never creates PO / receipt / invoice / liability / payment / journal rows.
    """
    from apps.comms.services import notify_in_app

    req = ApprovalRequest.objects.filter(pk=approval_id).first()
    if (
        req is None
        or req.workflow_code != WF_PROCUREMENT_COMMITMENT
        or req.status != ApprovalStatus.APPROVED
        or not is_financial_authorization(req.payload)
    ):
        return []
    payload = req.payload or {}
    names = [
        (sl.get("supplier_name") or "").strip()
        for sl in allocation_slices(payload)
        if (sl.get("supplier_name") or "").strip()
    ]
    code = payload.get("code") or ""
    amount = _money(payload.get("amount"))
    message = (
        f"Təsdiqlənmiş alış: {code} — {amount} {payload.get('currency') or 'AZN'}"
        + (f" · {', '.join(names)}" if names else "")
    )[:255]
    created = []
    for user in eligible_accountants():
        key = f"{NOTIFY_KEY_PREFIX}{req.pk}.{user.pk}"
        try:
            with transaction.atomic():
                note = notify_in_app(user=user, message=message, event_key=key)
        except Exception:  # noqa: BLE001 — fail-soft like the event bus
            logger.exception(
                "approved_purchase_notify_failed approval=%s user=%s", req.pk, user.pk
            )
            continue
        if note is not None:
            created.append(note)
    return created

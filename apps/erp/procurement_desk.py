"""Supply Desk procurement workspace — purchase-centric queues and next actions."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.procurement.models import (
    POStatus,
    PRLine,
    PurchaseOrder,
    PurchaseRequest,
    RFQ,
)
from apps.procurement.services import (
    WF_PROCUREMENT_COMMITMENT,
    ProcurementService,
    _PR_OPERABLE_STATUSES,
)
from apps.workflows.models import ApprovalRequest, ApprovalStatus

PAGE_SIZE = 40
QUEUE_QUOTES = "quotes"
QUEUE_MGMT = "mgmt"
QUEUE_RECEIVE = "receive"
QUEUE_ALL = "all"
_RECEIVE_PO_STATUSES = frozenset({POStatus.SENT, POStatus.PARTIAL, POStatus.DRAFT})
_INACTIVE_PO = frozenset({POStatus.CANCELLED, POStatus.CLOSED})


@dataclass
class SupplierBranch:
    name: str
    po_code: str = ""
    po_url: str = ""
    ordered: Decimal = Decimal("0")
    received: Decimal = Decimal("0")
    remaining: Decimal = Decimal("0")
    unit: str = ""
    status_label: str = ""
    unit_price: str = ""
    total: str = ""
    can_receive: bool = False


@dataclass
class ProductLineSummary:
    name: str
    requested: Decimal
    received: Decimal
    remaining: Decimal
    unit: str
    complete: bool


@dataclass
class PurchaseCard:
    code: str
    title: str
    pr_id: int
    pr_url: str
    rfq_code: str = ""
    rfq_url: str = ""
    stage_label: str = ""
    stage_key: str = ""
    responsible: str = ""
    action_label: str = ""
    action_url: str = ""
    action_kind: str = ""
    department: str = ""
    created_at: Any = None
    in_quotes: bool = False
    in_mgmt: bool = False
    in_receive: bool = False
    ready_to_issue: bool = False
    qty_summary: str = ""
    qty_big: str = ""
    qty_hint: str = ""
    mixed_units: bool = False
    lines: list[ProductLineSummary] = field(default_factory=list)
    suppliers: list[SupplierBranch] = field(default_factory=list)
    receive_choices: list[SupplierBranch] = field(default_factory=list)
    matched_po_code: str = ""
    branch_notes: list[str] = field(default_factory=list)
    pending_commitment_bits: str = ""
    decision_by: str = ""


def _fmt_qty(value: Decimal | int | float | str) -> str:
    d = Decimal(str(value or 0))
    text = f"{d.normalize():f}" if d == d.to_integral_value() else f"{d:.3f}".rstrip("0").rstrip(".")
    return text


def _unit_of(line) -> str:
    if getattr(line, "sku_id", None) and line.sku and line.sku.unit:
        return line.sku.unit
    return (line.unit or "").strip() or "ədəd"


def _compatible_unit(lines: list[ProductLineSummary]) -> str | None:
    units = {(l.unit or "").strip().lower() for l in lines if l.unit}
    if len(units) == 1:
        return next(iter(units))
    return None


def _pending_commitment_pr_ids(pr_ids: list[int]) -> set[int]:
    if not pr_ids:
        return set()
    from django.contrib.contenttypes.models import ContentType

    ct = ContentType.objects.get_for_model(PurchaseRequest)
    return set(
        ApprovalRequest.objects.filter(
            workflow_code=WF_PROCUREMENT_COMMITMENT,
            status=ApprovalStatus.PENDING,
            entity_type=ct,
            entity_id__in=pr_ids,
        ).values_list("entity_id", flat=True)
    )


def _issuable_commitment_pr_ids() -> set[int]:
    ids: set[int] = set()
    for req in ProcurementService.list_issuable_commitments():
        if req.entity_id:
            ids.add(int(req.entity_id))
    return ids


def _pending_commitment_detail(pr: PurchaseRequest) -> tuple[str, str]:
    from django.contrib.contenttypes.models import ContentType

    from apps.parties.models import Party

    ct = ContentType.objects.get_for_model(PurchaseRequest)
    req = (
        ApprovalRequest.objects.filter(
            workflow_code=WF_PROCUREMENT_COMMITMENT,
            status=ApprovalStatus.PENDING,
            entity_type=ct,
            entity_id=pr.pk,
        )
        .order_by("-id")
        .first()
    )
    if req is None:
        return "", _("Rəhbərlik")
    payload = req.payload or {}
    bits: list[str] = []
    supplier_id = payload.get("supplier_id")
    if supplier_id:
        party = Party.objects.filter(pk=supplier_id).first()
        bits.append(party.display_name if party else str(supplier_id))
    if payload.get("unit_price") not in (None, ""):
        bits.append(f"{payload.get('unit_price')} AZN")
    if payload.get("amount") not in (None, ""):
        bits.append(_("Yekun %(amount)s AZN") % {"amount": payload.get("amount")})
    return " · ".join(bits), _("Rəhbərlik")


def _po_outstanding(po: PurchaseOrder) -> tuple[Decimal, Decimal, str]:
    ordered = Decimal("0")
    received = Decimal("0")
    unit = ""
    for line in po.lines.all():
        ordered += Decimal(str(line.qty or 0))
        received += Decimal(str(line.received_qty or 0))
        if not unit and line.sku_id and line.sku:
            unit = line.sku.unit or ""
    remaining = ordered - received
    if remaining < 0:
        remaining = Decimal("0")
    return ordered, received, unit


def _search_pr_queryset(q: str):
    qs = (
        PurchaseRequest.objects.select_related("requested_by", "work_order")
        .prefetch_related(
            Prefetch("lines", queryset=PRLine.objects.select_related("sku")),
            Prefetch(
                "purchase_orders",
                queryset=PurchaseOrder.objects.select_related("supplier_party").prefetch_related(
                    "lines__sku"
                ),
            ),
            Prefetch("rfqs", queryset=RFQ.objects.order_by("-id")),
        )
        .order_by("-created_at", "-id")
    )
    term = (q or "").strip()
    if not term:
        return qs, None

    matched_po = (
        PurchaseOrder.objects.filter(code__icontains=term)
        .exclude(status__in=_INACTIVE_PO)
        .select_related("pr")
        .order_by("-id")
        .first()
    )

    qs = qs.filter(
        Q(code__icontains=term)
        | Q(title__icontains=term)
        | Q(notes__icontains=term)
        | Q(rfqs__code__icontains=term)
        | Q(purchase_orders__code__icontains=term)
        | Q(purchase_orders__supplier_party__legal_name__icontains=term)
        | Q(purchase_orders__supplier_party__brand_name__icontains=term)
    ).distinct()
    return qs, matched_po


def _build_card(
    pr: PurchaseRequest,
    *,
    pending_mgmt: bool,
    ready_issue: bool,
    can_edit: bool,
    matched_po_code: str = "",
) -> PurchaseCard:
    progress = ProcurementService.pr_qty_progress(pr)
    lines: list[ProductLineSummary] = []
    for row in progress:
        line = row["line"]
        unit = _unit_of(line)
        remaining = row["outstanding_receipt"] if row["ordered"] > 0 else row["outstanding_order"]
        # For display of product receipt progress use ordered→received when ordered,
        # else requested→received.
        requested = row["requested"]
        received = row["received"]
        rem_receipt = max(requested - received, Decimal("0"))
        lines.append(
            ProductLineSummary(
                name=line.description or (line.sku.name if line.sku_id and line.sku else _("Məhsul")),
                requested=requested,
                received=received,
                remaining=rem_receipt,
                unit=unit,
                complete=rem_receipt <= 0 and requested > 0 and received >= requested,
            )
        )

    free_total = sum((row["free_to_allocate"] for row in progress), Decimal("0"))
    outstanding_receipt = sum((row["outstanding_receipt"] for row in progress), Decimal("0"))

    pos = [po for po in pr.purchase_orders.all() if po.status not in _INACTIVE_PO]
    receive_branches: list[SupplierBranch] = []
    supplier_rows: list[SupplierBranch] = []
    for po in pos:
        ordered, received, unit = _po_outstanding(po)
        remaining = max(ordered - received, Decimal("0"))
        can_recv = po.status in {POStatus.SENT, POStatus.PARTIAL} and remaining > 0
        if po.status == POStatus.RECEIVED or (remaining <= 0 and ordered > 0):
            status_label = _("Tam qəbul edilib")
        elif remaining > 0 and received > 0:
            status_label = _("Qismən qəbul edilib")
        elif po.status == POStatus.DRAFT:
            status_label = _("Sifariş qaralaması")
        elif po.status in {POStatus.SENT, POStatus.PARTIAL}:
            status_label = _("Qəbul gözlənilir")
        else:
            status_label = po.get_status_display()
        branch = SupplierBranch(
            name=(
                po.supplier_party.display_name
                if po.supplier_party_id
                else _("Təchizatçı")
            ),
            po_code=po.code,
            po_url=reverse("erp:procurement_po_detail", kwargs={"code": po.code}),
            ordered=ordered,
            received=received,
            remaining=remaining,
            unit=unit or (lines[0].unit if lines else ""),
            status_label=status_label,
            can_receive=can_edit and can_recv,
        )
        supplier_rows.append(branch)
        if can_recv:
            receive_branches.append(branch)

    in_receive = any(b.remaining > 0 for b in receive_branches) or (
        outstanding_receipt > 0
        and any(po.status in {POStatus.SENT, POStatus.PARTIAL} for po in pos)
    )
    in_mgmt = pending_mgmt
    in_quotes = pr.status in _PR_OPERABLE_STATUSES and free_total > 0

    rfq = pr.rfqs.all()[0] if pr.rfqs.all() else None
    rfq_code = rfq.code if rfq else ""
    rfq_url = reverse("erp:procurement_rfq_detail", kwargs={"code": rfq.code}) if rfq else ""

    department = ""
    if pr.work_order_id and pr.work_order:
        department = pr.work_order.code
    elif pr.source == "wo":
        department = _("İş sifarişi")
    elif pr.source == "low_stock":
        department = _("Anbar")
    else:
        department = _("Təchizat")

    compatible = _compatible_unit(lines) if lines else None
    mixed = bool(lines) and compatible is None and len(lines) > 1
    if mixed:
        done = sum(1 for l in lines if l.complete)
        qty_summary = _("%(done)s / %(total)s sətir tamamlanıb") % {
            "done": done,
            "total": len(lines),
        }
        qty_big = f"{done}/{len(lines)}"
        left = [l for l in lines if not l.complete]
        qty_hint = " · ".join(
            f"{l.name}: {_fmt_qty(l.remaining)} {l.unit}" for l in left
        ) or qty_summary
    elif lines:
        req = sum((l.requested for l in lines), Decimal("0"))
        recv = sum((l.received for l in lines), Decimal("0"))
        unit = compatible or lines[0].unit
        qty_summary = f"{_fmt_qty(recv)}/{_fmt_qty(req)} {unit}"
        qty_big = f"{_fmt_qty(recv)} / {_fmt_qty(req)} {unit}"
        rem = req - recv
        qty_hint = _("Qalan %(qty)s %(unit)s") % {"qty": _fmt_qty(rem), "unit": unit} if rem > 0 else _("Tam qəbul edilib")
    else:
        qty_summary = ""
        qty_big = ""
        qty_hint = ""

    commitment_bits, decision_by = ("", "")
    if in_mgmt:
        commitment_bits, decision_by = _pending_commitment_detail(pr)

    # Primary next action (priority: receive → mgmt → issue → quotes → open)
    action_label = _("Aç")
    action_url = reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
    action_kind = "open"
    stage_key = "other"
    stage_label = pr.get_status_display()
    responsible = _("Təchizat")

    if in_receive and receive_branches:
        stage_key = "receive"
        stage_label = _("Qismən qəbul edilib") if any(b.received > 0 for b in receive_branches) else _("Qəbul gözlənilir")
        responsible = _("Təchizat")
        action_label = _("Qəbulu qeyd et")
        action_kind = "receive"
        # Prefer matched PO from search, else first with remaining
        prefer = None
        if matched_po_code:
            prefer = next((b for b in receive_branches if b.po_code == matched_po_code), None)
        prefer = prefer or next((b for b in receive_branches if b.remaining > 0), receive_branches[0])
        action_url = prefer.po_url
    elif in_mgmt:
        stage_key = "mgmt"
        stage_label = _("Rəhbər təsdiqi gözlənilir")
        responsible = decision_by or _("Rəhbərlik")
        action_label = _("Rəhbər təsdiqi gözlənilir")
        action_kind = "mgmt"
        action_url = reverse("erp:procurement_pending_approvals") + "?kind=commitment"
    elif ready_issue and can_edit:
        stage_key = "issue"
        stage_label = _("Sifarişə hazır")
        responsible = _("Təchizat")
        action_label = _("Sifarişi rəsmiləşdir")
        action_kind = "issue"
        action_url = reverse("erp:procurement_ready_to_issue")
    elif in_quotes and can_edit:
        stage_key = "quotes"
        stage_label = _("Qiymət toplanır")
        responsible = _("Təchizat")
        action_label = _("Təklifləri daxil et")
        action_kind = "quotes"
        if rfq_url:
            action_url = rfq_url
        else:
            action_url = reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
    elif in_quotes:
        stage_key = "quotes"
        stage_label = _("Qiymət toplanır")
        responsible = _("Təchizat")
        action_label = _("Bax")
        action_kind = "quotes"
        action_url = rfq_url or action_url
    elif outstanding_receipt <= 0 and pos and all(
        po.status == POStatus.RECEIVED for po in pos
    ):
        stage_key = "done"
        stage_label = _("Tam qəbul edilib")
        responsible = _("Təchizat")
        action_label = _("Bax")
        action_kind = "open"

    branch_notes: list[str] = []
    flags = sum([in_quotes, in_mgmt, in_receive])
    if flags > 1:
        if in_quotes:
            branch_notes.append(_("Qiymət toplanmalı qalan miqdar var"))
        if in_mgmt:
            branch_notes.append(_("Alış məbləği rəhbər təsdiqini gözləyir"))
        if in_receive:
            branch_notes.append(_("Buraxılmış sifarişlərdə qəbul qalıb"))

    # Supplier rows without PO for quote/mgmt stages
    if not supplier_rows and commitment_bits:
        supplier_rows.append(
            SupplierBranch(
                name=commitment_bits.split(" · ")[0],
                status_label=_("Alış məbləği rəhbər təsdiqini gözləyir"),
            )
        )

    return PurchaseCard(
        code=pr.code,
        title=pr.title,
        pr_id=pr.pk,
        pr_url=reverse("erp:procurement_pr_detail", kwargs={"code": pr.code}),
        rfq_code=rfq_code,
        rfq_url=rfq_url,
        stage_label=stage_label,
        stage_key=stage_key,
        responsible=responsible,
        action_label=action_label,
        action_url=action_url,
        action_kind=action_kind,
        department=department,
        created_at=pr.created_at,
        in_quotes=in_quotes,
        in_mgmt=in_mgmt,
        in_receive=in_receive,
        ready_to_issue=ready_issue,
        qty_summary=qty_summary,
        qty_big=qty_big,
        qty_hint=qty_hint,
        mixed_units=mixed,
        lines=lines,
        suppliers=supplier_rows,
        receive_choices=[b for b in receive_branches if b.remaining > 0],
        matched_po_code=matched_po_code or "",
        branch_notes=branch_notes,
        pending_commitment_bits=commitment_bits,
        decision_by=decision_by,
    )


def build_procurement_desk_context(
    *,
    q: str = "",
    queue: str = QUEUE_ALL,
    pr_code: str = "",
    page: str | int = 1,
    can_edit: bool = False,
    po_status: str = "",
) -> dict[str, Any]:
    queue = (queue or QUEUE_ALL).strip().lower()
    if queue not in {QUEUE_ALL, QUEUE_QUOTES, QUEUE_MGMT, QUEUE_RECEIVE}:
        queue = QUEUE_ALL
    po_status = (po_status or "").strip().lower()

    qs, matched_po = _search_pr_queryset(q)
    pr_list = list(qs[:500])  # bound for queue annotation; counts use same set
    pr_ids = [p.pk for p in pr_list]
    pending_ids = _pending_commitment_pr_ids(pr_ids)
    issuable_ids = _issuable_commitment_pr_ids()

    matched_po_code = matched_po.code if matched_po else ""
    matched_pr_code = matched_po.pr.code if matched_po and matched_po.pr_id else ""

    cards: list[PurchaseCard] = []
    for pr in pr_list:
        card = _build_card(
            pr,
            pending_mgmt=pr.pk in pending_ids,
            ready_issue=pr.pk in issuable_ids,
            can_edit=can_edit,
            matched_po_code=matched_po_code if matched_pr_code == pr.code else "",
        )
        cards.append(card)

    quotes_count = sum(1 for c in cards if c.in_quotes)
    mgmt_count = sum(1 for c in cards if c.in_mgmt)
    receive_count = sum(1 for c in cards if c.in_receive)

    # Dashboard card «Qismən qəbul edilmiş sifarişlər» → same PO unit on this desk.
    partial_po_qs = PurchaseOrder.objects.filter(status=POStatus.PARTIAL).exclude(pr_id=None)
    if po_status == POStatus.PARTIAL:
        partial_rows: list[PurchaseCard] = []
        for po in partial_po_qs.select_related("pr").order_by("-id"):
            parent = next((c for c in cards if c.pr_id == po.pr_id), None)
            if parent is None:
                continue
            # Clone card view focused on this partial child PO (count unit = PO).
            focused = replace(
                parent,
                matched_po_code=po.code,
                action_kind="receive" if parent.in_receive else parent.action_kind,
                action_label=_("Qəbulu qeyd et") if parent.in_receive else parent.action_label,
                action_url=reverse("erp:procurement_po_detail", kwargs={"code": po.code}),
                receive_choices=[b for b in parent.receive_choices if b.po_code == po.code]
                or list(parent.receive_choices),
            )
            partial_rows.append(focused)
        filtered = partial_rows
        list_title = _("Qismən qəbul edilmiş sifarişlər")
        queue_note = _(
            "Statusu qismən qəbul olan satınalma sifarişləri. Say vahidi: satınalma sifarişi."
        )
    elif queue == QUEUE_QUOTES:
        filtered = [c for c in cards if c.in_quotes]
        list_title = _("Qiymət toplanır")
        queue_note = _("Qiymət toplanmalı olan alışlar. Say vahidi: alış.")
    elif queue == QUEUE_MGMT:
        filtered = [c for c in cards if c.in_mgmt]
        list_title = _("Rəhbər təsdiqi gözlənilir")
        queue_note = _(
            "Alış məbləği rəhbər təsdiqini gözləyir. Bir alışda bir neçə təchizatçı sifarişi ola bilər."
        )
    elif queue == QUEUE_RECEIVE:
        filtered = [c for c in cards if c.in_receive]
        list_title = _("Qəbul gözlənilir")
        queue_note = _(
            "Qalan qəbulu olan alışlar. Say vahidi: alış (bir alışda bir neçə sifariş ola bilər)."
        )
    else:
        filtered = cards
        list_title = _("Bütün alışlar")
        queue_note = _("Davam edən alışlar. Növbə kartı uyğun siyahını açır.")

    paginator = Paginator(filtered, PAGE_SIZE)
    page_obj = paginator.get_page(page)

    selected = None
    want = (pr_code or "").strip()
    if not want and matched_pr_code:
        want = matched_pr_code
    if want:
        selected = next((c for c in page_obj.object_list if c.code == want), None)
        if selected is None:
            selected = next((c for c in filtered if c.code == want), None)
    if selected is None and page_obj.object_list:
        selected = page_obj.object_list[0]
    if not filtered:
        selected = None

    def _queue_url(target: str, **extra) -> str:
        params = {}
        if target and target != QUEUE_ALL:
            params["queue"] = target
        if q:
            params["q"] = q
        params.update({k: v for k, v in extra.items() if v})
        base = reverse("erp:procurement")
        return f"{base}?{urlencode(params)}" if params else base

    return {
        "q": q,
        "queue": queue,
        "list_title": list_title,
        "queue_note": queue_note,
        "quotes_count": quotes_count,
        "mgmt_count": mgmt_count,
        "receive_count": receive_count,
        "purchase_page": page_obj,
        "purchase_total": len(filtered),
        "selected_purchase": selected,
        "can_edit_procurement": can_edit,
        "queue_url_all": _queue_url(QUEUE_ALL),
        "queue_url_quotes": _queue_url(QUEUE_QUOTES),
        "queue_url_mgmt": _queue_url(QUEUE_MGMT),
        "queue_url_receive": _queue_url(QUEUE_RECEIVE),
        "suppliers_url": reverse("erp:procurement_suppliers"),
        "pr_create_url": reverse("erp:procurement_pr_create"),
        "matched_po_code": matched_po_code,
    }

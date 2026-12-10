"""Finance home desk — Accountant next actions and reconciled queue counts."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounting.coa import code_for
from apps.accounting.models import Account, JournalEntry, JournalLine
from apps.accounting.services import seed_minimal_coa
from apps.billing.models import (
    Charge,
    ChargeSource,
    Invoice,
    InvoiceStatus,
    Payment,
    SupplierInvoice,
    SupplierInvoiceStatus,
    SupplierPayment,
)
from apps.billing.services import invoice_balance, mark_overdue_invoices
from apps.finance.ap_services import WF_SUPPLIER_PAYMENT, supplier_payment_queue_invoice_ids
from apps.finance.approved_purchases import (
    FOCUS_INVOICE,
    FOCUS_RECEIPT,
    STATUS_OPEN,
    build_purchases,
    filter_purchases,
    invoice_ready_purchase_count,
    open_purchase_count,
    receipt_wait_purchase_count,
)
from apps.workflows.models import ApprovalRequest, ApprovalStatus

WF_PAYMENT = "finance.payment"


def pending_payment_approvals_qs():
    return ApprovalRequest.objects.filter(
        workflow_code=WF_PAYMENT, status=ApprovalStatus.PENDING
    )


def draft_invoices_qs():
    return Invoice.objects.filter(status=InvoiceStatus.DRAFT)


def unposted_journals_qs():
    return JournalEntry.objects.filter(posted=False)


def hold_supplier_invoices_qs():
    return SupplierInvoice.objects.filter(status=SupplierInvoiceStatus.HOLD)


def confirmed_payments_month_qs(*, today=None):
    today = today or timezone.localdate()
    return Payment.objects.filter(paid_at__year=today.year, paid_at__month=today.month)


def _recognized_ap_open() -> Decimal:
    """Operational supplier payable: recognized invoices not yet fully settled."""
    total = Decimal("0")
    for inv in SupplierInvoice.objects.filter(
        status=SupplierInvoiceStatus.RECOGNIZED
    ).prefetch_related("lines", "payments"):
        gross = sum((ln.line_gross for ln in inv.lines.all()), Decimal("0"))
        paid = sum((p.amount for p in inv.payments.all()), Decimal("0"))
        open_amt = gross - paid
        if open_amt > 0:
            total += open_amt
    return total


@dataclass
class WorkRow:
    record: str
    party: str
    reason: str
    actor: str
    action_label: str
    action_url: str
    kind: str = ""


def _work_rows_from_purchases(purchases, *, limit: int) -> list[WorkRow]:
    rows: list[WorkRow] = []
    for purchase in purchases:
        # Prefer a single finance action per purchase (first actionable).
        finance = purchase.finance_actions
        supply = purchase.supply_actions
        if finance:
            act = finance[0]
            rows.append(
                WorkRow(
                    record=purchase.code,
                    party=act.context or purchase.purpose or "",
                    reason=act.label,
                    actor=act.owner_label,
                    action_label=act.label,
                    action_url=act.url or purchase.detail_url,
                    kind="purchase",
                )
            )
        elif supply:
            act = supply[0]
            rows.append(
                WorkRow(
                    record=purchase.code,
                    party=act.context or purchase.purpose or "",
                    reason=act.label,
                    actor=act.owner_label,
                    action_label=_("Alışa bax"),
                    action_url=purchase.detail_url,
                    kind="purchase_wait",
                )
            )
        if len(rows) >= limit:
            break
    return rows


def _work_rows_hold(*, limit: int) -> list[WorkRow]:
    rows: list[WorkRow] = []
    for inv in hold_supplier_invoices_qs().select_related("supplier_party")[:limit]:
        rows.append(
            WorkRow(
                record=inv.code,
                party=str(inv.supplier_party),
                reason=_("Uyğunsuzluğu yoxla"),
                actor=_("Maliyyə"),
                action_label=_("Uyğunsuzluğu yoxla"),
                action_url=reverse("finance:payable_detail", kwargs={"code": inv.code}),
                kind="hold",
            )
        )
    return rows


def _work_rows_await_settle(*, limit: int) -> list[WorkRow]:
    ids = supplier_payment_queue_invoice_ids(queue="awaiting_settle")[:limit]
    rows: list[WorkRow] = []
    if not ids:
        return rows
    for inv in SupplierInvoice.objects.filter(pk__in=ids).select_related(
        "supplier_party"
    ):
        rows.append(
            WorkRow(
                record=inv.code,
                party=str(inv.supplier_party),
                reason=_("Ödənişi qeyd et"),
                actor=_("Maliyyə"),
                action_label=_("Ödənişi qeyd et"),
                action_url=reverse("finance:payable_detail", kwargs={"code": inv.code}),
                kind="settle",
            )
        )
    return rows


def _work_rows_unposted_settle(*, limit: int) -> list[WorkRow]:
    rows: list[WorkRow] = []
    qs = (
        SupplierPayment.objects.filter(journal_entry__posted=False)
        .select_related("supplier_invoice", "supplier_invoice__supplier_party")
        .order_by("-pk")[:limit]
    )
    for pay in qs:
        inv = pay.supplier_invoice
        rows.append(
            WorkRow(
                record=inv.code,
                party=str(inv.supplier_party),
                reason=_("Baş kitaba yaz"),
                actor=_("Maliyyə"),
                action_label=_("Baş kitaba yaz"),
                action_url=reverse("finance:payable_detail", kwargs={"code": inv.code}),
                kind="post",
            )
        )
    return rows


def _work_rows_draft_ar(*, limit: int) -> list[WorkRow]:
    rows: list[WorkRow] = []
    for inv in draft_invoices_qs().select_related("party")[:limit]:
        rows.append(
            WorkRow(
                record=inv.code,
                party=str(inv.party),
                reason=_("Qaralama çıxış fakturası"),
                actor=_("Maliyyə"),
                action_label=_("Fakturaya bax"),
                action_url=reverse("finance:invoice_detail", kwargs={"code": inv.code}),
                kind="draft_ar",
            )
        )
    return rows


def build_work_list(*, purchases=None, limit: int = 8) -> list[WorkRow]:
    """Short home work list: accountant actions first, then waiting inspection."""
    purchases = build_purchases() if purchases is None else purchases
    open_purchases = filter_purchases(purchases, status=STATUS_OPEN)
    invoice_ready = filter_purchases(
        purchases, status=STATUS_OPEN, focus=FOCUS_INVOICE
    )
    receipt_wait = filter_purchases(
        purchases, status=STATUS_OPEN, focus=FOCUS_RECEIPT
    )

    rows: list[WorkRow] = []
    rows.extend(_work_rows_hold(limit=limit))
    rows.extend(_work_rows_await_settle(limit=max(0, limit - len(rows))))
    rows.extend(_work_rows_unposted_settle(limit=max(0, limit - len(rows))))
    rows.extend(
        _work_rows_from_purchases(invoice_ready, limit=max(0, limit - len(rows)))
    )
    rows.extend(_work_rows_draft_ar(limit=max(0, limit - len(rows))))
    # Waiting for others — inspect only, after actionable rows.
    rows.extend(
        _work_rows_from_purchases(receipt_wait, limit=max(0, limit - len(rows)))
    )
    # Fallback: remaining open purchases not already listed
    seen = {r.record for r in rows}
    remaining = [p for p in open_purchases if p.code not in seen]
    rows.extend(_work_rows_from_purchases(remaining, limit=max(0, limit - len(rows))))
    return rows[:limit]


def build_dashboard(*, today=None) -> dict:
    today = today or timezone.localdate()
    mark_overdue_invoices()
    open_inv = Invoice.objects.filter(
        status__in=(InvoiceStatus.ISSUED, InvoiceStatus.OVERDUE)
    )
    overdue_inv = Invoice.objects.filter(status=InvoiceStatus.OVERDUE)
    draft_qs = draft_invoices_qs()
    pending_qs = pending_payment_approvals_qs()
    unposted_qs = unposted_journals_qs()
    hold_qs = hold_supplier_invoices_qs()
    paid_month_qs = confirmed_payments_month_qs(today=today)
    ap_pending_n = ApprovalRequest.objects.filter(
        workflow_code=WF_SUPPLIER_PAYMENT, status=ApprovalStatus.PENDING
    ).count()
    ap_await_n = len(supplier_payment_queue_invoice_ids(queue="awaiting_settle"))
    ap_unposted_n = SupplierPayment.objects.filter(journal_entry__posted=False).count()

    purchases = build_purchases()
    approved_open_n = open_purchase_count()
    invoice_ready_n = invoice_ready_purchase_count(purchases)
    receipt_wait_n = receipt_wait_purchase_count(purchases)

    ar_total = sum(
        (invoice_balance(i) for i in open_inv.select_related("party")), Decimal("0")
    )
    overdue_total = sum(
        (invoice_balance(i) for i in overdue_inv.select_related("party")), Decimal("0")
    )
    cash_month = paid_month_qs.aggregate(s=Sum("amount"))["s"] or Decimal("0")
    ap_open = _recognized_ap_open()

    posted_ar = None
    posted_ar_label = _("Mövcud deyil")
    try:
        seed_minimal_coa()
        ar_code = code_for("ar")
        if Account.objects.filter(code=ar_code, is_active=True).exists():
            from apps.accounting.coa import ar_ledger_codes

            ar_codes = ar_ledger_codes()  # AR rolu + 214 icarə subhesabları
            debit = (
                JournalLine.objects.filter(
                    entry__posted=True, account__code__in=ar_codes
                ).aggregate(s=Sum("debit"))["s"]
                or Decimal("0")
            )
            credit = (
                JournalLine.objects.filter(
                    entry__posted=True, account__code__in=ar_codes
                ).aggregate(s=Sum("credit"))["s"]
                or Decimal("0")
            )
            posted_ar = debit - credit
            posted_ar_label = f"{posted_ar} AZN"
    except Exception:  # noqa: BLE001
        posted_ar = None
        posted_ar_label = _("Mövcud deyil")

    # Legacy flat queue (tests still reconcile draft / approved_purchases keys).
    queue = [
        {
            "key": "draft",
            "label": _("Qaralama çıxış fakturaları"),
            "count": draft_qs.count(),
            "unit": _("faktura"),
            "url": reverse("finance:invoices") + "?status=draft",
        },
        {
            "key": "pending_approvals",
            "label": _("Ödəniş təsdiqi gözləyənlər"),
            "count": pending_qs.count(),
            "unit": _("sorğu"),
            "url": reverse("finance:payments") + "?pending=1",
        },
        {
            "key": "unposted_je",
            "label": _("Yazılmamış jurnallar"),
            "count": unposted_qs.count(),
            "unit": _("jurnal"),
            "url": reverse("finance:journals") + "?posted=0",
        },
        {
            "key": "approved_purchases",
            "label": _("Təsdiqlənmiş alışlar"),
            "count": approved_open_n,
            "unit": _("alış"),
            "url": reverse("finance:approved_purchases") + "?status=open",
        },
        {
            "key": "ap_hold",
            "label": _("Gözləmədəki fakturalar"),
            "count": hold_qs.count(),
            "unit": _("faktura"),
            "url": reverse("finance:payables") + "?status=hold",
        },
        {
            "key": "ap_pending_pay",
            "label": _("Ödəniş təsdiqi gözləyənlər"),
            "count": ap_pending_n,
            "unit": _("faktura"),
            "url": reverse("finance:payables") + "?queue=pending_approval",
        },
        {
            "key": "ap_await_settle",
            "label": _("Ödənişi qeyd et"),
            "count": ap_await_n,
            "unit": _("faktura"),
            "url": reverse("finance:payables") + "?queue=awaiting_settle",
        },
        {
            "key": "ap_unposted_pay",
            "label": _("Baş kitaba yaz"),
            "count": ap_unposted_n,
            "unit": _("ödəniş"),
            "url": reverse("finance:payables") + "?queue=unposted_settle",
        },
    ]

    from apps.maintenance.billing import pending_cost_decision_queryset

    # WO counters must be assigned before mine/waiting cards that read them.
    wo_pending_n = pending_cost_decision_queryset().count()
    wo_unbilled_n = Charge.objects.filter(
        source=ChargeSource.WORK_ORDER, invoice__isnull=True
    ).count()

    # Desk: actions the Accountant can take now.
    mine_queues = [
        {
            "key": "invoice_ready",
            "label": _("Faktura gözlənilir"),
            "count": invoice_ready_n,
            "unit": _("alış"),
            "url": reverse("finance:approved_purchases")
            + f"?status=open&focus={FOCUS_INVOICE}",
            "dot": "is-invoice",
        },
        {
            "key": "ap_hold",
            "label": _("Gözləmədəki fakturalar"),
            "count": hold_qs.count(),
            "unit": _("faktura"),
            "url": reverse("finance:payables") + "?status=hold",
            "dot": "is-hold",
        },
        {
            "key": "ap_await_settle",
            "label": _("Ödənişi qeyd et"),
            "count": ap_await_n,
            "unit": _("faktura"),
            "url": reverse("finance:payables") + "?queue=awaiting_settle",
            "dot": "is-settle",
        },
        {
            "key": "ap_unposted_pay",
            "label": _("Baş kitaba yaz"),
            "count": ap_unposted_n,
            "unit": _("ödəniş"),
            "url": reverse("finance:payables") + "?queue=unposted_settle",
            "dot": "is-post",
        },
        {
            "key": "draft",
            "label": _("Qaralama çıxış fakturaları"),
            "count": draft_qs.count(),
            "unit": _("faktura"),
            "url": reverse("finance:invoices") + "?status=draft",
            "dot": "is-draft",
        },
        {
            "key": "wo_unbilled",
            "label": _("Faktura gözləyən təmir haqları"),
            "count": wo_unbilled_n,
            "unit": _("qeyd"),
            "url": reverse("finance:charges") + "?focus=wo_unbilled",
            "dot": "is-invoice",
        },
    ]

    # Work waiting on someone else (still inspectable).
    waiting_queues = [
        {
            "key": "wo_cost_pending",
            "label": _("Təmir xərci qərarı gözlənilir"),
            "count": wo_pending_n,
            "unit": _("iş sifarişi"),
            "url": reverse("finance:charges") + "?focus=wo_pending",
            "dot": "is-mgmt",
        },
        {
            "key": "receipt_wait",
            "label": _("Mal qəbulu gözlənilir"),
            "count": receipt_wait_n,
            "unit": _("alış"),
            "url": reverse("finance:approved_purchases")
            + f"?status=open&focus={FOCUS_RECEIPT}",
            "dot": "is-receipt",
        },
        {
            "key": "ap_pending_pay",
            "label": _("Ödəniş təsdiqi gözləyənlər"),
            "count": ap_pending_n,
            "unit": _("faktura"),
            "url": reverse("finance:payables") + "?queue=pending_approval",
            "dot": "is-mgmt",
        },
        {
            "key": "pending_approvals",
            "label": _("Rezident ödəniş təsdiqi"),
            "count": pending_qs.count(),
            "unit": _("sorğu"),
            "url": reverse("finance:payments") + "?pending=1",
            "dot": "is-mgmt",
        },
        {
            "key": "unposted_je",
            "label": _("Yazılmamış jurnallar"),
            "count": unposted_qs.count(),
            "unit": _("jurnal"),
            "url": reverse("finance:journals") + "?posted=0",
            "dot": "is-post",
        },
    ]

    indicators = [
        {
            "label": _("Rezident debitorları"),
            "value": f"{ar_total}",
            "meta": f"AZN · {today.isoformat()}",
            "url": reverse("finance:aging"),
        },
        {
            "label": _("Podratçı kreditorları"),
            "value": f"{ap_open}",
            "meta": "AZN",
            "url": reverse("finance:payables"),
        },
        {
            "label": _("Gecikmiş debitor fakturaları"),
            "value": f"{overdue_inv.count()}",
            "meta": f"{overdue_total} AZN",
            "url": reverse("finance:invoices") + "?status=overdue",
        },
        {
            "label": _("Bu ay daxilolma"),
            "value": f"{cash_month}",
            "meta": "AZN",
            "url": reverse("finance:payments"),
        },
        {
            "label": _("Baş kitab — debitor qalığı"),
            "value": posted_ar_label if posted_ar is None else f"{posted_ar}",
            "meta": "AZN" if posted_ar is not None else _("Etibarlı mənbə yoxdur"),
            "url": reverse("finance:trial_balance") if posted_ar is not None else "",
        },
    ]

    work_items = build_work_list(purchases=purchases, limit=8)

    return {
        "as_of": today,
        "queue": queue,
        "mine_queues": mine_queues,
        "waiting_queues": waiting_queues,
        "indicators": indicators,
        "work_items": work_items,
        "approved_open_count": approved_open_n,
        "approved_purchases_url": reverse("finance:approved_purchases")
        + "?status=open",
        "draft_count": draft_qs.count(),
        "pending_approvals_count": pending_qs.count(),
        "unposted_je": unposted_qs.count(),
        "ap_hold_count": hold_qs.count(),
        "ar_total": ar_total,
        "ap_open": ap_open,
        "overdue_count": overdue_inv.count(),
        "overdue_total": overdue_total,
        "cash_month": cash_month,
        "paid_month_count": paid_month_qs.count(),
        "posted_ar": posted_ar,
        "invoice_ready_count": invoice_ready_n,
        "receipt_wait_count": receipt_wait_n,
    }

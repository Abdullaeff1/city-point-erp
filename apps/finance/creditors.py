"""Kreditorlar register — Faktiki/Rəsmi period balances over SupplierInvoice/Payment."""

from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.audit.services import log_action
from apps.billing.models import (
    SupplierContract,
    SupplierInvoice,
    SupplierInvoiceStatus,
    SupplierPayment,
)
from apps.finance.access import can_mutate_finance
from apps.finance.ap_services import supplier_invoice_gross
from apps.parties.models import Party

MISSING = _("Göstərilməyib")
SEVERAL = _("Bir neçə")


def _q4(val) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"))


def _q2(val) -> Decimal:
    return Decimal(str(val or 0)).quantize(Decimal("0.01"))


def parse_period(raw: str | None, *, default: date | None = None) -> tuple[date, date, str]:
    """Return (period_start, period_end_inclusive, YYYY-MM label)."""
    today = default or timezone.localdate()
    text = (raw or "").strip()
    if not text:
        text = f"{today.year:04d}-{today.month:02d}"
    try:
        year_s, month_s = text.split("-", 1)
        year, month = int(year_s), int(month_s)
        if month < 1 or month > 12:
            raise ValueError
    except (TypeError, ValueError):
        year, month = today.year, today.month
        text = f"{year:04d}-{month:02d}"
    start = date(year, month, 1)
    end = date(year, month, monthrange(year, month)[1])
    return start, end, text


def ap_liability_amount(invoice: SupplierInvoice) -> Decimal:
    """Operational AP liability from line gross — never from editable source fields."""
    return supplier_invoice_gross(invoice)


def source_amount_display(value: Decimal | None) -> str:
    if value is None:
        return str(MISSING)
    return f"{_q4(value)}"


def source_vs_ap_discrepancy(invoice: SupplierInvoice) -> dict | None:
    """When source_gross is set and differs from recognized/AP line gross."""
    if invoice.source_gross is None:
        return None
    ap_gross = ap_liability_amount(invoice)
    src = _q2(invoice.source_gross)
    ap = _q2(ap_gross)
    if src == ap:
        return None
    return {
        "source_gross": invoice.source_gross,
        "ap_gross": ap_gross,
        "diff": (src - ap).quantize(Decimal("0.01")),
        "message": _(
            "Mənbə yekün (%(src)s) AP sətir brütündən (%(ap)s) fərqlənir — "
            "posted/AP məbləği dəyişdirilməyib."
        )
        % {"src": source_amount_display(invoice.source_gross), "ap": ap},
    }


def invoice_creates_liability_as_of(
    invoice: SupplierInvoice, *, as_of_end: date
) -> bool:
    """Recognized liability still in force at end of day as_of_end.

    Commercial timing uses invoice_date elsewhere; recognition is a state flag
    (recognized_at may be wall-clock after a backdated invoice_date). Draft /
    matched / hold never create balance. A void dated after as_of_end does not
    erase that earlier period's closing balance.
    """
    was_recognized = (
        invoice.recognized_at is not None
        or invoice.status == SupplierInvoiceStatus.RECOGNIZED
    )
    if not was_recognized:
        return False
    if invoice.voided_at is not None:
        void_day = timezone.localtime(invoice.voided_at).date()
        if void_day <= as_of_end:
            return False
    elif invoice.status == SupplierInvoiceStatus.VOID:
        # Legacy void without timestamp — treat as currently void for all periods
        return False
    return True


def invoice_charge_in_period(
    invoice: SupplierInvoice, *, period_start: date, period_end: date
) -> Decimal:
    """Period charge uses AP gross when liability is active at period end and
    invoice_date falls in the period.
    """
    if not (period_start <= invoice.invoice_date <= period_end):
        return Decimal("0.00")
    if not invoice_creates_liability_as_of(invoice, as_of_end=period_end):
        return Decimal("0.00")
    return ap_liability_amount(invoice)


def payment_in_period(payment: SupplierPayment, *, period_start: date, period_end: date) -> bool:
    return period_start <= payment.paid_at <= period_end


def confirm_official(invoice: SupplierInvoice, *, actor) -> tuple[SupplierInvoice, bool]:
    """Idempotent rəsmi confirmation. Returns (invoice, created_new_confirmation).

    Requires accountant mutate rights. Does not touch recognition, payments, or JEs.
    Concurrent callers under row lock produce one confirmation and one audit event.
    """
    if not can_mutate_finance(actor):
        from apps.core.services import DomainError

        raise DomainError(_("Rəsmi təsdiq yalnız mühasib tərəfindən edilə bilər."))
    with transaction.atomic():
        inv = SupplierInvoice.objects.select_for_update().get(pk=invoice.pk)
        if inv.status == SupplierInvoiceStatus.VOID:
            from apps.core.services import DomainError

            raise DomainError(_("Void sənəd rəsmi təsdiq edilə bilməz."))
        if inv.official_confirmed_at is not None:
            return inv, False
        now = timezone.now()
        inv.official_confirmed_at = now
        inv.official_confirmed_by = actor
        inv.save(
            update_fields=[
                "official_confirmed_at",
                "official_confirmed_by",
                "updated_at",
            ]
        )
        log_action(
            action="finance.supplier_invoice.official_confirmed",
            actor=actor,
            entity=inv,
            new_values={
                "code": inv.code,
                "official_confirmed_at": now.isoformat(),
                "official_confirmed_by_id": getattr(actor, "pk", None),
            },
            message=_("Qaimə rəsmi kimi təsdiqləndi"),
            source="finance",
        )
        return inv, True


def _mix_label(values: list[str]) -> str:
    cleaned = [v.strip() for v in values if (v or "").strip()]
    uniq = list(dict.fromkeys(cleaned))
    if not uniq:
        return str(MISSING)
    if len(uniq) == 1:
        return uniq[0]
    return str(SEVERAL)


def _contract_value_display(contracts: list[SupplierContract]) -> str:
    valued = [c for c in contracts if c.value is not None]
    if not valued:
        return str(MISSING)
    if len(valued) == 1:
        c = valued[0]
        return f"{_q2(c.value)} {c.currency or 'AZN'}"
    return str(SEVERAL)


def serialize_qaima_row(invoice: SupplierInvoice, *, index: int) -> dict:
    party = invoice.supplier_party
    voen = (getattr(party, "tax_id", None) or "").strip()
    ap_gross = ap_liability_amount(invoice)
    disc = source_vs_ap_discrepancy(invoice)
    return {
        "index": index,
        "invoice": invoice,
        "code": invoice.code,
        "voen": voen or str(MISSING),
        "name": party.display_name if party else str(MISSING),
        "source_status": (invoice.source_status or "").strip()
        or invoice.get_status_display(),
        "invoice_date": invoice.invoice_date,
        "qaima_series": invoice.qaima_series or "",
        "qaima_number": invoice.qaima_number or invoice.supplier_invoice_no or "",
        "qaima_akt_type": invoice.qaima_akt_type or "",
        "main_note": invoice.main_note or invoice.notes or "",
        "extra_note": invoice.extra_note or "",
        "source_net_display": source_amount_display(invoice.source_net),
        "source_vat_display": source_amount_display(invoice.source_vat),
        "source_gross_display": source_amount_display(invoice.source_gross),
        "advance_series": invoice.advance_series or "",
        "advance_number": invoice.advance_number or "",
        "is_official": invoice.is_official,
        "ap_status": invoice.status,
        "ap_status_display": invoice.get_status_display(),
        "ap_gross": ap_gross,
        "affects_balance": invoice_creates_liability_as_of(
            invoice, as_of_end=timezone.localdate()
        ),
        "discrepancy": disc,
        "work_label": invoice.work_label or "",
        "work_category": invoice.work_category or "",
        "contract": invoice.contract,
    }


def build_creditor_register(
    *,
    period: str | None = None,
    view: str = "faktiki",
) -> dict:
    """Build main creditor table + supporting period context.

    view=faktiki: all non-void invoices in scope for listing/detail.
    view=resmi: amounts only from officially confirmed docs; list still shows
    official_count/total_count against all non-void docs (denominator stable).
    """
    period_start, period_end, period_label = parse_period(period)
    resmi = (view or "faktiki").lower() == "resmi"

    invoices = list(
        SupplierInvoice.objects.exclude(status=SupplierInvoiceStatus.VOID)
        .select_related("supplier_party", "contract", "official_confirmed_by")
        .prefetch_related(
            "lines",
            Prefetch(
                "payments",
                queryset=SupplierPayment.objects.order_by("paid_at", "id"),
            ),
        )
        .order_by("supplier_party__legal_name", "invoice_date", "id")
    )
    # Also need voided-with-timestamp for historical balance (prior periods)
    historical = list(
        SupplierInvoice.objects.filter(status=SupplierInvoiceStatus.VOID)
        .exclude(recognized_at=None)
        .select_related("supplier_party", "contract")
        .prefetch_related(
            "lines",
            Prefetch(
                "payments",
                queryset=SupplierPayment.objects.order_by("paid_at", "id"),
            ),
        )
    )
    all_for_balance = invoices + historical

    party_ids = {inv.supplier_party_id for inv in invoices}
    contracts_by_party: dict[int, list[SupplierContract]] = {}
    for c in SupplierContract.objects.filter(supplier_party_id__in=party_ids).order_by(
        "code"
    ):
        contracts_by_party.setdefault(c.supplier_party_id, []).append(c)

    by_party: dict[int, list[SupplierInvoice]] = {}
    for inv in invoices:
        by_party.setdefault(inv.supplier_party_id, []).append(inv)

    balance_by_party: dict[int, list[SupplierInvoice]] = {}
    for inv in all_for_balance:
        balance_by_party.setdefault(inv.supplier_party_id, []).append(inv)

    rows = []
    for party_id, docs in sorted(
        by_party.items(),
        key=lambda item: (item[1][0].supplier_party.legal_name or "").lower(),
    ):
        party = docs[0].supplier_party
        total_docs = len(docs)
        official_docs = [d for d in docs if d.is_official]
        official_count = len(official_docs)

        amount_docs = official_docs if resmi else docs
        # Balance universe includes historical voids for opening/closing
        bal_docs = balance_by_party.get(party_id, [])
        if resmi:
            bal_docs = [
                d
                for d in bal_docs
                if d.is_official
                or (
                    d.status == SupplierInvoiceStatus.VOID
                    and d.official_confirmed_at is not None
                )
            ]

        opening_charges = Decimal("0.00")
        opening_payments = Decimal("0.00")
        period_charges = Decimal("0.00")
        period_payments = Decimal("0.00")
        period_payment_details: list[dict] = []
        period_charge_details: list[dict] = []

        for inv in bal_docs:
            # Opening: liability as of day before period_start
            day_before = period_start - timedelta(days=1)
            if inv.invoice_date < period_start and invoice_creates_liability_as_of(
                inv, as_of_end=day_before
            ):
                opening_charges += ap_liability_amount(inv)
            charge = invoice_charge_in_period(
                inv, period_start=period_start, period_end=period_end
            )
            if charge:
                period_charges += charge
                period_charge_details.append(
                    {
                        "invoice_code": inv.code,
                        "invoice_date": inv.invoice_date,
                        "amount": charge,
                    }
                )
            for pay in inv.payments.all():
                if pay.paid_at < period_start:
                    # Only count if invoice still/was a liability conceptually —
                    # payments always reduce opening if paid before period
                    if resmi and not inv.is_official:
                        continue
                    opening_payments += _q2(pay.amount)
                elif payment_in_period(
                    pay, period_start=period_start, period_end=period_end
                ):
                    if resmi and not inv.is_official:
                        continue
                    period_payments += _q2(pay.amount)
                    period_payment_details.append(
                        {
                            "payment_id": pay.pk,
                            "amount": _q2(pay.amount),
                            "paid_at": pay.paid_at,
                            "reference": pay.reference or "",
                            "invoice_code": inv.code,
                            "invoice_date": inv.invoice_date,
                            "prior_period_invoice": inv.invoice_date < period_start,
                        }
                    )

        opening = (opening_charges - opening_payments).quantize(Decimal("0.01"))
        closing = (opening + period_charges - period_payments).quantize(Decimal("0.01"))

        works = [d.work_label for d in amount_docs] or [d.work_label for d in docs]
        cats = [d.work_category for d in amount_docs] or [d.work_category for d in docs]
        # Prefer contract work fields when invoice fields empty
        for d in docs:
            if d.contract_id:
                if not (d.work_label or "").strip() and d.contract.work_label:
                    works.append(d.contract.work_label)
                if not (d.work_category or "").strip() and d.contract.work_category:
                    cats.append(d.contract.work_category)

        contracts = contracts_by_party.get(party_id, [])
        # Contracts referenced by invoices (avoid double-count: unique by pk)
        linked = []
        seen_c = set()
        for d in docs:
            if d.contract_id and d.contract_id not in seen_c:
                seen_c.add(d.contract_id)
                linked.append(d.contract)
        if not linked:
            linked = contracts

        if resmi and official_count == 0 and opening == 0 and period_charges == 0 and period_payments == 0:
            # Still list creditor if they have unconfirmed docs? Spec: Rəsmi includes
            # only confirmed amounts — creditors with zero official activity can hide.
            continue

        rows.append(
            {
                "party": party,
                "party_id": party_id,
                "name": party.display_name,
                "voen": (party.tax_id or "").strip() or str(MISSING),
                "contract_value_display": _contract_value_display(linked),
                "contracts": linked,
                "work_display": _mix_label(works),
                "category_display": _mix_label(cats),
                "work_breakdown": sorted(
                    {w.strip() for w in works if (w or "").strip()}
                ),
                "category_breakdown": sorted(
                    {c.strip() for c in cats if (c or "").strip()}
                ),
                "opening": opening,
                "period_charges": period_charges,
                "period_payments": period_payments,
                "closing": closing,
                "official_count": official_count,
                "total_count": total_docs,
                "official_label": f"{official_count}/{total_docs} rəsmi",
                "period_charge_details": period_charge_details,
                "period_payment_details": period_payment_details,
                "documents": amount_docs if resmi else docs,
            }
        )

    return {
        "period_start": period_start,
        "period_end": period_end,
        "period_label": period_label,
        "view": "resmi" if resmi else "faktiki",
        "rows": rows,
        "row_count": len(rows),
    }


def build_creditor_detail(
    party: Party,
    *,
    period: str | None = None,
    view: str = "faktiki",
) -> dict:
    register = build_creditor_register(period=period, view=view)
    row = next((r for r in register["rows"] if r["party_id"] == party.pk), None)
    # Even if Rəsmi hid a zero-official creditor, still show qaimələr for navigation
    docs = list(
        SupplierInvoice.objects.filter(supplier_party=party)
        .exclude(status=SupplierInvoiceStatus.VOID)
        .select_related("contract", "official_confirmed_by", "supplier_party")
        .prefetch_related("lines", "payments")
        .order_by("invoice_date", "id")
    )
    resmi = (view or "faktiki").lower() == "resmi"
    list_docs = [d for d in docs if d.is_official] if resmi else docs
    qaimeler = [
        serialize_qaima_row(inv, index=i + 1) for i, inv in enumerate(list_docs)
    ]
    contracts = list(
        SupplierContract.objects.filter(supplier_party=party).order_by("code")
    )
    if row is None:
        row = {
            "party": party,
            "party_id": party.pk,
            "name": party.display_name,
            "voen": (party.tax_id or "").strip() or str(MISSING),
            "contract_value_display": _contract_value_display(contracts),
            "contracts": contracts,
            "work_display": str(MISSING),
            "category_display": str(MISSING),
            "work_breakdown": [],
            "category_breakdown": [],
            "opening": Decimal("0.00"),
            "period_charges": Decimal("0.00"),
            "period_payments": Decimal("0.00"),
            "closing": Decimal("0.00"),
            "official_count": sum(1 for d in docs if d.is_official),
            "total_count": len(docs),
            "official_label": (
                f"{sum(1 for d in docs if d.is_official)}/{len(docs)} rəsmi"
            ),
            "period_charge_details": [],
            "period_payment_details": [],
            "documents": list_docs,
        }
    return {
        **register,
        "row": row,
        "qaimeler": qaimeler,
        "contracts": contracts or row.get("contracts") or [],
    }


def parse_optional_decimal4(raw: str | None) -> Decimal | None | object:
    """Return Decimal, None for blank (missing), or raise InvalidOperation."""
    text = (raw if raw is not None else "").strip()
    if text == "":
        return None
    return Decimal(text).quantize(Decimal("0.0001"))

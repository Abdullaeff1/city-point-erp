"""Debitorlar — aylıq icarədar debitor reyestrı (İcarə = RENT only)."""

from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Prefetch, Q
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.billing.models import (
    Charge,
    ChargeSource,
    Invoice,
    InvoiceLine,
    InvoiceStatus,
    Payment,
)
from apps.leases.lease_ops import compute_lease_amounts, lease_area_m2
from apps.leases.models import Lease, LeaseStatus
from apps.parties.models import Party
from apps.residents.models import ResidentCompany

MISSING = _("Göstərilməyib")

AZ_MONTHS = {
    1: "Yanvar",
    2: "Fevral",
    3: "Mart",
    4: "Aprel",
    5: "May",
    6: "İyun",
    7: "İyul",
    8: "Avqust",
    9: "Sentyabr",
    10: "Oktyabr",
    11: "Noyabr",
    12: "Dekabr",
}

RENT_SOURCES = frozenset({ChargeSource.RENT})
DEPOSIT_SOURCES = frozenset({ChargeSource.DEPOSIT})
# Explicitly excluded from İcarə/Depozit columns
EXCLUDED_SOURCES = frozenset(
    {
        ChargeSource.SERVICE_CHARGE,
        ChargeSource.WORK_ORDER,
        ChargeSource.PARKING,
        ChargeSource.UTILITY,
        ChargeSource.ADDITIONAL,
        ChargeSource.PENALTY,
    }
)

CURRENT_LEASE = (
    LeaseStatus.ACTIVE,
    LeaseStatus.EXPIRING,
    LeaseStatus.SIGNED,
)


def _q2(val) -> Decimal:
    return Decimal(str(val or 0)).quantize(Decimal("0.01"))


def parse_period(raw: str | None, *, default: date | None = None) -> tuple[date, date, str, str]:
    today = default or timezone.localdate()
    text = (raw or "").strip()
    if not text:
        text = f"{today.year:04d}-{today.month:02d}"
    try:
        y_s, m_s = text.split("-", 1)
        year, month = int(y_s), int(m_s)
        if month < 1 or month > 12:
            raise ValueError
    except (TypeError, ValueError):
        year, month = today.year, today.month
        text = f"{year:04d}-{month:02d}"
    start = date(year, month, 1)
    end = date(year, month, monthrange(year, month)[1])
    label_az = f"{AZ_MONTHS[month]} {year}"
    return start, end, text, label_az


def _money_or_missing(amount: Decimal | None, *, rate_present: bool = True) -> dict:
    """Preserve genuine zero; missing when no authoritative value."""
    if amount is None:
        return {"missing": True, "amount": None, "display": str(MISSING)}
    amt = _q2(amount)
    if not rate_present and amt == 0:
        return {"missing": True, "amount": None, "display": str(MISSING)}
    return {"missing": False, "amount": amt, "display": f"{amt}"}


def _space_floor(lease: Lease) -> str:
    parts: list[str] = []
    spaces = []
    if lease.pk:
        for line in lease.lines.all():
            if line.space_id:
                spaces.append(line.space)
    if lease.space_id and lease.space not in spaces:
        spaces.insert(0, lease.space)
    for space in spaces:
        floor = getattr(space, "floor", None)
        bit = ""
        if floor is not None:
            bit = (floor.name or floor.code or "").strip()
        code = (space.code or getattr(space, "area_code", "") or "").strip()
        if bit and code:
            parts.append(f"{bit} · {code}")
        elif bit or code:
            parts.append(bit or code)
    return ", ".join(parts) if parts else str(MISSING)


def serialize_lease_contract(lease: Lease) -> dict:
    amounts = compute_lease_amounts(lease, factor=Decimal("1"))
    rate = Decimal(str(lease.rent_rate_per_m2 or 0))
    monthly = amounts["rent"]
    rate_present = rate > 0
    # Monthly amount: if rate path or cached rent gives a value, show it (incl. 0 with rate)
    if rate_present or Decimal(str(lease.rent or 0)) != 0:
        mebleg = _money_or_missing(monthly, rate_present=True)
    elif monthly == 0 and rate == 0:
        mebleg = _money_or_missing(None)
    else:
        mebleg = _money_or_missing(monthly, rate_present=True)
    qiymet = (
        {"missing": False, "amount": rate, "display": f"{rate}"}
        if rate_present
        else {"missing": True, "amount": None, "display": str(MISSING)}
    )
    # Genuine zero rate is unusual; treat rate==0 as missing per commercial column
    area = amounts["area_m2"] if amounts["area_m2"] > 0 else lease_area_m2(lease)
    start = lease.start_date
    return {
        "lease": lease,
        "code": lease.code,
        "tarixi": start.strftime("%d.%m.%Y") if start else str(MISSING),
        "tarixi_meaning": _("İcarə başlanğıc tarixi"),
        "qiymet": qiymet,
        "qiymet_meaning": _("AZN/m²/ay"),
        "meblegi": mebleg,
        "meblegi_meaning": _("Aylıq icarə haqqı (net)"),
        "sahe": f"{area} m²" if area and area > 0 else str(MISSING),
        "mertebe": _space_floor(lease),
        "deposit_agreed": _q2(lease.deposit) if lease.deposit is not None else None,
        "status": lease.status,
    }


def _invoice_effective_in_period(inv: Invoice, *, period_end: date) -> bool:
    """Issued (or later paid/overdue) invoice still counts for period if not voided by then."""
    if inv.status == InvoiceStatus.DRAFT:
        return False
    if not inv.issue_date:
        return False
    if inv.voided_at is not None:
        void_day = timezone.localtime(inv.voided_at).date()
        if void_day <= period_end:
            return False
    elif inv.status == InvoiceStatus.VOID:
        # Legacy void without timestamp — cannot reconstruct earlier months
        return False
    return True


def _line_buckets(invoice: Invoice) -> dict:
    """Split invoice lines into rent / deposit / service / other net amounts."""
    rent = Decimal("0.00")
    deposit = Decimal("0.00")
    service = Decimal("0.00")
    other = Decimal("0.00")
    vat = Decimal("0.00")
    for ln in invoice.lines.all():
        desc = (ln.description or "").strip()
        amt = _q2(ln.amount)
        if desc.startswith("ƏDV"):
            vat += amt
            continue
        ch = ln.charge
        if ch is None:
            other += amt
            continue
        if ch.source in RENT_SOURCES:
            rent += amt
        elif ch.source in DEPOSIT_SOURCES:
            deposit += amt
        elif ch.source == ChargeSource.SERVICE_CHARGE:
            service += amt
        else:
            other += amt
    net = rent + deposit + service + other
    # Attribute VAT proportionally to net buckets (rent/deposit get share)
    if vat and net > 0:
        rent += _q2(vat * rent / net)
        deposit += _q2(vat * deposit / net)
        service += _q2(vat * service / net)
        other += _q2(vat * other / net)
    return {
        "rent": _q2(rent),
        "deposit": _q2(deposit),
        "service": _q2(service),
        "other": _q2(other),
        "has_service": service > 0,
        "has_rent": rent > 0,
        "has_deposit": deposit > 0,
        "mixed_rent_service": rent > 0 and service > 0,
    }


def _payment_allocation(invoice: Invoice, payment: Payment, buckets: dict) -> dict:
    """Allocate payment to rent/deposit or mark unresolved (no guess for mixed)."""
    amt = _q2(payment.amount)
    if buckets["mixed_rent_service"]:
        return {
            "rent": Decimal("0.00"),
            "deposit": Decimal("0.00"),
            "unresolved": amt,
            "reason": _(
                "Fakturada həm icarə, həm xidmət haqqı var — mövcud allocation yoxdur; "
                "ödəniş İcarə sütununa yazılmayıb."
            ),
        }
    if buckets["has_deposit"] and not buckets["has_rent"] and not buckets["has_service"]:
        return {"rent": Decimal("0.00"), "deposit": amt, "unresolved": Decimal("0.00"), "reason": ""}
    if buckets["has_rent"] and not buckets["has_deposit"] and not buckets["has_service"]:
        return {"rent": amt, "deposit": Decimal("0.00"), "unresolved": Decimal("0.00"), "reason": ""}
    if buckets["has_deposit"] and buckets["has_rent"]:
        # Policy normally forbids; treat as unresolved
        return {
            "rent": Decimal("0.00"),
            "deposit": Decimal("0.00"),
            "unresolved": amt,
            "reason": _("İcarə və depozit eyni fakturada — ödəniş bölünməyib."),
        }
    # Service-only or other-only invoices: not in İcarə/Depozit
    return {
        "rent": Decimal("0.00"),
        "deposit": Decimal("0.00"),
        "unresolved": amt,
        "reason": _("Ödəniş İcarə/Depozit kateqoriyasına aid edilmədi."),
    }


def build_debtors_register(*, period: str | None = None) -> dict:
    period_start, period_end, period_key, period_label_az = parse_period(period)
    day_before = period_start - timedelta(days=1)

    companies = list(
        ResidentCompany.objects.filter(is_internal=False)
        .select_related("party")
        .order_by("name", "id")
    )
    party_ids = [c.party_id for c in companies if getattr(c, "party_id", None)]
    # Also parties linked only via legacy FK
    party_by_company: dict[int, Party] = {}
    for c in companies:
        p = getattr(c, "party", None)
        if p is None:
            p = Party.objects.filter(legacy_resident_company_id=c.pk).first()
        if p:
            party_by_company[c.pk] = p
            party_ids.append(p.pk)
    party_ids = list(set(party_ids))

    leases = list(
        Lease.objects.filter(party_id__in=party_ids)
        .select_related("space", "space__floor", "party")
        .prefetch_related("lines__space__floor", "addons")
        .order_by("-start_date", "code")
    )
    leases_by_party: dict[int, list[Lease]] = {}
    for lease in leases:
        leases_by_party.setdefault(lease.party_id, []).append(lease)

    invoices = list(
        Invoice.objects.filter(party_id__in=party_ids)
        .exclude(status=InvoiceStatus.DRAFT)
        .prefetch_related(
            Prefetch(
                "lines",
                queryset=InvoiceLine.objects.select_related("charge"),
            ),
            "payments",
        )
        .select_related("lease", "party")
    )
    invoices_by_party: dict[int, list[Invoice]] = {}
    for inv in invoices:
        invoices_by_party.setdefault(inv.party_id, []).append(inv)

    rows = []
    unresolved_all: list[dict] = []
    unbilled_note = False
    void_limitation = False

    for company in companies:
        party = party_by_company.get(company.pk)
        if party is None:
            continue
        party_leases = leases_by_party.get(party.pk, [])
        party_invoices = invoices_by_party.get(party.pk, [])

        # Leases relevant to period: current, or any with activity / opening
        lease_rows = []
        for lease in party_leases:
            if lease.status in CURRENT_LEASE:
                lease_rows.append(serialize_lease_contract(lease))
            else:
                # Include ended if invoices/payments touch period or opening
                lease_rows.append(serialize_lease_contract(lease))

        opening_rent = Decimal("0.00")
        opening_dep = Decimal("0.00")
        charge_rent = Decimal("0.00")
        charge_dep = Decimal("0.00")
        receipt_rent = Decimal("0.00")
        receipt_dep = Decimal("0.00")
        period_unresolved: list[dict] = []
        has_period_activity = False

        for inv in party_invoices:
            if inv.status == InvoiceStatus.VOID and inv.voided_at is None:
                void_limitation = True
            buckets = _line_buckets(inv)

            # Charges (hesablama) by issue_date
            if inv.issue_date and period_start <= inv.issue_date <= period_end:
                if _invoice_effective_in_period(inv, period_end=period_end):
                    charge_rent += buckets["rent"]
                    charge_dep += buckets["deposit"]
                    has_period_activity = True
            elif inv.issue_date and inv.issue_date < period_start:
                if _invoice_effective_in_period(inv, period_end=day_before):
                    opening_rent += buckets["rent"]
                    opening_dep += buckets["deposit"]

            for pay in inv.payments.all():
                if not pay.paid_at:
                    continue
                alloc = _payment_allocation(inv, pay, buckets)
                if pay.paid_at < period_start:
                    opening_rent -= alloc["rent"]
                    opening_dep -= alloc["deposit"]
                    # unresolved before period ignored in opening (not assigned)
                elif period_start <= pay.paid_at <= period_end:
                    has_period_activity = True
                    receipt_rent += alloc["rent"]
                    receipt_dep += alloc["deposit"]
                    if alloc["unresolved"]:
                        item = {
                            "invoice_code": inv.code,
                            "payment_id": pay.pk,
                            "paid_at": pay.paid_at,
                            "amount": alloc["unresolved"],
                            "reason": alloc["reason"],
                            "invoice_date": inv.issue_date,
                            "prior_charge": bool(
                                inv.issue_date and inv.issue_date < period_start
                            ),
                            "company": company.name,
                        }
                        period_unresolved.append(item)
                        unresolved_all.append(item)

        # Filter lease display: keep current always; ended only if activity or opening
        display_leases = []
        for lr in lease_rows:
            lease = lr["lease"]
            if lease.status in CURRENT_LEASE:
                display_leases.append(lr)
            else:
                # ended — keep if any invoice on this lease in opening/period math
                touched = any(
                    (inv.lease_id == lease.pk)
                    and (
                        (
                            inv.issue_date
                            and inv.issue_date <= period_end
                            and _invoice_effective_in_period(inv, period_end=period_end)
                        )
                        or any(
                            p.paid_at and p.paid_at <= period_end
                            for p in inv.payments.all()
                        )
                    )
                    for inv in party_invoices
                )
                if touched or (opening_rent or opening_dep or charge_rent or receipt_rent):
                    # Only add ended lease row if this lease specifically touched
                    if touched:
                        display_leases.append(lr)

        if not display_leases and not (
            opening_rent
            or opening_dep
            or charge_rent
            or charge_dep
            or receipt_rent
            or receipt_dep
            or period_unresolved
        ):
            # Still show tenant with no leases
            display_leases = []

        closing_rent = _q2(opening_rent + charge_rent - receipt_rent)
        closing_dep = _q2(opening_dep + charge_dep - receipt_dep)

        # Depozit: razılaşdırılmış / fakturalanmış / daxilolmuş — ayrı saxlanılır
        deposit_agreed = Decimal("0.00")
        any_agreed = False
        for lr in display_leases:
            agreed = lr.get("deposit_agreed")
            if agreed is not None:
                deposit_agreed += _q2(agreed)
                any_agreed = True
        deposit_invoiced = Decimal("0.00")
        deposit_received_total = Decimal("0.00")
        for inv in party_invoices:
            if not _invoice_effective_in_period(inv, period_end=period_end):
                continue
            buckets = _line_buckets(inv)
            if inv.issue_date and inv.issue_date <= period_end:
                deposit_invoiced += buckets["deposit"]
            for pay in inv.payments.all():
                if pay.paid_at and pay.paid_at <= period_end:
                    alloc = _payment_allocation(inv, pay, buckets)
                    deposit_received_total += alloc["deposit"]

        voen = (company.voen or getattr(party, "tax_id", "") or "").strip()
        rows.append(
            {
                "company": company,
                "party": party,
                "name": company.name,
                "voen": voen or str(MISSING),
                "leases": display_leases,
                "opening_rent": _q2(opening_rent),
                "opening_deposit": _q2(opening_dep),
                "charge_rent": _q2(charge_rent),
                "charge_deposit": _q2(charge_dep),
                "receipt_rent": _q2(receipt_rent),
                "receipt_deposit": _q2(receipt_dep),
                "closing_rent": closing_rent,
                "closing_deposit": closing_dep,
                "deposit_agreed": (
                    _money_or_missing(deposit_agreed)
                    if any_agreed
                    else _money_or_missing(None)
                ),
                "deposit_invoiced": _q2(deposit_invoiced),
                "deposit_received": _q2(deposit_received_total),
                "unresolved": period_unresolved,
            }
        )

    if Charge.objects.filter(
        party_id__in=party_ids, invoice__isnull=True, source__in=RENT_SOURCES | DEPOSIT_SOURCES
    ).exists():
        unbilled_note = True

    return {
        "period_start": period_start,
        "period_end": period_end,
        "period_key": period_key,
        "period_label_az": period_label_az,
        "rows": rows,
        "row_count": len(rows),
        "unresolved_receipts": unresolved_all,
        "service_charge_excluded": True,
        "unbilled_charges_exist": unbilled_note,
        "void_without_timestamp_limitation": void_limitation,
        "column_meanings": {
            "tarixi": _("İcarə başlanğıc tarixi (Lease.start_date)"),
            "qiymet": _("AZN/m²/ay (rent_rate_per_m2)"),
            "meblegi": _("Aylıq icarə haqqı, net (compute_lease_amounts)"),
        },
    }

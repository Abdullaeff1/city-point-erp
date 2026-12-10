"""Read-only resident company cards for the Accountant Finance portal."""

from __future__ import annotations

from decimal import Decimal

from django.utils.translation import gettext as _

from apps.core.search import filter_text_search
from apps.leases.lease_ops import compute_lease_amounts, lease_area_m2
from apps.leases.models import Lease, LeaseStatus
from apps.parties.models import Party
from apps.residents.models import ResidentCompany

# Occupancy / in-force commercial terms for the list.
CURRENT_LEASE_STATUSES = (
    LeaseStatus.ACTIVE,
    LeaseStatus.EXPIRING,
    LeaseStatus.SIGNED,
)
# Historical / closed terms shown under the company expandable / detail.
PREVIOUS_LEASE_STATUSES = (
    LeaseStatus.TERMINATED,
    LeaseStatus.RENEWED,
    LeaseStatus.AMENDED,
    LeaseStatus.APPROVED,
    LeaseStatus.DRAFT,
    LeaseStatus.NEGOTIATION,
)


def _q2(amount: Decimal | None) -> Decimal:
    return Decimal(str(amount or 0)).quantize(Decimal("0.01"))


def _money_display(*, amount: Decimal, rate: Decimal, currency: str) -> dict:
    """Monthly commercial amount: never invent lifetime totals from rent × months.

    Lease stores monthly net rent / service charge (and optional ₼/m² rates).
    Missing = no rate and no stored monthly amount. Genuine zero is preserved.
    """
    rate = Decimal(str(rate or 0))
    amount = _q2(amount)
    if rate == 0 and amount == 0:
        return {
            "missing": True,
            "amount": None,
            "display": _("Göstərilməyib"),
            "currency": currency or "AZN",
        }
    return {
        "missing": False,
        "amount": amount,
        "display": f"{amount} {currency or 'AZN'}",
        "currency": currency or "AZN",
    }


def _space_label(lease: Lease) -> str:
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
        floor_bit = ""
        if floor is not None:
            floor_bit = (floor.name or floor.code or "").strip()
        code = (space.code or space.area_code or "").strip()
        if floor_bit and code:
            parts.append(f"{floor_bit} · {code}")
        elif code:
            parts.append(code)
        elif floor_bit:
            parts.append(floor_bit)
    return ", ".join(parts) if parts else ""


def serialize_lease(lease: Lease) -> dict:
    amounts = compute_lease_amounts(lease, factor=Decimal("1"))
    currency = (lease.currency or "AZN").strip() or "AZN"
    area = amounts["area_m2"] if amounts["area_m2"] > 0 else lease_area_m2(lease)
    rent = _money_display(
        amount=amounts["rent"],
        rate=lease.rent_rate_per_m2,
        currency=currency,
    )
    # If rates are zero but cached rent is set, compute_lease_amounts already used cache.
    if rent["missing"] and Decimal(str(lease.rent or 0)) != 0:
        rent = _money_display(amount=lease.rent, rate=Decimal("1"), currency=currency)
    service = _money_display(
        amount=amounts["service_charge"],
        rate=lease.service_rate_per_m2,
        currency=currency,
    )
    if service["missing"] and Decimal(str(lease.service_charge or 0)) != 0:
        service = _money_display(
            amount=lease.service_charge, rate=Decimal("1"), currency=currency
        )
    start = lease.start_date
    end = lease.end_date
    if start and end:
        term_display = f"{start:%d.%m.%Y} – {end:%d.%m.%Y}"
    elif start:
        term_display = f"{start:%d.%m.%Y} – —"
    elif end:
        term_display = f"— – {end:%d.%m.%Y}"
    else:
        term_display = _("Göstərilməyib")
    space_label = _space_label(lease)
    return {
        "lease": lease,
        "code": lease.code,
        "status": lease.status,
        "status_display": lease.get_status_display(),
        "start_date": start,
        "end_date": end,
        "term_display": term_display,
        "space_label": space_label or _("Göstərilməyib"),
        "area_m2": area if area > 0 else None,
        "area_display": f"{area} m²" if area > 0 else _("Göstərilməyib"),
        "currency": currency,
        # Authoritative meaning: monthly net from lease_ops.compute_lease_amounts
        "monthly_rent": rent,
        "monthly_service_charge": service,
        "amount_kind": "monthly_rent",
        "amount_label": _("Aylıq icarə haqqı"),
        "service_label": _("Aylıq xidmət haqqı"),
    }


def _leases_for_party(party: Party | None):
    if party is None:
        return Lease.objects.none()
    return (
        Lease.objects.filter(party=party)
        .select_related("space", "space__floor")
        .prefetch_related("lines__space__floor", "addons")
        .order_by("-start_date", "-created_at", "code")
    )


def build_resident_row(company: ResidentCompany) -> dict:
    party = getattr(company, "party", None)
    if party is None:
        party = Party.objects.filter(legacy_resident_company_id=company.pk).first()
    leases = list(_leases_for_party(party))
    current = [serialize_lease(lease) for lease in leases if lease.status in CURRENT_LEASE_STATUSES]
    previous = [
        serialize_lease(lease) for lease in leases if lease.status not in CURRENT_LEASE_STATUSES
    ]
    # Any leftover status not listed still goes to previous for visibility.
    if not current and not previous and leases:
        previous = [serialize_lease(lease) for lease in leases]
    return {
        "company": company,
        "name": company.name,
        "voen": (company.voen or "").strip(),
        "voen_display": (company.voen or "").strip() or _("Göstərilməyib"),
        "slug": company.slug,
        "has_contract": bool(current or previous),
        "current_leases": current,
        "previous_leases": previous,
        "no_contract_label": _("Müqavilə qeyd edilməyib"),
    }


def resident_company_queryset(*, q: str = "", former: bool = False):
    """Cari rezident şirkətlər (vahid sorğu) — müqavilə/faktura/portal tələb olunmur.

    ``former=True`` cari siyahıdan çıxmış şirkətləri verir; onların fakturaları və
    borc qalıqları şirkət kartı/debitor reyestri vasitəsilə əvvəlki kimi açıqdır.
    """
    from apps.residents.membership import current_resident_companies, former_resident_companies

    base = former_resident_companies() if former else current_resident_companies()
    qs = base.select_related("party").order_by("name", "id")
    q = (q or "").strip()
    if q:
        qs = filter_text_search(qs, q, "name", "voen", "slug").distinct()
    return qs


def build_resident_rows(*, q: str = "", former: bool = False) -> tuple[list[dict], int]:
    qs = resident_company_queryset(q=q, former=former)
    # Prefetch leases through party for the page set
    party_ids = list(
        Party.objects.filter(legacy_resident_company__in=qs).values_list("id", flat=True)
    )
    leases_by_party: dict[int, list[Lease]] = {}
    lease_qs = (
        Lease.objects.filter(party_id__in=party_ids)
        .select_related("space", "space__floor")
        .prefetch_related("lines__space__floor", "addons")
        .order_by("-start_date", "-created_at", "code")
    )
    for lease in lease_qs:
        leases_by_party.setdefault(lease.party_id, []).append(lease)

    rows = []
    for company in qs:
        party = getattr(company, "party", None)
        leases = leases_by_party.get(party.id, []) if party else []
        current = [
            serialize_lease(lease)
            for lease in leases
            if lease.status in CURRENT_LEASE_STATUSES
        ]
        previous = [
            serialize_lease(lease)
            for lease in leases
            if lease.status not in CURRENT_LEASE_STATUSES
        ]
        rows.append(
            {
                "company": company,
                "name": company.name,
                "voen": (company.voen or "").strip(),
                "voen_display": (company.voen or "").strip() or _("Göstərilməyib"),
                "slug": company.slug,
                "has_contract": bool(current or previous),
                "current_leases": current,
                "previous_leases": previous,
                "no_contract_label": _("Müqavilə qeyd edilməyib"),
            }
        )
    return rows, qs.count()

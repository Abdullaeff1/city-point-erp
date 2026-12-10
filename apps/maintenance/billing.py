"""Work-order cost responsibility → resident Charge (idempotent)."""

from __future__ import annotations

from django.utils import timezone
from django.utils.translation import gettext as _

from apps.billing.models import Charge, ChargeSource
from apps.core.services import DomainError
from apps.maintenance.models import CostChargeBasis, CostResponsibility, WorkOrder
from apps.parties.resolvers import party_for_company


def resolve_cost_responsibility_input(*, raw: str | None, billable_legacy) -> str:
    """Map form POST to CostResponsibility; legacy checkbox → resident/pending."""
    value = (raw or "").strip().lower()
    if value in {c.value for c in CostResponsibility}:
        return value
    if billable_legacy:
        return CostResponsibility.RESIDENT
    return CostResponsibility.PENDING


def ensure_work_order_charge(wo: WorkOrder) -> Charge | None:
    """Create at most one WORK_ORDER Charge when resident-covered and completed."""
    if wo.cost_responsibility != CostResponsibility.RESIDENT:
        return None
    if wo.status != "completed":
        return None
    amount = wo.resident_amount
    if not amount or amount <= 0:
        return None
    existing = (
        wo.charges.filter(source=ChargeSource.WORK_ORDER).order_by("pk").first()
    )
    if existing is not None:
        return existing
    party = wo.party
    ticket = wo.ticket if wo.ticket_id else None
    if not party and ticket is not None and ticket.company_id:
        party = party_for_company(ticket.company, ensure=True)
        if party and not wo.party_id:
            wo.party = party
            wo.save(update_fields=["party"])
    if not party:
        return None
    return Charge.objects.create(
        party=party,
        space=wo.space,
        source=ChargeSource.WORK_ORDER,
        description=f"İş sifarişi {wo.code}",
        amount=amount,
        work_order=wo,
    )


def apply_cost_responsibility(
    wo: WorkOrder,
    *,
    responsibility: str,
    resident_amount=None,
    charge_basis: str = "",
    actor=None,
) -> WorkOrder:
    """Record an explicit cost-cover decision; sync legacy billable flag."""
    if responsibility not in {c.value for c in CostResponsibility}:
        raise DomainError(_("Naməlum xərc məsuliyyəti."))
    basis = (charge_basis or "").strip()
    if basis and basis not in {c.value for c in CostChargeBasis}:
        raise DomainError(_("Naməlum hesablama əsası."))

    # Pick up status/party changes from other services (e.g. already completed).
    wo.refresh_from_db()

    invoiced = (
        wo.charges.filter(source=ChargeSource.WORK_ORDER, invoice__isnull=False)
        .select_related("invoice")
        .first()
    )
    if invoiced is not None:
        amount_changed = resident_amount is not None and resident_amount != invoiced.amount
        leaving_resident = responsibility != CostResponsibility.RESIDENT
        if leaving_resident or amount_changed:
            raise DomainError(
                _("Fakturaya düşmüş təmir xərci bu ekrandan dəyişdirilə bilməz.")
            )

    if responsibility == CostResponsibility.RESIDENT:
        if resident_amount is None or resident_amount <= 0:
            raise DomainError(_("Rezident qarşılayırsa məbləğ göstərilməlidir."))
        company = wo.billing_company
        ticket = wo.ticket if wo.ticket_id else None
        if company is None and ticket is not None:
            company = ticket.company
        if company is None and not wo.party_id:
            raise DomainError(
                _("Rezident şirkəti məlum deyil — biletdən və ya tərəfdən bağlayın.")
            )
        if not wo.party_id and company is not None:
            party = party_for_company(company, ensure=True)
            if party:
                wo.party = party

    old = {
        "cost_responsibility": wo.cost_responsibility,
        "resident_amount": str(wo.resident_amount) if wo.resident_amount is not None else None,
        "billable": wo.billable,
        "cost_charge_basis": wo.cost_charge_basis,
    }
    wo.cost_responsibility = responsibility
    wo.billable = responsibility == CostResponsibility.RESIDENT
    if responsibility == CostResponsibility.RESIDENT:
        wo.resident_amount = resident_amount
        wo.cost_charge_basis = basis
    elif responsibility == CostResponsibility.BUILDING:
        # Keep internal cost history; clear resident charge intent.
        wo.resident_amount = None
        wo.cost_charge_basis = ""
    else:
        # Pending — amount may be drafted but must not bill yet.
        if resident_amount is not None:
            wo.resident_amount = resident_amount
        wo.cost_charge_basis = basis if basis else wo.cost_charge_basis

    if responsibility != CostResponsibility.PENDING:
        wo.cost_responsibility_decided_at = timezone.now()
        wo.cost_responsibility_decided_by = actor if getattr(actor, "pk", None) else None
    else:
        wo.cost_responsibility_decided_at = None
        wo.cost_responsibility_decided_by = None

    wo.save(
        update_fields=[
            "cost_responsibility",
            "cost_responsibility_decided_at",
            "cost_responsibility_decided_by",
            "cost_charge_basis",
            "resident_amount",
            "billable",
            "party",
        ]
    )
    try:
        from apps.audit.services import log_action

        log_action(
            action="work_order.cost_responsibility",
            actor=actor,
            entity=wo,
            old_values=old,
            new_values={
                "cost_responsibility": wo.cost_responsibility,
                "resident_amount": str(wo.resident_amount)
                if wo.resident_amount is not None
                else None,
                "billable": wo.billable,
                "cost_charge_basis": wo.cost_charge_basis,
                "party_id": wo.party_id,
            },
        )
    except Exception:
        pass

    ensure_work_order_charge(wo)
    return wo


def pending_cost_decision_queryset():
    """Completed WOs still waiting for an explicit cover decision."""
    from apps.maintenance.models import WorkOrderStatus

    return (
        WorkOrder.objects.filter(
            status=WorkOrderStatus.COMPLETED,
            cost_responsibility=CostResponsibility.PENDING,
        )
        .select_related("ticket", "ticket__company", "party", "space")
        .order_by("-completed_at", "-pk")
    )

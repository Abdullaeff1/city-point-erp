"""Shared test helpers for the mandatory-Management procurement policy.

Policy under test (see ``ProcurementService``):
* New rule: manual PR does **not** create ``procurement.pr``; RFQ works on SUBMITTED.
* A priced PO needs a matching, Management-approved ``procurement.commitment``
  (Admin has no bypass). New-rule commitments also grant payment authority.
* Goods receipt requires an issued (priced, SENT) PO.

These helpers walk the *real* escalation path and then record the Management
decision, so positive-path fixtures stay realistic instead of bypassing policy.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType

from apps.accounts.models import Role
from apps.core.services import DomainError
from apps.procurement.models import PRStatus, PurchaseRequest
from apps.procurement.services import (
    WF_PROCUREMENT_COMMITMENT,
    WF_PROCUREMENT_PR,
    ProcurementService,
)
from apps.workflows.models import ApprovalRequest, ApprovalStatus
from apps.workflows.services import ApprovalService

User = get_user_model()

_MGMT_USERNAME = "tst-mgmt-approver"


def management_approver():
    """Return a dedicated Management user used only to record decisions in tests."""
    user, _ = User.objects.get_or_create(
        username=_MGMT_USERNAME,
        defaults={
            "email": f"{_MGMT_USERNAME}@test.az",
            "role": Role.MANAGEMENT,
            "is_staff": True,
        },
    )
    return user


def approve_pr_via_management(pr: PurchaseRequest, *, actor, mgmt=None) -> PurchaseRequest:
    """Compatibility helper: resolve legacy pending ``procurement.pr`` if any.

    New-rule PRs have no process AR — SUBMITTED is already operable for RFQ.
    If a historical pending process AR exists, Management decides it.
    """
    del actor  # Supply no longer escalates process ARs for new PRs.
    mgmt = mgmt or management_approver()
    ct = ContentType.objects.get_for_model(PurchaseRequest)
    req = (
        ApprovalRequest.objects.filter(
            workflow_code=WF_PROCUREMENT_PR,
            status=ApprovalStatus.PENDING,
            entity_type=ct,
            entity_id=pr.pk,
        )
        .order_by("id")
        .first()
    )
    if req is not None:
        ProcurementService.decide_management_pr(
            req, approved=True, actor=mgmt, comment="test"
        )
    pr.refresh_from_db()
    return pr


def approve_pending_commitment(pr: PurchaseRequest, *, mgmt=None) -> ApprovalRequest:
    """Approve the single pending commitment request for ``pr`` as Management."""
    mgmt = mgmt or management_approver()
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
        raise AssertionError("No pending procurement commitment to approve.")
    ApprovalService.decide(req, approved=True, decided_by=mgmt, comment="test")
    return req


def approve_all_pending_commitments(pr: PurchaseRequest, *, mgmt=None) -> int:
    """Approve every pending commitment request for ``pr`` (multi-supplier awards)."""
    mgmt = mgmt or management_approver()
    ct = ContentType.objects.get_for_model(PurchaseRequest)
    pending = ApprovalRequest.objects.filter(
        workflow_code=WF_PROCUREMENT_COMMITMENT,
        status=ApprovalStatus.PENDING,
        entity_type=ct,
        entity_id=pr.pk,
    ).order_by("id")
    count = 0
    for req in pending:
        ApprovalService.decide(req, approved=True, decided_by=mgmt, comment="test")
        count += 1
    return count


def issue_priced_po(
    pr: PurchaseRequest,
    *,
    supplier,
    unit_price,
    actor,
    line_qtys=None,
    line_unit_prices=None,
    mgmt=None,
):
    """Create a priced (SENT) PO through RFQ → line quote → award → Management approve → issue."""
    from apps.procurement.models import RFQDispatchChannel

    rfq = pr.rfqs.order_by("-id").first()
    if rfq is None:
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=actor)
    resolved_qtys = ProcurementService.resolve_po_line_qtys(pr, line_qtys)
    inv_specs = [{"pr_line_id": lid, "qty": qty} for lid, qty in resolved_qtys.items()]
    inv = ProcurementService.invite_supplier_to_rfq(
        rfq,
        supplier_party=supplier,
        line_specs=inv_specs,
        actor=actor,
        dispatch_channel=RFQDispatchChannel.MANUAL,
        dispatch_ref=f"test-inv-{rfq.pk}-{supplier.pk}",
        mark_dispatched=True,
    )
    responses = []
    for lid, qty in resolved_qtys.items():
        price = (
            line_unit_prices[lid]
            if (line_unit_prices and lid in line_unit_prices)
            else unit_price
        )
        responses.append(
            {
                "pr_line_id": lid,
                "response_status": "quoted",
                "unit_price": str(price),
                "qty": str(qty),
                "vat_rate": "0",
                "price_includes_vat": True,
            }
        )
    quote = ProcurementService.add_rfq_quote_lines(
        rfq,
        supplier_party=supplier,
        actor=actor,
        invitation=inv,
        line_responses=responses,
    )
    ql_by_line = {ql.pr_line_id: ql for ql in quote.lines.all()}
    ProcurementService.award_pr_lines(
        pr,
        [
            {
                "pr_line_id": lid,
                "quote_line_id": ql_by_line[lid].pk,
                "qty": str(qty),
            }
            for lid, qty in resolved_qtys.items()
        ],
        actor=actor,
    )
    outcomes = ProcurementService.create_pos_from_awards(
        pr, actor=actor, supplier_ids=[supplier.pk]
    )
    po = next((o.po for o in outcomes if o.po is not None), None)
    if po is not None:
        return po
    approve_pending_commitment(pr, mgmt=mgmt)
    outcomes = ProcurementService.create_pos_from_awards(
        pr, actor=actor, supplier_ids=[supplier.pk]
    )
    po = next((o.po for o in outcomes if o.po is not None), None)
    if po is None:
        raise DomainError(outcomes[0].message if outcomes else "PO yaradılmadı.")
    return po


def issue_quote_po(quote, *, actor, mgmt=None):
    """Select an RFQ quote → Management approves the commitment → PO issued."""
    try:
        return ProcurementService.select_rfq_quote_and_create_po(quote, actor=actor)
    except DomainError:
        pass
    approve_pending_commitment(quote.rfq.pr, mgmt=mgmt)
    return ProcurementService.select_rfq_quote_and_create_po(quote, actor=actor)

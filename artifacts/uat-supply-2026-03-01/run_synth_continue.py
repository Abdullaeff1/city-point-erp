"""Continue interrupted synth acceptance from PR-1002 / material / 50-box / finance."""
from __future__ import annotations

import traceback
import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from apps.erp.department_dashboards import build_supply_dashboard
from apps.erp.procurement_desk import build_procurement_desk_context
from apps.finance.ap_services import (
    SupplierInvoiceService,
    open_payment_authorization_amount,
    payable_balance,
)
from apps.maintenance.fulfilment import build_material_snapshot, commit_fulfilment_plan
from apps.maintenance.models import WorkOrder, WorkOrderMaterialLine, WorkOrderPriority, WorkOrderStatus
from apps.parties.models import Party, PartyRole, PartyRoleCode
from apps.procurement.models import POLine, POStatus, PurchaseOrder, PurchaseRequest
from apps.procurement.services import ProcurementService
from apps.procurement.tests.support import (
    approve_pending_commitment,
    issue_priced_po,
    management_approver,
)
from apps.warehouse.models import SKU, SKUWarehouse, Stock, StockMovement, Warehouse, WarehouseIssue
from apps.warehouse.services import adjust_stock, confirm_issue, create_sku, request_issue_line

User = get_user_model()


def _p(*a):
    print(*a, flush=True)


def main():
    desk = User.objects.get(email="desk@citypoint.az")
    ops = User.objects.get(email="sd-ops@citypoint.az")
    mgr = management_approver()
    acct = User.objects.get(email="accountant@citypoint.az")
    c = Client()
    c.force_login(desk)

    run = "60C8CD"
    pr = PurchaseRequest.objects.get(code="PR-1002")
    line = WorkOrderMaterialLine.objects.get(pk=pr.lines.get().fulfilment_material_line_id)
    wo = line.work_order
    sku = line.sku
    wh_r = Warehouse.objects.get(code=f"REP-UAT-{run}")
    wh_c = Warehouse.objects.get(code=f"CLN-UAT-{run}")

    # Finish commitment → PO → receive for uncovered 4
    sa, _ = Party.objects.get_or_create(legal_name=f"UAT Mat Sup {run}")
    PartyRole.objects.get_or_create(party=sa, role=PartyRoleCode.SUPPLIER)
    try:
        po_m = ProcurementService.create_po_from_pr(
            pr, supplier_party=sa, actor=desk, unit_price="2.00"
        )
    except Exception:
        approve_pending_commitment(pr, mgmt=mgr)
        po_m = ProcurementService.create_po_from_pr(
            pr, supplier_party=sa, actor=desk, unit_price="2.00"
        )
    _p("PO_MAT", po_m.code, po_m.status)
    ProcurementService.receive_po(
        po_m, warehouse=wh_r, actor=desk, receive_mode="full", operation_key=uuid.uuid4().hex
    )
    snap2 = build_material_snapshot(line, preferred_warehouse_id=wh_r.id)
    _p(
        "AFTER_RECV4",
        "issued",
        snap2.issued,
        "uncovered",
        snap2.uncovered,
        "prop",
        snap2.proposed_issue_by_wh.get(wh_r.id),
        "on_order",
        snap2.on_order,
    )
    # Confirm prior issue of 6 if still open
    for iss in wo.warehouse_issues.all():
        if iss.status == "OPEN":
            confirm_issue(
                iss,
                actor=desk,
                lines=[
                    {
                        "id": iss.lines.get(sku=sku).pk,
                        "issued_qty": str(iss.lines.get(sku=sku).requested_qty),
                        "unit_cost": "1",
                    }
                ],
            )
            _p("CONFIRMED", iss.code)
    snap2 = build_material_snapshot(line, preferred_warehouse_id=wh_r.id)
    if snap2.proposed_issue_by_wh.get(wh_r.id, 0) > 0:
        commit_fulfilment_plan(
            wo,
            actor=desk,
            line_plans=[
                {"line_id": line.id, "use_default": True, "preferred_warehouse_id": wh_r.id}
            ],
        )
        open_issue = wo.warehouse_issues.filter(status="OPEN").order_by("-id").first()
        if open_issue:
            confirm_issue(
                open_issue,
                actor=desk,
                lines=[
                    {
                        "id": open_issue.lines.get(sku=sku).pk,
                        "issued_qty": str(open_issue.lines.get(sku=sku).requested_qty),
                        "unit_cost": "1",
                    }
                ],
            )
            _p("CONFIRMED2", open_issue.code)
    final = build_material_snapshot(line)
    _p("FINAL_MAT", "issued", final.issued, "uncovered", final.uncovered, "required", final.required)

    # Alternate warehouse path
    adjust_stock(sku=sku, warehouse=wh_c, new_quantity="4", reason="seed clean", actor=desk)
    Stock.objects.filter(sku=sku, warehouse=wh_r).update(
        quantity=Decimal("8"), reserved_quantity=Decimal("2")
    )
    alt_wo = WorkOrder.objects.create(
        code=f"WO-UATSD-ALT-{run}",
        title="Alt anbar",
        status=WorkOrderStatus.OPEN,
        priority=WorkOrderPriority.NORMAL,
    )
    from apps.maintenance.fulfilment import add_material_requirement

    alt_line = add_material_requirement(alt_wo, sku=sku, required_qty="10", actor=desk)
    alt_res = commit_fulfilment_plan(
        alt_wo,
        actor=desk,
        line_plans=[
            {
                "line_id": alt_line.id,
                "use_default": False,
                "allocations": {wh_r.id: "6", wh_c.id: "4"},
                "purchase_qty": "0",
                "fingerprint": build_material_snapshot(alt_line).fingerprint,
            }
        ],
    )
    _p(
        "ALT_WH",
        sorted({i.warehouse.code for i in alt_res["issues"]}),
        "pr",
        getattr(alt_res.get("pr"), "code", None),
    )

    # Receipt without prior SKUWarehouse
    wh_new = Warehouse.objects.create(code=f"NEW-UAT-{run}", name="Yeni anbar UAT")
    sku2 = SKU.objects.create(
        code=f"MLZ-UAT-{run}", name=f"Salfet UAT {run}", unit="qutu", reorder_level=0
    )
    assert not SKUWarehouse.objects.filter(sku=sku2).exists()
    sup, _ = Party.objects.get_or_create(legal_name=f"UAT Sup {run}")
    PartyRole.objects.get_or_create(party=sup, role=PartyRoleCode.SUPPLIER)
    pr2 = ProcurementService.create_manual_pr(
        actor=desk,
        title=f"UAT PR link {run}",
        lines=[{"sku_id": sku2.pk, "description": sku2.name, "qty": "10", "unit": "qutu"}],
    )
    po2 = issue_priced_po(pr2, supplier=sup, unit_price="1.5", actor=desk, mgmt=mgr)
    key = uuid.uuid4().hex
    ProcurementService.receive_po(
        po2, warehouse=wh_new, actor=desk, operation_key=key, receive_mode="full"
    )
    _p(
        "LINK",
        SKUWarehouse.objects.filter(sku=sku2, warehouse=wh_new).count(),
        "QTY",
        Stock.objects.get(sku=sku2, warehouse=wh_new).quantity,
    )
    rp = ProcurementService.receive_po(
        po2, warehouse=wh_new, actor=desk, operation_key=key, receive_mode="full"
    )
    _p(
        "REPLAY",
        getattr(rp, "receipt_replayed", None),
        "LINKS",
        SKUWarehouse.objects.filter(sku=sku2, warehouse=wh_new).count(),
        "MOVES",
        StockMovement.objects.filter(sku=sku2, warehouse=wh_new).count(),
    )
    _p(
        "WH_LIST",
        sku2.code
        in c.get(reverse("erp:warehouse"), {"warehouse": str(wh_new.pk)}).content.decode(),
    )

    # 50 boxes split
    box = create_sku(
        code=f"BOX-UAT-{run}",
        name=f"Qutu UAT {run}",
        unit="qutu",
        warehouses=[{"warehouse": wh_new, "reorder_level": "0"}],
        actor=desk,
    )
    pr50 = ProcurementService.create_manual_pr(
        actor=desk,
        title=f"UAT 50 qutu {run}",
        lines=[{"sku_id": box.pk, "description": box.name, "qty": "50", "unit": "qutu"}],
    )
    pr_line = pr50.lines.get()
    pa, _ = Party.objects.get_or_create(legal_name=f"UAT A {run}")
    pb, _ = Party.objects.get_or_create(legal_name=f"UAT B {run}")
    PartyRole.objects.get_or_create(party=pa, role=PartyRoleCode.SUPPLIER)
    PartyRole.objects.get_or_create(party=pb, role=PartyRoleCode.SUPPLIER)
    po_a = PurchaseOrder.objects.create(
        code=f"PO-A-{run}", supplier_party=pa, status=POStatus.SENT, pr=pr50
    )
    po_b = PurchaseOrder.objects.create(
        code=f"PO-B-{run}", supplier_party=pb, status=POStatus.SENT, pr=pr50
    )
    pol_a = POLine.objects.create(
        po=po_a, description=box.name, sku=box, qty=Decimal("30"), unit_price=Decimal("3"), pr_line=pr_line
    )
    pol_b = POLine.objects.create(
        po=po_b, description=box.name, sku=box, qty=Decimal("20"), unit_price=Decimal("3.2"), pr_line=pr_line
    )
    ProcurementService.receive_po(
        po_a,
        warehouse=wh_new,
        actor=desk,
        line_qtys={pol_a.pk: Decimal("30")},
        receive_mode="full",
        operation_key=uuid.uuid4().hex,
    )
    ProcurementService.receive_po(
        po_b,
        warehouse=wh_new,
        actor=desk,
        line_qtys={pol_b.pk: Decimal("12")},
        receive_mode="partial",
        operation_key=uuid.uuid4().hex,
    )
    pol_a.refresh_from_db()
    pol_b.refresh_from_db()
    recv_a = pol_a.received_qty
    recv_b = pol_b.received_qty
    _p("RECV_SPLIT", "A", recv_a, "B", recv_b, "TOTAL", recv_a + recv_b, "OUT", Decimal("50") - (recv_a + recv_b))
    po_a.refresh_from_db()
    po_b.refresh_from_db()
    _p("PO_STATUS", po_a.code, po_a.status, po_b.code, po_b.status)

    # Desk CTA for partial should point to supplier B
    desk_ctx = build_procurement_desk_context(po_status="partial", can_edit=True)
    part_card = next(q for q in build_supply_dashboard(desk)["queues"] if "Qismən" in q["label"])
    _p("PARTIAL_PARITY", part_card["count"], desk_ctx["purchase_total"])
    # Find receive action URL for PR50 / po_b
    html_partial = c.get(reverse("erp:procurement") + "?po_status=partial").content.decode()
    _p("PARTIAL_HAS_POB", po_b.code in html_partial)
    _p("PARTIAL_HAS_RECEIVE_LABEL", "Qəbulu qeyd et" in html_partial)

    ProcurementService.receive_po(
        po_b,
        warehouse=wh_new,
        actor=desk,
        line_qtys={pol_b.pk: Decimal("8")},
        receive_mode="partial",
        operation_key=uuid.uuid4().hex,
    )
    pol_b.refresh_from_db()
    recv_b2 = pol_b.received_qty
    _p("RECV_FINAL", "B", recv_b2, "TOTAL", recv_a + recv_b2)

    issue5_wo = WorkOrder.objects.create(
        code=f"WO-UATSD-ISS5-{run}",
        title="Issue 5",
        status=WorkOrderStatus.OPEN,
        priority=WorkOrderPriority.NORMAL,
    )
    iss = request_issue_line(
        work_order=issue5_wo, warehouse=wh_new, sku=box, quantity=Decimal("5"), actor=desk
    )
    issue_doc = iss if isinstance(iss, WarehouseIssue) else WarehouseIssue.objects.filter(work_order=issue5_wo).latest("id")
    confirm_issue(
        issue_doc,
        actor=desk,
        lines=[{"id": issue_doc.lines.get(sku=box).pk, "issued_qty": "5", "unit_cost": "3"}],
    )
    box_stock = Stock.objects.get(sku=box, warehouse=wh_new)
    _p("BOX_STOCK_AFTER_ISSUE5", box_stock.quantity, "PO_RECV_REMAINS", recv_a + recv_b2)

    lit = create_sku(
        code=f"LIT-UAT-{run}",
        name=f"Maye UAT {run}",
        unit="litr",
        warehouses=[{"warehouse": wh_new, "reorder_level": "0"}],
        actor=desk,
    )
    pr_mix = ProcurementService.create_manual_pr(
        actor=desk,
        title=f"UAT mixed {run}",
        lines=[
            {"sku_id": box.pk, "description": box.name, "qty": "2", "unit": "qutu"},
            {"sku_id": lit.pk, "description": lit.name, "qty": "5", "unit": "litr"},
        ],
    )
    _p("MIXED_UNITS", list(pr_mix.lines.values_list("unit", "qty")))

    # Finance on authorized PO
    try:
        fin_sku = create_sku(
            code=f"FIN-UAT-{run}",
            name=f"Fin material {run}",
            unit="eded",
            warehouses=[{"warehouse": wh_new, "reorder_level": "0"}],
            actor=desk,
        )
        pr_fin = ProcurementService.create_manual_pr(
            actor=desk,
            title=f"UAT FIN {run}",
            lines=[{"sku_id": fin_sku.pk, "description": fin_sku.name, "qty": "10", "unit": "eded"}],
        )
        po_fin = issue_priced_po(pr_fin, supplier=pa, unit_price="9.00", actor=desk, mgmt=mgr)
        ProcurementService.receive_po(
            po_fin, warehouse=wh_new, actor=desk, receive_mode="full", operation_key=uuid.uuid4().hex
        )
        pol_fin = po_fin.lines.get()
        inv = SupplierInvoiceService.create_draft(
            supplier_party=pa,
            supplier_invoice_no=f"INV-FIN-{run}",
            lines=[
                {"po_line": pol_fin, "qty_invoiced": Decimal("10"), "unit_price": Decimal("9.00")}
            ],
            actor=acct,
        )
        matched = SupplierInvoiceService.validate_and_match_or_hold(inv, actor=acct)
        recognized = SupplierInvoiceService.recognize_payable(matched, actor=acct)
        headroom = SupplierInvoiceService.commitment_payment_headroom(recognized)
        second_ar = "none"
        try:
            SupplierInvoiceService.request_supplier_payment(
                recognized, amount=Decimal("40.00"), actor=acct
            )
            second_ar = "CREATED"
        except Exception as exc:
            second_ar = f"{type(exc).__name__}:{exc}"
        pay = SupplierInvoiceService.settle_under_commitment(
            recognized, amount=Decimal("40.00"), actor=acct, reference=f"UAT-SYNTH-{run}"
        )
        recognized.refresh_from_db()
        cross_fail = "none"
        try:
            # Ensure B received so invoice can match
            inv_b = SupplierInvoiceService.create_draft(
                supplier_party=pb,
                supplier_invoice_no=f"INV-B-{run}",
                lines=[
                    {"po_line": pol_b, "qty_invoiced": Decimal("20"), "unit_price": Decimal("3.20")}
                ],
                actor=acct,
            )
            matched_b = SupplierInvoiceService.validate_and_match_or_hold(inv_b, actor=acct)
            rec_b = SupplierInvoiceService.recognize_payable(matched_b, actor=acct)
            SupplierInvoiceService.settle_under_commitment(
                rec_b, amount=Decimal("10.00"), actor=acct, reference=f"UAT-CROSS-{run}"
            )
            cross_fail = "UNEXPECTED_OK"
        except Exception as exc:
            cross_fail = f"{type(exc).__name__}:{exc}"
        _p(
            "FIN",
            recognized.code,
            recognized.status,
            "payable",
            payable_balance(recognized),
            "headroom",
            headroom,
            "open_auth",
            open_payment_authorization_amount(recognized),
            "pay",
            pay.amount,
            "second_ar",
            second_ar,
            "cross",
            cross_fail,
        )
    except Exception as exc:
        _p("FIN_SETUP_ERR", type(exc).__name__, exc)
        traceback.print_exc()

    # Directory denial + ops scope checks
    c.force_login(ops)
    _p("ops_resident_create", c.get(reverse("erp:resident_create")).status_code)
    r_post = c.post(reverse("erp:resident_create"), {"name": "HACK", "slug": "hack-uat"})
    _p("ops_resident_post", r_post.status_code)
    before = PurchaseRequest.objects.filter(code="PR-1002").first().updated_at
    # Denied mutate: ops try approve commitment as self
    from apps.workflows.models import ApprovalRequest, ApprovalStatus
    from apps.workflows.services import ApprovalService

    pending = ApprovalRequest.objects.filter(
        workflow_code="procurement.commitment", status=ApprovalStatus.PENDING
    ).first()
    if pending:
        try:
            ApprovalService.decide(pending, approved=True, decided_by=ops, comment="ops self")
            _p("OPS_APPROVE", "UNEXPECTED")
        except Exception as exc:
            _p("OPS_APPROVE_DENIED", type(exc).__name__, str(exc)[:120])
            pending.refresh_from_db()
            _p("OPS_APPROVE_STATUS", pending.status)

    # Unrelated dept ticket view
    from apps.tickets.models import Ticket

    sec = Ticket.objects.filter(department__code="security").first() or Ticket.objects.exclude(
        department_id=8
    ).first()
    if sec:
        _p(
            "ops_unrelated_ticket",
            sec.code,
            c.get(reverse("erp:ticket_detail", kwargs={"code": sec.code})).status_code,
        )

    _p(
        "OK_CONTINUE",
        run,
        wo.code,
        pr.code,
        po_m.code,
        box.code,
        po_a.code,
        po_b.code,
        pr50.code,
    )


main()

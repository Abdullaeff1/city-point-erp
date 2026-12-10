"""Synth-only acceptance core (run inside web-synth via manage.py shell)."""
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
from apps.maintenance.access import can_view_work_order
from apps.maintenance.fulfilment import (
    add_material_requirement,
    build_material_snapshot,
    commit_fulfilment_plan,
)
from apps.maintenance.models import WorkOrder, WorkOrderPriority, WorkOrderStatus
from apps.parties.models import Party, PartyRole, PartyRoleCode
from apps.procurement.models import POLine, POStatus, PurchaseOrder
from apps.procurement.services import ProcurementService
from apps.procurement.tests.support import (
    approve_pr_via_management,
    issue_priced_po,
    management_approver,
)
from apps.property.models import Space
from apps.residents.models import ResidentCompany
from apps.tickets.access import can_mutate_ticket
from apps.tickets.models import RoutingRule, Ticket, TicketPriority, TicketStatus
from apps.tickets.services import create_work_order_from_ticket
from apps.warehouse.models import SKU, SKUWarehouse, Stock, StockMovement, Warehouse
from apps.warehouse.services import adjust_stock, confirm_issue, create_sku, request_issue_line

User = get_user_model()


def _p(*args):
    print(*args, flush=True)


def main():
    desk = User.objects.get(email="desk@citypoint.az")
    ops = User.objects.get(email="sd-ops@citypoint.az")
    resident = User.objects.get(email="office@asbc.az")
    mgr = management_approver()
    company = ResidentCompany.objects.get(slug="asbc")
    space = Space.objects.filter(code__icontains="232").first() or Space.objects.filter(
        resident=company
    ).first()

    rules = list(
        RoutingRule.objects.filter(wo_eligible=True, is_active=True).select_related(
            "subcategory", "subcategory__category", "department"
        )[:15]
    )
    _p(
        "eligible_rules",
        [
            (
                r.subcategory.category_id,
                r.subcategory.category.name,
                r.subcategory_id,
                r.subcategory.name,
                r.department_id,
            )
            for r in rules
        ],
    )
    rule = rules[0]
    run_pre = uuid.uuid4().hex[:6].upper()
    code = f"TK-UATSD-{run_pre}"
    t = Ticket.objects.create(
        code=code,
        company=company,
        space=space,
        category=rule.subcategory.category,
        subcategory=rule.subcategory,
        description="UATSD Ofis işıq təmiri (routing)",
        priority=TicketPriority.NORMAL,
        status=TicketStatus.SENT,
        requester=resident,
        department_id=rule.department_id,
    )
    _p(
        "ticket",
        t.code,
        "dept",
        t.department_id,
        "wo_eligible",
        t.wo_eligible,
        "can",
        can_mutate_ticket(desk, t),
    )
    wo = create_work_order_from_ticket(t, actor=desk)
    try:
        create_work_order_from_ticket(t, actor=desk)
        dup = "NO_ERROR"
    except Exception as exc:
        dup = f"{type(exc).__name__}:{exc}"
    _p("WO", wo.code, "DUP", dup, "N", WorkOrder.objects.filter(ticket=t).count())
    _p("SCOPE ops", can_view_work_order(ops, wo), "head", can_view_work_order(desk, wo))

    c = Client()
    c.force_login(ops)
    _p("ops_wo_http", c.get(reverse("erp:work_order_detail", kwargs={"code": wo.code})).status_code)
    _p("ops_resident_create", c.get(reverse("erp:resident_create")).status_code)
    c.force_login(desk)
    _p("ticket_http", c.get(reverse("erp:ticket_detail", kwargs={"code": t.code})).status_code)
    _p("wo_http", c.get(reverse("erp:work_order_detail", kwargs={"code": wo.code})).status_code)
    html = c.get(reverse("erp:ticket_detail", kwargs={"code": t.code})).content.decode()
    _p("ticket_has_geri", "data-cp-portal-back" in html)
    _p("wo_link_from_ticket", f"/erp/work-orders/{wo.code}/" in html)

    run = run_pre
    wh_c, _ = Warehouse.objects.get_or_create(code=f"CLN-UAT-{run}", defaults={"name": "Təmizlik UAT"})
    wh_r, _ = Warehouse.objects.get_or_create(code=f"REP-UAT-{run}", defaults={"name": "Təmir UAT"})
    sku = create_sku(
        code=f"BRUSH-UAT-{run}",
        name=f"Fırça UAT {run}",
        unit="eded",
        warehouses=[
            {"warehouse": wh_c, "reorder_level": "5"},
            {"warehouse": wh_r, "reorder_level": "10"},
        ],
        actor=desk,
    )
    _p(
        "SKU_LINKS",
        list(SKUWarehouse.objects.filter(sku=sku).values_list("warehouse__code", "reorder_level")),
    )
    _p("search", sku.code in c.get(reverse("erp:warehouse"), {"q": sku.code}).content.decode())

    # Zero stock + dual mins visible
    adjust_stock(sku=sku, warehouse=wh_r, new_quantity="8", reason="seed repair", actor=desk)
    other_wo = WorkOrder.objects.create(
        code=f"WO-UATSD-OTH-{run}",
        title="Digər rezerv",
        status=WorkOrderStatus.OPEN,
        priority=WorkOrderPriority.NORMAL,
    )
    request_issue_line(
        work_order=other_wo,
        warehouse=wh_r,
        sku=sku,
        quantity=Decimal("2"),
        actor=desk,
    )
    main_wo = WorkOrder.objects.create(
        code=f"WO-UATSD-MAT-{run}",
        title="Fırça material UAT",
        status=WorkOrderStatus.OPEN,
        priority=WorkOrderPriority.NORMAL,
        ticket=t,
    )
    line = add_material_requirement(main_wo, sku=sku, required_qty="10", actor=desk)
    snap = build_material_snapshot(line, preferred_warehouse_id=wh_r.id)
    avail_map = {w.warehouse.id: w.available for w in snap.warehouses}
    _p(
        "MAT_SNAP",
        "avail",
        avail_map.get(wh_r.id),
        "uncovered",
        snap.uncovered,
        "issue",
        snap.proposed_issue_by_wh.get(wh_r.id),
        "buy",
        snap.proposed_purchase,
        "action",
        snap.action,
    )
    result = commit_fulfilment_plan(
        main_wo,
        actor=desk,
        line_plans=[
            {
                "line_id": line.id,
                "use_default": True,
                "preferred_warehouse_id": wh_r.id,
            }
        ],
    )
    stock = Stock.objects.get(sku=sku, warehouse=wh_r)
    _p(
        "AFTER_PREP",
        "phys",
        stock.quantity,
        "res",
        stock.reserved_quantity,
        "issues",
        [i.code for i in result["issues"]],
        "pr",
        getattr(result.get("pr"), "code", None),
    )
    # Confirm issue of 6
    issue = result["issues"][0]
    confirm_issue(
        issue,
        actor=desk,
        lines=[{"id": issue.lines.get(sku=sku).pk, "issued_qty": "6", "unit_cost": "1"}],
    )
    pr = result["pr"]
    approve_pr_via_management(pr, actor=desk)
    sup_m, _ = Party.objects.get_or_create(legal_name=f"UAT Mat Sup {run}")
    PartyRole.objects.get_or_create(party=sup_m, role=PartyRoleCode.SUPPLIER)
    po_m = issue_priced_po(pr, supplier=sup_m, unit_price="2.00", actor=mgr)
    ProcurementService.receive_po(
        po_m, warehouse=wh_r, actor=desk, receive_mode="full", operation_key=uuid.uuid4().hex
    )
    snap2 = build_material_snapshot(line, preferred_warehouse_id=wh_r.id)
    _p("AFTER_RECV4", "issued", snap2.issued, "uncovered", snap2.uncovered, "prop", snap2.proposed_issue_by_wh.get(wh_r.id))
    commit_fulfilment_plan(
        main_wo,
        actor=desk,
        line_plans=[{"line_id": line.id, "use_default": True, "preferred_warehouse_id": wh_r.id}],
    )
    open_issue = main_wo.warehouse_issues.filter(status="OPEN").order_by("-id").first()
    if open_issue:
        confirm_issue(
            open_issue,
            actor=desk,
            lines=[{"id": open_issue.lines.get(sku=sku).pk, "issued_qty": "4", "unit_cost": "1"}],
        )
    final = build_material_snapshot(line)
    _p("FINAL_MAT", "issued", final.issued, "uncovered", final.uncovered)

    # Alternate warehouse path
    adjust_stock(sku=sku, warehouse=wh_c, new_quantity="4", reason="seed clean", actor=desk)
    alt_wo = WorkOrder.objects.create(
        code=f"WO-UATSD-ALT-{run}",
        title="Alt anbar",
        status=WorkOrderStatus.OPEN,
        priority=WorkOrderPriority.NORMAL,
    )
    # Reset stock on repair for clean alt scenario: need fresh sku state — use current avail
    # Prefer explicit allocations 6 repair + 4 clean after restoring repair physical
    # Current repair after previous journey may be low; top up for alt demo.
    Stock.objects.filter(sku=sku, warehouse=wh_r).update(quantity=Decimal("8"), reserved_quantity=Decimal("2"))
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
    approve_pr_via_management(pr2, actor=desk)
    po2 = issue_priced_po(pr2, supplier=sup, unit_price="1.5", actor=mgr)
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

    # 50 boxes / A30 / B20→12 then 8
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
    approve_pr_via_management(pr50, actor=desk)
    # Split via two POs manually from same PR line
    pr_line = pr50.lines.get()
    sa, _ = Party.objects.get_or_create(legal_name=f"UAT A {run}")
    sb, _ = Party.objects.get_or_create(legal_name=f"UAT B {run}")
    PartyRole.objects.get_or_create(party=sa, role=PartyRoleCode.SUPPLIER)
    PartyRole.objects.get_or_create(party=sb, role=PartyRoleCode.SUPPLIER)
    po_a = PurchaseOrder.objects.create(
        code=f"PO-A-{run}", supplier_party=sa, status=POStatus.SENT, pr=pr50
    )
    po_b = PurchaseOrder.objects.create(
        code=f"PO-B-{run}", supplier_party=sb, status=POStatus.SENT, pr=pr50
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
    # Recompute PR received via service helpers if available
    from apps.procurement.models import GoodsReceiptLine

    recv_a = sum(
        GoodsReceiptLine.objects.filter(po_line=pol_a).values_list("qty", flat=True),
        Decimal("0"),
    )
    recv_b = sum(
        GoodsReceiptLine.objects.filter(po_line=pol_b).values_list("qty", flat=True),
        Decimal("0"),
    )
    _p("RECV_SPLIT", "A", recv_a, "B", recv_b, "TOTAL", recv_a + recv_b, "OUT", Decimal("50") - (recv_a + recv_b))
    po_a.refresh_from_db()
    po_b.refresh_from_db()
    _p("PO_STATUS", po_a.status, po_b.status)
    ProcurementService.receive_po(
        po_b,
        warehouse=wh_new,
        actor=desk,
        line_qtys={pol_b.pk: Decimal("8")},
        receive_mode="partial",
        operation_key=uuid.uuid4().hex,
    )
    recv_b2 = sum(
        GoodsReceiptLine.objects.filter(po_line=pol_b).values_list("qty", flat=True),
        Decimal("0"),
    )
    _p("RECV_FINAL", "B", recv_b2, "TOTAL", recv_a + recv_b2)
    # Issue 5 boxes
    issue5_wo = WorkOrder.objects.create(
        code=f"WO-UATSD-ISS5-{run}",
        title="Issue 5",
        status=WorkOrderStatus.OPEN,
        priority=WorkOrderPriority.NORMAL,
    )
    iss = request_issue_line(
        work_order=issue5_wo,
        warehouse=wh_new,
        sku=box,
        quantity=Decimal("5"),
        actor=desk,
    )
    # request_issue_line may return Issue or IssueLine depending on API
    from apps.warehouse.models import Issue

    if isinstance(iss, Issue):
        issue_doc = iss
    else:
        issue_doc = iss.issue if hasattr(iss, "issue") else Issue.objects.filter(work_order=issue5_wo).latest("id")
    confirm_issue(
        issue_doc,
        actor=desk,
        lines=[{"id": issue_doc.lines.get(sku=box).pk, "issued_qty": "5", "unit_cost": "3"}],
    )
    box_stock = Stock.objects.get(sku=box, warehouse=wh_new)
    _p("BOX_STOCK_AFTER_ISSUE5", box_stock.quantity, "PO_RECV_REMAINS", recv_a + recv_b2)

    # Mixed units — do not sum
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
    _p(
        "MIXED_UNITS",
        list(pr_mix.lines.values_list("unit", "qty")),
    )

    # Finance on a properly authorized PO (single-mgmt commitment → settle under headroom)
    try:
        acct = User.objects.get(email="accountant@citypoint.az")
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
        approve_pr_via_management(pr_fin, actor=desk)
        po_fin = issue_priced_po(pr_fin, supplier=sa, unit_price="9.00", actor=mgr)
        ProcurementService.receive_po(
            po_fin, warehouse=wh_new, actor=desk, receive_mode="full", operation_key=uuid.uuid4().hex
        )
        pol_fin = po_fin.lines.get()
        inv = SupplierInvoiceService.create_draft(
            supplier_party=sa,
            supplier_invoice_no=f"INV-FIN-{run}",
            lines=[
                {
                    "po_line": pol_fin,
                    "qty_invoiced": Decimal("10"),
                    "unit_price": Decimal("9.00"),
                }
            ],
            actor=acct,
        )
        matched = SupplierInvoiceService.validate_and_match_or_hold(inv, actor=acct)
        recognized = SupplierInvoiceService.recognize_payable(matched, actor=acct)
        headroom = SupplierInvoiceService.commitment_payment_headroom(recognized)
        # Expect no second Management payment AR when commitment covers amount
        second_ar_blocked = False
        try:
            SupplierInvoiceService.request_supplier_payment(
                recognized, amount=Decimal("40.00"), actor=acct
            )
        except Exception as exc:
            second_ar_blocked = "rəhbərlik" in str(exc).lower() or "səlahiyyət" in str(exc).lower() or "DomainError" in type(exc).__name__
            _p("SECOND_AR", type(exc).__name__, str(exc)[:160], "blocked_flag", second_ar_blocked)
        pay = SupplierInvoiceService.settle_under_commitment(
            recognized,
            amount=Decimal("40.00"),
            actor=acct,
            reference=f"UAT-SYNTH-{run}",
        )
        recognized.refresh_from_db()
        # Cross-supplier funding must fail
        cross_fail = None
        try:
            inv_b = SupplierInvoiceService.create_draft(
                supplier_party=sb,
                supplier_invoice_no=f"INV-B-{run}",
                lines=[
                    {
                        "po_line": pol_b,
                        "qty_invoiced": Decimal("20"),
                        "unit_price": Decimal("3.20"),
                    }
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
            "headroom_before",
            headroom,
            "open_auth",
            open_payment_authorization_amount(recognized),
            "pay",
            getattr(pay, "amount", None),
            "cross",
            cross_fail,
        )
    except Exception as exc:
        _p("FIN_SETUP_ERR", type(exc).__name__, exc)
        traceback.print_exc()

    part = next(q for q in build_supply_dashboard(desk)["queues"] if "Qismən" in q["label"])
    desk_ctx = build_procurement_desk_context(po_status="partial", can_edit=True)
    _p(
        "PARTIAL_PARITY",
        part["count"],
        desk_ctx["purchase_total"],
        part["count"] == desk_ctx["purchase_total"],
    )
    _p(
        "OK",
        run,
        t.code,
        wo.code,
        sku.code,
        sku2.code,
        box.code,
        pr50.code,
        po_a.code,
        po_b.code,
    )


main()

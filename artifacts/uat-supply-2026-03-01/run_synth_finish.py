# -*- coding: utf-8 -*-
"""Finish remaining synth acceptance steps (UTF-8 safe via docker exec open())."""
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
from apps.maintenance.fulfilment import build_material_snapshot
from apps.maintenance.models import WorkOrder, WorkOrderMaterialLine, WorkOrderPriority, WorkOrderStatus
from apps.parties.models import Party, PartyRole, PartyRoleCode
from apps.procurement.models import POLine, POStatus, PurchaseOrder, PurchaseRequest
from apps.procurement.services import ProcurementService
from apps.procurement.tests.support import issue_priced_po, management_approver
from apps.warehouse.models import IssueStatus, SKU, Stock, Warehouse, WarehouseIssue
from apps.warehouse.services import confirm_issue, create_sku, request_issue_line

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
    wh_new = Warehouse.objects.get(code=f"NEW-UAT-{run}")
    box = SKU.objects.get(code=f"BOX-UAT-{run}")
    po_a = PurchaseOrder.objects.get(code=f"PO-A-{run}")
    po_b = PurchaseOrder.objects.get(code=f"PO-B-{run}")
    pol_a = po_a.lines.get()
    pol_b = po_b.lines.get()
    pa = po_a.supplier_party
    pb = po_b.supplier_party

    # Confirm pending issue of 4
    open_iss = wo.warehouse_issues.filter(status=IssueStatus.OPEN).order_by("-id").first()
    if open_iss:
        confirm_issue(
            open_iss,
            actor=desk,
            lines=[
                {
                    "id": open_iss.lines.get(sku=sku).pk,
                    "issued_qty": str(open_iss.lines.get(sku=sku).requested_qty),
                    "unit_cost": "1",
                }
            ],
        )
        _p("CONFIRMED_OPEN", open_iss.code)
    final = build_material_snapshot(line)
    _p("FINAL_MAT", "issued", final.issued, "uncovered", final.uncovered, "pending", final.pending_issue)

    part = next(q for q in build_supply_dashboard(desk)["queues"] if "Qism" in q["label"])
    desk_ctx = build_procurement_desk_context(po_status="partial", can_edit=True)
    _p("PARTIAL_PARITY", part["count"], desk_ctx["purchase_total"], part["count"] == desk_ctx["purchase_total"])
    html_partial = c.get(reverse("erp:procurement") + "?po_status=partial").content.decode()
    _p("PARTIAL_HAS_POB", po_b.code in html_partial)
    _p("PARTIAL_HAS_RECEIVE_LABEL", "Qəbulu qeyd et" in html_partial or "Qebulu qeyd et" in html_partial)

    # Finish remaining 8 on B
    ProcurementService.receive_po(
        po_b,
        warehouse=wh_new,
        actor=desk,
        line_qtys={pol_b.pk: Decimal("8")},
        receive_mode="partial",
        operation_key=uuid.uuid4().hex,
    )
    pol_a.refresh_from_db()
    pol_b.refresh_from_db()
    _p("RECV_FINAL", "A", pol_a.received_qty, "B", pol_b.received_qty, "TOTAL", pol_a.received_qty + pol_b.received_qty)

    issue5_wo, _ = WorkOrder.objects.get_or_create(
        code=f"WO-UATSD-ISS5-{run}",
        defaults={
            "title": "Issue 5",
            "status": WorkOrderStatus.OPEN,
            "priority": WorkOrderPriority.NORMAL,
        },
    )
    if not WarehouseIssue.objects.filter(work_order=issue5_wo, lines__sku=box).exists():
        iss = request_issue_line(
            work_order=issue5_wo, warehouse=wh_new, sku=box, quantity=Decimal("5"), actor=desk
        )
        issue_doc = iss if isinstance(iss, WarehouseIssue) else WarehouseIssue.objects.filter(work_order=issue5_wo).latest("id")
        confirm_issue(
            issue_doc,
            actor=desk,
            lines=[{"id": issue_doc.lines.get(sku=box).pk, "issued_qty": "5", "unit_cost": "3"}],
        )
        _p("ISSUE5", issue_doc.code)
    box_stock = Stock.objects.get(sku=box, warehouse=wh_new)
    _p(
        "BOX_STOCK_AFTER_ISSUE5",
        box_stock.quantity,
        "PO_RECV_REMAINS",
        pol_a.received_qty + pol_b.received_qty,
    )

    if not SKU.objects.filter(code=f"LIT-UAT-{run}").exists():
        lit = create_sku(
            code=f"LIT-UAT-{run}",
            name=f"Maye UAT {run}",
            unit="litr",
            warehouses=[{"warehouse": wh_new, "reorder_level": "0"}],
            actor=desk,
        )
    else:
        lit = SKU.objects.get(code=f"LIT-UAT-{run}")
    pr_mix = ProcurementService.create_manual_pr(
        actor=desk,
        title=f"UAT mixed {run}-{uuid.uuid4().hex[:4]}",
        lines=[
            {"sku_id": box.pk, "description": box.name, "qty": "2", "unit": "qutu"},
            {"sku_id": lit.pk, "description": lit.name, "qty": "5", "unit": "litr"},
        ],
    )
    _p("MIXED_UNITS", list(pr_mix.lines.values_list("unit", "qty")))

    # Finance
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
            lines=[{"po_line": pol_fin, "qty_invoiced": Decimal("10"), "unit_price": Decimal("9.00")}],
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
            inv_b = SupplierInvoiceService.create_draft(
                supplier_party=pb,
                supplier_invoice_no=f"INV-B-{run}",
                lines=[{"po_line": pol_b, "qty_invoiced": Decimal("20"), "unit_price": Decimal("3.20")}],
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

    # Denials
    c.force_login(ops)
    _p("ops_resident_create_get", c.get(reverse("erp:resident_create")).status_code)
    r_post = c.post(reverse("erp:resident_create"), {"name": "HACK", "slug": f"hack-{run.lower()}"})
    _p("ops_resident_create_post", r_post.status_code)
    from apps.residents.models import ResidentCompany

    _p("hack_created", ResidentCompany.objects.filter(slug=f"hack-{run.lower()}").exists())

    from apps.tickets.models import Ticket
    from apps.maintenance.access import can_view_work_order, can_mutate_work_order

    orphan = WorkOrder.objects.filter(ticket__isnull=True, code__startswith="WO-UATSD-ALT").first()
    if orphan:
        _p(
            "ops_orphan_view",
            can_view_work_order(ops, orphan),
            "ops_orphan_mutate",
            can_mutate_work_order(ops, orphan),
            "head_orphan_view",
            can_view_work_order(desk, orphan),
        )
    sec = Ticket.objects.exclude(department_id=8).first()
    if sec:
        _p("ops_unrelated_ticket_http", sec.code, c.get(reverse("erp:ticket_detail", kwargs={"code": sec.code})).status_code)

    # Self-approve denial for supply head
    from apps.workflows.models import ApprovalRequest, ApprovalStatus
    from apps.workflows.services import ApprovalService

    pending = (
        ApprovalRequest.objects.filter(
            workflow_code="procurement.commitment", status=ApprovalStatus.PENDING
        )
        .order_by("-id")
        .first()
    )
    if pending:
        try:
            ApprovalService.decide(pending, approved=True, decided_by=desk, comment="self")
            _p("HEAD_SELF_APPROVE", "UNEXPECTED", pending.id)
        except Exception as exc:
            pending.refresh_from_db()
            _p("HEAD_SELF_APPROVE_DENIED", type(exc).__name__, str(exc)[:140], pending.status)

    _p("OK_FINISH", run, wo.code, final.issued, box.code, po_a.code, po_b.code)


main()

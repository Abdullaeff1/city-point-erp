"""WO material fulfilment: stock issue + WO-linked PR planning."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from apps.accounts.models import Role
from apps.maintenance.fulfilment import (
    StaleFulfilmentPlan,
    add_material_requirement,
    build_material_snapshot,
    commit_fulfilment_plan,
)
from apps.maintenance.models import WorkOrder, WorkOrderMaterialLine, WorkOrderPriority, WorkOrderStatus
from apps.procurement.models import POLine, POStatus, PRStatus, PurchaseOrder, PurchaseRequest
from apps.procurement.services import ProcurementService
from apps.procurement.tests.support import approve_pr_via_management
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import IssueStatus, SKU, Stock, Warehouse
from apps.warehouse.services import adjust_stock, confirm_issue, create_sku, request_issue_line

User = get_user_model()


class WoMaterialFulfilmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.client = Client()
        self.head = User.objects.create_user(
            username="fulfil-head",
            email="fulfil-head@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.head, "supply.head")
        self.viewer = User.objects.create_user(
            username="fulfil-view",
            email="fulfil-view@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        self.wh_repair = Warehouse.objects.create(code="REP-F", name="Təmir")
        self.wh_other = Warehouse.objects.create(code="CLN-F", name="Təmizlik")
        self.sku = create_sku(
            code="BRUSH-1",
            name="Fırça",
            unit="ədəd",
            warehouses=[
                {"warehouse_id": self.wh_repair.id, "reorder_level": "0"},
                {"warehouse_id": self.wh_other.id, "reorder_level": "0"},
            ],
            actor=self.head,
        )
        adjust_stock(
            sku=self.sku,
            warehouse=self.wh_repair,
            new_quantity="8",
            reason="seed",
            actor=self.head,
        )
        self.other_wo = WorkOrder.objects.create(
            code="WO-OTHER-F",
            title="Digər iş",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        request_issue_line(
            work_order=self.other_wo,
            warehouse=self.wh_repair,
            sku=self.sku,
            quantity=Decimal("2"),
            actor=self.head,
        )
        self.wo = WorkOrder.objects.create(
            code="WO-F1",
            title="Fırça işi",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        self.line = add_material_requirement(
            self.wo, sku=self.sku, required_qty="10", actor=self.head
        )

    def test_plan_issue_6_purchase_4(self):
        snap = build_material_snapshot(self.line, preferred_warehouse_id=self.wh_repair.id)
        self.assertEqual(snap.uncovered, Decimal("10.000"))
        self.assertEqual(snap.proposed_issue_by_wh.get(self.wh_repair.id), Decimal("6.000"))
        self.assertEqual(snap.proposed_purchase, Decimal("4.000"))
        self.assertEqual(snap.action, "split")

    def test_commit_creates_issue_and_pr_without_dropping_physical(self):
        result = commit_fulfilment_plan(
            self.wo,
            actor=self.head,
            line_plans=[{"line_id": self.line.id, "use_default": True, "preferred_warehouse_id": self.wh_repair.id}],
        )
        stock = Stock.objects.get(sku=self.sku, warehouse=self.wh_repair)
        self.assertEqual(stock.quantity, Decimal("8"))
        self.assertEqual(stock.reserved_quantity, Decimal("8"))  # 2 other + 6 this
        self.assertEqual(len(result["issues"]), 1)
        issue = result["issues"][0]
        self.assertEqual(issue.status, IssueStatus.OPEN)
        il = issue.lines.get(sku=self.sku)
        self.assertEqual(il.requested_qty, Decimal("6.000"))
        pr = result["pr"]
        self.assertIsNotNone(pr)
        self.assertEqual(pr.status, PRStatus.SUBMITTED)
        self.assertEqual(pr.lines.get().qty, Decimal("4.000"))
        self.assertEqual(pr.lines.get().fulfilment_material_line_id, self.line.id)

        # Retry default plan: uncovered now 0 → nothing to do / no duplicates
        snap = build_material_snapshot(self.line, preferred_warehouse_id=self.wh_repair.id)
        self.assertEqual(snap.uncovered, Decimal("0.000"))
        self.assertEqual(snap.pending_issue, Decimal("6.000"))
        self.assertEqual(snap.on_order, Decimal("4.000"))
        with self.assertRaises(Exception):
            commit_fulfilment_plan(
                self.wo,
                actor=self.head,
                line_plans=[{"line_id": self.line.id, "use_default": True}],
            )
        self.assertEqual(PurchaseRequest.objects.filter(work_order=self.wo).count(), 1)
        self.assertEqual(
            issue.lines.filter(sku=self.sku).count(),
            1,
        )

    def test_confirm_handover_respects_other_reservation(self):
        result = commit_fulfilment_plan(
            self.wo,
            actor=self.head,
            line_plans=[{"line_id": self.line.id, "use_default": True, "preferred_warehouse_id": self.wh_repair.id}],
        )
        issue = result["issues"][0]
        line = issue.lines.get(sku=self.sku)
        confirm_issue(
            issue,
            actor=self.head,
            lines=[{"id": line.pk, "issued_qty": "6", "unit_cost": "1"}],
        )
        stock = Stock.objects.get(sku=self.sku, warehouse=self.wh_repair)
        self.assertEqual(stock.quantity, Decimal("2"))
        self.assertEqual(stock.reserved_quantity, Decimal("2"))  # other WO only
        snap = build_material_snapshot(self.line)
        self.assertEqual(snap.issued, Decimal("6.000"))
        self.assertEqual(snap.on_order, Decimal("4.000"))
        self.assertEqual(snap.uncovered, Decimal("0.000"))

    def test_partial_receipt_unlocks_next_issue(self):
        result = commit_fulfilment_plan(
            self.wo,
            actor=self.head,
            line_plans=[{"line_id": self.line.id, "use_default": True, "preferred_warehouse_id": self.wh_repair.id}],
        )
        issue = result["issues"][0]
        confirm_issue(
            issue,
            actor=self.head,
            lines=[
                {
                    "id": issue.lines.get(sku=self.sku).pk,
                    "issued_qty": "6",
                    "unit_cost": "1",
                }
            ],
        )
        pr = result["pr"]
        approve_pr_via_management(pr, actor=self.head)
        # Minimal priced PO for receive path
        from apps.parties.models import Party

        supplier = Party.objects.create(legal_name="Fulfil Supplier")
        po = PurchaseOrder.objects.create(
            code="PO-F-1",
            supplier_party=supplier,
            status=POStatus.SENT,
            pr=pr,
        )
        pol = POLine.objects.create(
            po=po,
            description="Fırça",
            sku=self.sku,
            qty=Decimal("4"),
            unit_price=Decimal("2.00"),
            pr_line=pr.lines.get(),
        )
        ProcurementService.receive_po(
            po,
            warehouse=self.wh_repair,
            actor=self.head,
            line_qtys={pol.pk: Decimal("2")},
            receive_mode="partial",
        )
        snap = build_material_snapshot(self.line, preferred_warehouse_id=self.wh_repair.id)
        self.assertEqual(snap.on_order, Decimal("2.000"))
        self.assertEqual(snap.issued, Decimal("6.000"))
        # Received 2 lands as available (physical was 2 reserved for other + 2 receipt = 4, reserved 2 → avail 2)
        self.assertEqual(snap.proposed_issue_by_wh.get(self.wh_repair.id), Decimal("2.000"))
        self.assertEqual(snap.proposed_purchase, Decimal("0.000"))
        self.assertEqual(snap.action, "issue")

        commit_fulfilment_plan(
            self.wo,
            actor=self.head,
            line_plans=[
                {
                    "line_id": self.line.id,
                    "use_default": True,
                    "preferred_warehouse_id": self.wh_repair.id,
                }
            ],
        )
        # Finish remaining receipt + prepare second tranche
        ProcurementService.receive_po(
            po,
            warehouse=self.wh_repair,
            actor=self.head,
            line_qtys={pol.pk: Decimal("2")},
            receive_mode="partial",
        )
        snap2 = build_material_snapshot(self.line, preferred_warehouse_id=self.wh_repair.id)
        self.assertEqual(snap2.on_order, Decimal("0.000"))
        self.assertEqual(snap2.proposed_issue_by_wh.get(self.wh_repair.id), Decimal("2.000"))
        commit_fulfilment_plan(
            self.wo,
            actor=self.head,
            line_plans=[
                {
                    "line_id": self.line.id,
                    "use_default": True,
                    "preferred_warehouse_id": self.wh_repair.id,
                }
            ],
        )
        # One open issue accumulates both received tranches (2+2) on same warehouse doc.
        open_issue = self.wo.warehouse_issues.filter(status=IssueStatus.OPEN).get()
        il = open_issue.lines.get(sku=self.sku)
        self.assertEqual(il.requested_qty, Decimal("4.000"))
        confirm_issue(
            open_issue,
            actor=self.head,
            lines=[{"id": il.pk, "issued_qty": "4", "unit_cost": "1"}],
        )
        final = build_material_snapshot(self.line)
        self.assertEqual(final.issued, Decimal("10.000"))
        self.assertEqual(final.uncovered, Decimal("0.000"))

    def test_alternate_warehouse_two_issues_no_pr(self):
        adjust_stock(
            sku=self.sku,
            warehouse=self.wh_other,
            new_quantity="4",
            reason="seed other",
            actor=self.head,
        )
        result = commit_fulfilment_plan(
            self.wo,
            actor=self.head,
            line_plans=[
                {
                    "line_id": self.line.id,
                    "use_default": False,
                    "allocations": {
                        self.wh_repair.id: "6",
                        self.wh_other.id: "4",
                    },
                    "purchase_qty": "0",
                    "fingerprint": build_material_snapshot(self.line).fingerprint,
                }
            ],
        )
        self.assertIsNone(result["pr"])
        wh_codes = sorted({i.warehouse.code for i in result["issues"]})
        self.assertEqual(wh_codes, ["CLN-F", "REP-F"])

    def test_fully_available_and_zero_stock(self):
        line2_sku = create_sku(
            code="FULL-1",
            name="Tam stok",
            unit="ədəd",
            warehouses=[{"warehouse_id": self.wh_repair.id, "reorder_level": "0"}],
            actor=self.head,
        )
        adjust_stock(
            sku=line2_sku,
            warehouse=self.wh_repair,
            new_quantity="5",
            reason="seed",
            actor=self.head,
        )
        line_full = add_material_requirement(self.wo, sku=line2_sku, required_qty="3")
        snap = build_material_snapshot(line_full, preferred_warehouse_id=self.wh_repair.id)
        self.assertEqual(snap.action, "issue")
        self.assertEqual(snap.proposed_purchase, Decimal("0.000"))

        zero_sku = create_sku(
            code="ZERO-1",
            name="Sıfır",
            unit="ədəd",
            warehouses=[{"warehouse_id": self.wh_repair.id, "reorder_level": "0"}],
            actor=self.head,
        )
        line_zero = add_material_requirement(self.wo, sku=zero_sku, required_qty="2")
        snap_z = build_material_snapshot(line_zero)
        self.assertEqual(snap_z.action, "purchase")
        self.assertEqual(snap_z.proposed_purchase, Decimal("2.000"))

    def test_multiple_shortages_one_pr(self):
        sku_b = create_sku(
            code="BOLT-F",
            name="Bolt",
            unit="ədəd",
            warehouses=[{"warehouse_id": self.wh_repair.id, "reorder_level": "0"}],
            actor=self.head,
        )
        line_b = add_material_requirement(self.wo, sku=sku_b, required_qty="3")
        result = commit_fulfilment_plan(
            self.wo,
            actor=self.head,
            line_plans=[
                {"line_id": self.line.id, "use_default": True, "preferred_warehouse_id": self.wh_repair.id},
                {"line_id": line_b.id, "use_default": True, "preferred_warehouse_id": self.wh_repair.id},
            ],
        )
        self.assertIsNotNone(result["pr"])
        self.assertEqual(result["pr"].lines.count(), 2)

    def test_unauthorized_user_blocked(self):
        from apps.core.services import DomainError

        with self.assertRaises(DomainError):
            commit_fulfilment_plan(
                self.wo,
                actor=self.viewer,
                line_plans=[{"line_id": self.line.id, "use_default": True}],
            )
        self.assertFalse(PurchaseRequest.objects.filter(work_order=self.wo).exists())
        self.client.force_login(self.viewer)
        # Unassigned desk user cannot open facility WO detail (404) / cannot fulfil.
        resp = self.client.get(reverse("erp:work_order_detail", kwargs={"code": self.wo.code}))
        self.assertIn(resp.status_code, (403, 404))

    def test_ui_shows_material_section_and_buttons(self):
        self.client.force_login(self.head)
        resp = self.client.get(reverse("erp:work_order_detail", kwargs={"code": self.wo.code}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Materiallar")
        self.assertContains(resp, "Veriliş və alış hazırla")
        self.assertContains(resp, "Planı təsdiqlə")


class WoMaterialFulfilmentConcurrencyTests(TransactionTestCase):
    def setUp(self):
        seed_rbac_catalog()
        self.head = User.objects.create_user(
            username="fulfil-conc",
            email="fulfil-conc@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.head, "supply.head")
        self.wh = Warehouse.objects.create(code="REP-C", name="Təmir C")
        self.sku = create_sku(
            code="CONC-1",
            name="Konkurrent",
            unit="ədəd",
            warehouses=[{"warehouse_id": self.wh.id, "reorder_level": "0"}],
            actor=self.head,
        )
        adjust_stock(
            sku=self.sku,
            warehouse=self.wh,
            new_quantity="5",
            reason="seed",
            actor=self.head,
        )
        self.wo = WorkOrder.objects.create(
            code="WO-CONC",
            title="Conc",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        self.line = add_material_requirement(self.wo, sku=self.sku, required_qty="5")

    def test_stale_plan_when_stock_taken(self):
        snap = build_material_snapshot(self.line, preferred_warehouse_id=self.wh.id)
        self.assertEqual(snap.proposed_issue_by_wh.get(self.wh.id), Decimal("5.000"))
        other = WorkOrder.objects.create(
            code="WO-STEAL",
            title="Steal",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        request_issue_line(
            work_order=other,
            warehouse=self.wh,
            sku=self.sku,
            quantity=Decimal("3"),
            actor=self.head,
        )
        with self.assertRaises(StaleFulfilmentPlan):
            commit_fulfilment_plan(
                self.wo,
                actor=self.head,
                line_plans=[
                    {
                        "line_id": self.line.id,
                        "use_default": False,
                        "allocations": {self.wh.id: "5"},
                        "purchase_qty": "0",
                        "fingerprint": snap.fingerprint,
                    }
                ],
            )

"""Work Orders Supply Desk — queues, search, material next action, ACL."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.models import Role
from apps.maintenance.fulfilment import (
    add_material_requirement,
    build_material_snapshot,
    commit_fulfilment_plan,
)
from apps.maintenance.models import WorkOrder, WorkOrderPriority, WorkOrderStatus
from apps.procurement.models import (
    POLine,
    POStatus,
    PRLine,
    PRSource,
    PRStatus,
    PurchaseOrder,
    PurchaseRequest,
)
from apps.procurement.services import ProcurementService
from apps.procurement.tests.support import approve_pr_via_management
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import SKU, Warehouse
from apps.warehouse.services import adjust_stock, confirm_issue, create_sku, request_issue_line

User = get_user_model()


class WorkOrderDeskUITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.client = Client()
        self.head = User.objects.create_user(
            username="wo-desk-head",
            email="wo-desk-head@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.head, "supply.head")
        self.desk = User.objects.create_user(
            username="wo-desk-staff",
            email="wo-desk-staff@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.desk, "work_order.view")
        self.mgmt = User.objects.create_user(
            username="wo-desk-mgmt",
            email="wo-desk-mgmt@test.az",
            password="x",
            role=Role.MANAGEMENT,
            is_staff=True,
        )
        grant_user_permission(self.mgmt, "work_order.view")
        self.wh = Warehouse.objects.create(code="REP-WO-D", name="Təmir desk")
        self.sku = create_sku(
            code="BRUSH-WO-D",
            name="Fırça desk",
            unit="ədəd",
            warehouses=[{"warehouse_id": self.wh.id, "reorder_level": "0"}],
            actor=self.head,
        )
        adjust_stock(
            sku=self.sku,
            warehouse=self.wh,
            new_quantity="8",
            reason="seed",
            actor=self.head,
        )

    def test_empty_queue_and_create_cta(self):
        self.client.force_login(self.head)
        resp = self.client.get(reverse("erp:work_orders"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "cp-wo-desk")
        self.assertContains(resp, "Yeni iş sifarişi")
        self.assertContains(resp, "İş sifarişi yoxdur")
        self.assertEqual(resp.context["open_count"], 0)

    def test_search_filters_and_detail_panel(self):
        wo = WorkOrder.objects.create(
            code="WO-DESK-1",
            title="Elektrik panel",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        WorkOrder.objects.create(
            code="WO-DESK-2",
            title="Digər",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        self.client.force_login(self.head)
        resp = self.client.get(reverse("erp:work_orders"), {"q": "Elektrik"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["work_order_total"], 1)
        self.assertContains(resp, "WO-DESK-1")
        self.assertNotContains(resp, "WO-DESK-2")

        resp = self.client.get(
            reverse("erp:work_orders"),
            {"queue": "open", "wo": "WO-DESK-1", "detail": "1"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["detail_open"])
        self.assertEqual(resp.context["selected_work_order"].code, "WO-DESK-1")
        self.assertContains(resp, "Tam kart")
        self.assertContains(resp, "← Siyahıya qayıt")

    def test_legacy_status_wait_query_still_works(self):
        wo = WorkOrder.objects.create(
            code="WO-DESK-MAT",
            title="Materiallı",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        add_material_requirement(wo, sku=self.sku, required_qty="10", actor=self.head)
        WorkOrder.objects.create(
            code="WO-DESK-PLAIN",
            title="Sadə",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        self.client.force_login(self.head)
        resp = self.client.get(
            reverse("erp:work_orders"),
            {"status": "open", "wait": "material"},
        )
        self.assertEqual(resp.status_code, 200)
        codes = {r.code for r in resp.context["work_orders"]}
        self.assertIn("WO-DESK-MAT", codes)
        self.assertNotIn("WO-DESK-PLAIN", codes)

    def test_material_progress_10_brushes_split_and_partial_receipt(self):
        """10 required → 6 issued + 4 on PO; after 2 received → 2 handoverable, 2 still on order."""
        other = WorkOrder.objects.create(
            code="WO-DESK-OTHER",
            title="Digər rezerv",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        request_issue_line(
            work_order=other,
            warehouse=self.wh,
            sku=self.sku,
            quantity=Decimal("2"),
            actor=self.head,
        )
        wo = WorkOrder.objects.create(
            code="WO-DESK-BRUSH",
            title="10 fırça",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        line = add_material_requirement(wo, sku=self.sku, required_qty="10", actor=self.head)
        result = commit_fulfilment_plan(
            wo,
            actor=self.head,
            line_plans=[
                {
                    "line_id": line.id,
                    "use_default": True,
                    "preferred_warehouse_id": self.wh.id,
                }
            ],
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
        from apps.parties.models import Party

        supplier = Party.objects.create(legal_name="WO Desk Supplier")
        po = PurchaseOrder.objects.create(
            code="PO-WO-DESK-1",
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

        self.client.force_login(self.head)
        resp = self.client.get(
            reverse("erp:work_orders"),
            {"queue": "material", "wo": wo.code, "detail": "1"},
        )
        self.assertEqual(resp.status_code, 200)
        selected = resp.context["selected_work_order"]
        self.assertIsNotNone(selected)
        self.assertEqual(len(selected.materials), 1)
        m = selected.materials[0]
        self.assertEqual(m.required, Decimal("10.000"))
        self.assertEqual(m.issued, Decimal("6.000"))
        self.assertEqual(m.on_order, Decimal("4.000"))
        self.assertEqual(m.uncovered, Decimal("0.000"))
        self.assertEqual(m.po_code, "PO-WO-DESK-1")
        self.assertContains(resp, "PO-WO-DESK-1")
        # No fresh PR CTA for already-covered qty
        snap = build_material_snapshot(line, preferred_warehouse_id=self.wh.id)
        self.assertEqual(snap.uncovered, Decimal("0.000"))
        self.assertEqual(snap.action, "covered")

        ProcurementService.receive_po(
            po,
            warehouse=self.wh,
            actor=self.head,
            line_qtys={pol.pk: Decimal("2")},
            receive_mode="partial",
        )
        snap2 = build_material_snapshot(line, preferred_warehouse_id=self.wh.id)
        self.assertEqual(snap2.on_order, Decimal("2.000"))
        self.assertEqual(snap2.issued, Decimal("6.000"))
        self.assertEqual(snap2.proposed_issue_by_wh.get(self.wh.id), Decimal("2.000"))
        self.assertEqual(snap2.proposed_purchase, Decimal("0.000"))
        self.assertEqual(snap2.action, "issue")

        resp2 = self.client.get(
            reverse("erp:work_orders"),
            {"queue": "material", "wo": wo.code, "detail": "1"},
        )
        m2 = resp2.context["selected_work_order"].materials[0]
        self.assertEqual(m2.still_on_order, Decimal("2.000"))
        self.assertEqual(m2.available_for_handover, Decimal("2.000"))

    def test_ordinary_desk_denied_orphan_detail(self):
        wo = WorkOrder.objects.create(
            code="WO-DESK-ORPHAN",
            title="Yetim",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        self.client.force_login(self.desk)
        resp = self.client.get(reverse("erp:work_orders"), {"wo": wo.code, "detail": "1"})
        self.assertEqual(resp.status_code, 200)
        # Not in authorized queryset → not selected
        self.assertIsNone(resp.context["selected_work_order"])
        codes = {r.code for r in resp.context["work_orders"]}
        self.assertNotIn("WO-DESK-ORPHAN", codes)

    def test_management_read_only_no_create(self):
        WorkOrder.objects.create(
            code="WO-DESK-MGMT",
            title="Mgmt görünən",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        self.client.force_login(self.mgmt)
        resp = self.client.get(reverse("erp:work_orders"), {"wo": "WO-DESK-MGMT", "detail": "1"})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["can_create_wo"])
        self.assertNotContains(resp, "Yeni iş sifarişi")
        selected = resp.context["selected_work_order"]
        self.assertIsNotNone(selected)
        self.assertFalse(selected.can_mutate)

    def test_create_shortcut_label_on_supply_dashboard(self):
        self.client.force_login(self.head)
        resp = self.client.get(reverse("erp:supply_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Yeni iş sifarişi")
        self.assertContains(resp, reverse("erp:work_order_create"))
        self.assertNotContains(resp, "Yeni iş tapşırığı")

    def test_material_panel_historical_pr_without_requirements(self):
        wo = WorkOrder.objects.create(
            code="WO-DESK-HIST",
            title="Tarixi material",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        pr = PurchaseRequest.objects.create(
            code="PR-DESK-HIST",
            title="Tarixi PR",
            status=PRStatus.SUBMITTED,
            source=PRSource.WO,
            work_order=wo,
            requested_by=self.head,
        )
        PRLine.objects.create(
            pr=pr,
            sku=self.sku,
            description=self.sku.name,
            qty=Decimal("3"),
            unit="ədəd",
        )
        self.assertFalse(wo.material_requirements.exists())
        self.client.force_login(self.head)
        resp = self.client.get(
            reverse("erp:work_orders"),
            {"queue": "material", "wo": wo.code, "detail": "1"},
        )
        self.assertEqual(resp.status_code, 200)
        selected = resp.context["selected_work_order"]
        self.assertEqual(selected.material_panel_kind, "historical")
        self.assertEqual(selected.material_panel_message, "Material planı qeydə alınmayıb")
        self.assertEqual(selected.material_panel_link_label, "Əlaqəli satınalma tələbinə bax")
        self.assertIn(pr.code, selected.material_panel_link_url)
        self.assertEqual(selected.materials, [])
        self.assertContains(resp, "Material planı qeydə alınmayıb")
        self.assertContains(resp, "Əlaqəli satınalma tələbinə bax")

    def test_material_panel_genuinely_empty(self):
        wo = WorkOrder.objects.create(
            code="WO-DESK-EMPTY",
            title="Materialsiz",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        self.client.force_login(self.head)
        resp = self.client.get(
            reverse("erp:work_orders"),
            {"queue": "open", "wo": wo.code, "detail": "1"},
        )
        self.assertEqual(resp.status_code, 200)
        selected = resp.context["selected_work_order"]
        self.assertEqual(selected.material_panel_kind, "empty")
        self.assertEqual(selected.material_panel_message, "Bu iş üçün material qeydi yoxdur")
        self.assertEqual(selected.material_panel_link_url, "")
        self.assertContains(resp, "Bu iş üçün material qeydi yoxdur")

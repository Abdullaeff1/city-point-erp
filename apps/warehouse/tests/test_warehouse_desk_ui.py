"""Warehouse desk UI — summary cards, SKU–warehouse rows, incoming PO queue."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.models import Role
from apps.parties.models import Party
from apps.procurement.models import POLine, POStatus, PurchaseOrder
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import SKU, SKUWarehouse, Stock, Warehouse
from apps.warehouse.services import adjust_stock, create_sku

User = get_user_model()


class WarehouseDeskUiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.client = Client()
        self.head = User.objects.create_user(
            username="wh-desk-head",
            email="wh-desk-head@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.head, "supply.head")
        self.viewer = User.objects.create_user(
            username="wh-desk-view",
            email="wh-desk-view@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.viewer, "warehouse.view")
        self.wh_clean = Warehouse.objects.create(code="CLN", name="Təmizlik")
        self.wh_repair = Warehouse.objects.create(code="REP", name="Təmir-tikinti")

    def test_empty_catalogue_shows_new_product_for_head(self):
        self.client.force_login(self.head)
        resp = self.client.get(reverse("erp:warehouse"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Yeni məhsul")
        self.assertTrue(resp.context["sku_catalog_empty"])

    def test_readonly_viewer_hides_new_product_cta_in_empty_state(self):
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("erp:warehouse"))
        self.assertEqual(resp.status_code, 200)
        # Header create CTA is edit-gated; empty-state CTA likewise.
        self.assertNotContains(resp, 'href="' + reverse("erp:warehouse_sku_create") + '"')

    def test_one_sku_two_warehouses_selects_own_balance(self):
        sku = create_sku(
            code="MLZ-002",
            name="Qoruyucu əlcək",
            unit="cüt",
            warehouses=[
                {"warehouse_id": self.wh_clean.id, "reorder_level": "10"},
                {"warehouse_id": self.wh_repair.id, "reorder_level": "5"},
            ],
            actor=self.head,
        )
        adjust_stock(
            sku=sku,
            warehouse=self.wh_clean,
            new_quantity="4",
            reason="seed clean",
            actor=self.head,
        )
        adjust_stock(
            sku=sku,
            warehouse=self.wh_repair,
            new_quantity="18",
            reason="seed repair",
            actor=self.head,
        )
        # Reserve 2 in repair via direct stock field (available = 16).
        stock = Stock.objects.get(sku=sku, warehouse=self.wh_repair)
        stock.reserved_quantity = Decimal("2")
        stock.save(update_fields=["reserved_quantity"])

        self.client.force_login(self.head)
        resp = self.client.get(reverse("erp:warehouse"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["product_count"], 2)

        clean = self.client.get(
            reverse("erp:warehouse"),
            {"sel_sku": sku.code, "sel_wh": self.wh_clean.id},
        )
        self.assertEqual(clean.context["selected_row"]["warehouse"].pk, self.wh_clean.pk)
        self.assertEqual(clean.context["selected_row"]["quantity"], Decimal("4"))
        self.assertEqual(clean.context["selected_row"]["available_quantity"], Decimal("4"))
        self.assertContains(clean, "cp-warehouse-desk.js")
        self.assertContains(clean, 'class="cp-wh-pick is-selected"')
        self.assertContains(clean, f"sel_sku={sku.code}&sel_wh={self.wh_clean.id}&detail=1")

        repair = self.client.get(
            reverse("erp:warehouse"),
            {"sel_sku": sku.code, "sel_wh": self.wh_repair.id},
        )
        self.assertEqual(repair.context["selected_row"]["warehouse"].pk, self.wh_repair.pk)
        self.assertEqual(repair.context["selected_row"]["quantity"], Decimal("18"))
        self.assertEqual(repair.context["selected_row"]["reserved_quantity"], Decimal("2"))
        self.assertEqual(repair.context["selected_row"]["available_quantity"], Decimal("16"))

    def test_low_stock_zero_physical_and_disabled_min(self):
        linked = create_sku(
            code="LOW1",
            name="Aşağı stok",
            unit="qutu",
            warehouses=[{"warehouse_id": self.wh_clean.id, "reorder_level": "5"}],
            actor=self.head,
        )
        create_sku(
            code="OFF1",
            name="Min deaktiv",
            unit="qutu",
            warehouses=[{"warehouse_id": self.wh_clean.id, "reorder_level": "0"}],
            actor=self.head,
        )
        # linked has no stock movements → qty 0, min 5 → low
        self.client.force_login(self.head)
        page = self.client.get(reverse("erp:warehouse"), {"view": "low", "warehouse": self.wh_clean.id})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["low_stock_count"], 1)
        codes = {row["sku"].code for row in page.context["rows_page"]}
        self.assertEqual(codes, {"LOW1"})
        self.assertNotIn("OFF1", codes)
        self.assertContains(page, linked.code)

    def test_available_qty_12_minus_4(self):
        sku = create_sku(
            code="BOX12",
            name="Qutu məhsul",
            unit="qutu",
            warehouses=[{"warehouse_id": self.wh_clean.id, "reorder_level": "15"}],
            actor=self.head,
        )
        adjust_stock(
            sku=sku,
            warehouse=self.wh_clean,
            new_quantity="12",
            reason="seed",
            actor=self.head,
        )
        stock = Stock.objects.get(sku=sku, warehouse=self.wh_clean)
        stock.reserved_quantity = Decimal("4")
        stock.save(update_fields=["reserved_quantity"])

        self.client.force_login(self.head)
        resp = self.client.get(
            reverse("erp:warehouse"),
            {"sel_sku": sku.code, "sel_wh": self.wh_clean.id},
        )
        row = resp.context["selected_row"]
        self.assertEqual(row["quantity"], Decimal("12"))
        self.assertEqual(row["reserved_quantity"], Decimal("4"))
        self.assertEqual(row["available_quantity"], Decimal("8"))
        self.assertContains(resp, "8")
        self.assertContains(resp, "qutu")

    def test_incoming_po_outstanding_and_link(self):
        sku = create_sku(
            code="PO-SKU",
            name="Tualet kağızı",
            unit="qutu",
            warehouses=[{"warehouse_id": self.wh_clean.id, "reorder_level": "0"}],
            actor=self.head,
        )
        supplier = Party.objects.create(legal_name="Təchizatçı A")
        po = PurchaseOrder.objects.create(
            code="PO-1042",
            supplier_party=supplier,
            status=POStatus.PARTIAL,
        )
        POLine.objects.create(
            po=po,
            description="Tualet kağızı",
            sku=sku,
            qty=Decimal("20"),
            received_qty=Decimal("12"),
            unit_price=Decimal("1.00"),
        )
        self.client.force_login(self.head)
        resp = self.client.get(reverse("erp:warehouse"), {"view": "incoming"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["incoming_po_count"], 1)
        selected = resp.context["selected_row"]
        self.assertEqual(selected["ordered_qty"], Decimal("20"))
        self.assertEqual(selected["received_qty"], Decimal("12"))
        self.assertEqual(selected["remaining_qty"], Decimal("8"))
        self.assertContains(resp, "Anbar qəbul zamanı seçilir")
        self.assertContains(resp, reverse("erp:procurement_po_detail", kwargs={"code": po.code}))

    def test_search_empty_clears_detail(self):
        create_sku(
            code="ONLY1",
            name="Tək məhsul",
            warehouses=[{"warehouse_id": self.wh_clean.id, "reorder_level": "0"}],
            actor=self.head,
        )
        self.client.force_login(self.head)
        resp = self.client.get(reverse("erp:warehouse"), {"q": "tapilmayan-xyz"})
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.context["selected_row"])
        self.assertContains(resp, "Uyğun qeyd tapılmadı")

    def test_material_issues_shortcut_targets_issue_queue(self):
        """Hero shortcut must open the on-page material issue queue on every view."""
        from apps.maintenance.models import WorkOrder, WorkOrderPriority, WorkOrderStatus
        from apps.warehouse.services import request_issue_line

        sku = create_sku(
            code="ISSUE-1",
            name="Veriliş məhsulu",
            unit="ədəd",
            warehouses=[{"warehouse_id": self.wh_repair.id, "reorder_level": "0"}],
            actor=self.head,
        )
        adjust_stock(
            sku=sku,
            warehouse=self.wh_repair,
            new_quantity="6",
            reason="seed",
            actor=self.head,
        )
        wo = WorkOrder.objects.create(
            code="WO-ISSUE-UI",
            title="Veriliş UI",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        issue = request_issue_line(
            work_order=wo,
            warehouse=self.wh_repair,
            sku=sku,
            quantity=Decimal("6"),
            actor=self.head,
        )

        self.client.force_login(self.head)
        ready_url = reverse("erp:procurement_ready_to_issue")
        for view_name in ("products", "low", "incoming"):
            resp = self.client.get(reverse("erp:warehouse"), {"view": view_name})
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Material verilişləri")
            self.assertContains(resp, 'id="cp-wh-issues"')
            self.assertContains(resp, 'id="cp-wh-issues-shortcut"')
            self.assertContains(resp, f'href="?view={view_name}#cp-wh-issues"')
            self.assertNotContains(resp, ready_url)
            self.assertContains(resp, issue.code)
            self.assertContains(resp, wo.code)
            self.assertContains(resp, "Çıxışı təsdiqlə")

        # Read-only user sees the queue but cannot confirm
        self.client.force_login(self.viewer)
        ro = self.client.get(reverse("erp:warehouse"), {"view": "low"})
        self.assertContains(ro, 'href="?view=low#cp-wh-issues"')
        self.assertContains(ro, issue.code)
        self.assertContains(ro, "Təsdiq anbar üçündür.")
        self.assertNotContains(ro, "Çıxışı təsdiqlə")

        # Empty queue copy when nothing is pending
        self.client.force_login(self.head)
        issue.status = "issued"
        issue.save(update_fields=["status"])
        empty = self.client.get(reverse("erp:warehouse"), {"view": "products"})
        self.assertContains(empty, "Təsdiq gözləyən material verilişi yoxdur.")
        self.assertContains(empty, 'href="?view=products#cp-wh-issues"')

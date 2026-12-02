"""Multi-warehouse SKU catalog: links, low-stock, units, create form."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from apps.accounts.models import Role
from apps.core.services import DomainError
from apps.procurement.models import PurchaseRequest
from apps.procurement.services import ProcurementService
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import SKU, SKUWarehouse, Stock, StockMovement, Warehouse
from apps.warehouse.services import (
    adjust_stock,
    create_sku,
    link_sku_warehouse,
    low_stock_alerts,
    low_stock_count,
    update_sku,
)
from apps.warehouse.units import normalize_sku_unit

User = get_user_model()


class SkuUnitNormalizeTests(TestCase):
    def test_synonyms_and_tuple_aliases(self):
        self.assertEqual(normalize_sku_unit("pcs"), "ədəd")
        self.assertEqual(normalize_sku_unit("kg"), "kiloqram")
        self.assertEqual(normalize_sku_unit("kq"), "kiloqram")
        self.assertEqual(normalize_sku_unit("ml"), "millilitr")
        self.assertEqual(normalize_sku_unit("mm"), "millimetr")
        self.assertEqual(normalize_sku_unit("xüsusi"), "xüsusi")


class SkuMultiWarehouseLogicTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.head = User.objects.create_user(
            username="mw-head",
            email="mw-head@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.head, "supply.head")
        self.viewer = User.objects.create_user(
            username="mw-view",
            email="mw-view@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        self.wh_repair = Warehouse.objects.create(code="WH-REPAIR", name="Təmir anbarı")
        self.wh_clean = Warehouse.objects.create(code="WH-CLEAN", name="Təmizlik anbarı")

    def test_glove_scenario_one_sku_two_balances_one_alert(self):
        sku = create_sku(
            code="GLV-M",
            name="Qoruyucu əlcək, M ölçü",
            unit="cüt",
            warehouses=[
                {"warehouse": self.wh_repair, "reorder_level": "5"},
                {"warehouse": self.wh_clean, "reorder_level": "10"},
            ],
            actor=self.head,
        )
        self.assertEqual(SKU.objects.filter(code="GLV-M").count(), 1)
        self.assertEqual(SKUWarehouse.objects.filter(sku=sku).count(), 2)
        self.assertEqual(StockMovement.objects.filter(sku=sku).count(), 0)
        self.assertEqual(Stock.objects.filter(sku=sku).count(), 0)

        adjust_stock(
            sku=sku,
            warehouse=self.wh_repair,
            new_quantity="18",
            reason="sınaq",
            actor=self.head,
        )
        adjust_stock(
            sku=sku,
            warehouse=self.wh_clean,
            new_quantity="4",
            reason="sınaq",
            actor=self.head,
        )
        alerts = low_stock_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["warehouse"].code, "WH-CLEAN")
        self.assertEqual(alerts[0]["quantity"], Decimal("4"))
        self.assertEqual(low_stock_count(), 1)

    def test_zero_qty_positive_min_alerts_unlinked_or_zero_min_do_not(self):
        sku = create_sku(
            name="Test torba",
            warehouses=[{"warehouse": self.wh_clean, "reorder_level": "10"}],
            actor=self.head,
        )
        self.assertEqual(low_stock_count(), 1)  # linked, qty 0, min 10
        link_sku_warehouse(
            sku=sku, warehouse=self.wh_repair, reorder_level=0, actor=self.head
        )
        # repair min 0 → no alert; clean still alerts
        alerts = low_stock_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["warehouse"].code, "WH-CLEAN")

        orphan = create_sku(name="Kataloqda qalan", actor=self.head)
        self.assertEqual(SKUWarehouse.objects.filter(sku=orphan).count(), 0)
        self.assertEqual(low_stock_count(), 1)

    def test_create_does_not_create_stock_or_movement_and_pr_selectable(self):
        sku = create_sku(
            code="BAG-60",
            name="Zibil torbası, 60 litr",
            unit="ədəd",
            warehouses=[{"warehouse": self.wh_clean, "reorder_level": "5"}],
            actor=self.head,
        )
        self.assertFalse(Stock.objects.filter(sku=sku).exists())
        self.assertFalse(StockMovement.objects.filter(sku=sku).exists())
        self.assertTrue(SKU.objects.filter(code="BAG-60").exists())

    def test_second_warehouse_link_and_duplicate_blocked(self):
        sku = create_sku(
            name="Detergent",
            warehouses=[{"warehouse": self.wh_clean, "reorder_level": "2"}],
            actor=self.head,
        )
        link_sku_warehouse(
            sku=sku, warehouse=self.wh_repair, reorder_level="3", actor=self.head
        )
        self.assertEqual(SKUWarehouse.objects.filter(sku=sku).count(), 2)
        with self.assertRaises(DomainError):
            link_sku_warehouse(
                sku=sku, warehouse=self.wh_repair, reorder_level="1", actor=self.head
            )

    def test_auto_code_and_manual_duplicate(self):
        a = create_sku(name="A", actor=self.head)
        self.assertTrue(a.code.startswith("MLZ-"))
        b = create_sku(name="B", actor=self.head)
        self.assertNotEqual(a.code, b.code)
        with self.assertRaises(DomainError):
            create_sku(code=a.code, name="C", actor=self.head)

    def test_unit_locked_after_movement(self):
        sku = create_sku(
            name="Kabel",
            unit="metr",
            warehouses=[{"warehouse": self.wh_repair, "reorder_level": "1"}],
            actor=self.head,
        )
        adjust_stock(
            sku=sku, warehouse=self.wh_repair, new_quantity="2", reason="qəbul", actor=self.head
        )
        with self.assertRaises(DomainError):
            update_sku(sku, name="Kabel", unit="litr", actor=self.head)

    def test_pr_from_low_stock_shows_warehouse(self):
        sku = create_sku(
            name="Əlcək",
            warehouses=[{"warehouse": self.wh_clean, "reorder_level": "10"}],
            actor=self.head,
        )
        link = SKUWarehouse.objects.get(sku=sku, warehouse=self.wh_clean)
        pr = ProcurementService.create_pr_from_low_stock(
            sku_warehouse=link, requested_by=self.head
        )
        self.assertIn("WH-CLEAN", pr.title)
        self.assertIn("Təmizlik", pr.notes)
        self.assertEqual(pr.lines.get().sku_id, sku.pk)


class SkuMultiWarehouseHttpTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.client = Client()
        self.head = User.objects.create_user(
            username="mw-http-head",
            email="mw-http-head@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.head, "supply.head")
        self.viewer = User.objects.create_user(
            username="mw-http-view",
            email="mw-http-view@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        self.wh = Warehouse.objects.create(code="WH-HTTP", name="HTTP anbar")

    def test_create_form_and_card_and_similar(self):
        create_sku(code="TORBA-60", name="Zibil torbası, 60 litr", actor=self.head)
        self.client.force_login(self.head)
        form = self.client.get(reverse("erp:warehouse_sku_create"))
        self.assertEqual(form.status_code, 200)
        self.assertContains(form, "Yeni məhsul")
        self.assertContains(form, "Məhsulun adı")
        self.assertContains(form, "Saxlanıldığı anbarlar")
        token = form.context["submit_token"]
        post = self.client.post(
            reverse("erp:warehouse_sku_create"),
            {
                "name": "Zibil torbası, 120 litr",
                "code": "TORBA-120",
                "unit": "pcs",
                "warehouse_ids": [str(self.wh.pk)],
                f"reorder_{self.wh.pk}": "8",
                "submit_token": token,
            },
        )
        self.assertEqual(post.status_code, 302)
        sku = SKU.objects.get(code="TORBA-120")
        self.assertEqual(sku.unit, "ədəd")
        self.assertEqual(StockMovement.objects.filter(sku=sku).count(), 0)
        link = SKUWarehouse.objects.get(sku=sku, warehouse=self.wh)
        self.assertEqual(link.reorder_level, Decimal("8"))
        detail = self.client.get(reverse("erp:warehouse_sku_detail", kwargs={"code": sku.code}))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "HTTP anbar")
        self.assertContains(detail, "0")  # zero on-hand before receipt

        similar = self.client.get(
            reverse("erp:warehouse_sku_similar"), {"q": "Zibil torbası"}
        )
        self.assertEqual(similar.status_code, 200)
        codes = [r["code"] for r in similar.json()["results"]]
        self.assertIn("TORBA-60", codes)

    def test_viewer_cannot_post_create_or_link(self):
        sku = create_sku(name="Viewer block", actor=self.head)
        self.client.force_login(self.viewer)
        denied = self.client.post(
            reverse("erp:warehouse_sku_create"),
            {"name": "Hack", "code": "HACK-1", "unit": "ədəd", "submit_token": "x"},
        )
        self.assertIn(denied.status_code, (302, 403))
        self.assertFalse(SKU.objects.filter(code="HACK-1").exists())
        wh = Warehouse.objects.create(code="WH-V", name="V")
        denied2 = self.client.post(
            reverse("erp:warehouse_sku_detail", kwargs={"code": sku.code}),
            {
                "action": "link_warehouse",
                "warehouse_id": wh.pk,
                "reorder_level": "9",
                "submit_token": "y",
            },
        )
        self.assertIn(denied2.status_code, (302, 403))
        self.assertFalse(SKUWarehouse.objects.filter(sku=sku, warehouse=wh).exists())


class SkuCodeConcurrencyTests(TransactionTestCase):
    def setUp(self):
        seed_rbac_catalog()
        self.head = User.objects.create_user(
            username="mw-conc",
            email="mw-conc@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.head, "supply.head")

    def test_parallel_auto_codes_unique(self):
        from concurrent.futures import ThreadPoolExecutor, as_completed

        def make(i):
            return create_sku(name=f"Conc {i}", actor=self.head).code

        codes = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(make, i) for i in range(6)]
            for fut in as_completed(futs):
                codes.append(fut.result())
        self.assertEqual(len(codes), len(set(codes)))


class SkuCardUpdateTransactionTests(TransactionTestCase):
    """Real PostgreSQL HTTP POST — TestCase outer txn would hide TransactionManagementError."""

    def setUp(self):
        seed_rbac_catalog()
        self.client = Client()
        self.head = User.objects.create_user(
            username="mw-txn-head",
            email="mw-txn-head@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.head, "supply.head")
        self.wh_a = Warehouse.objects.create(code="TXN-A", name="Txn A")
        self.wh_b = Warehouse.objects.create(code="TXN-B", name="Txn B")
        self.sku = create_sku(
            code="TXN-SKU-1",
            name="Köhnə ad",
            unit="ədəd",
            warehouses=[
                {"warehouse": self.wh_a, "reorder_level": "5"},
                {"warehouse": self.wh_b, "reorder_level": "8"},
            ],
            actor=self.head,
        )
        self.link_a = SKUWarehouse.objects.get(sku=self.sku, warehouse=self.wh_a)
        self.link_b = SKUWarehouse.objects.get(sku=self.sku, warehouse=self.wh_b)
        self.client.force_login(self.head)

    def test_http_update_name_and_two_mins_commits(self):
        from apps.audit.models import AuditLog

        url = reverse("erp:warehouse_sku_detail", kwargs={"code": self.sku.code})
        resp = self.client.post(
            url,
            {
                "action": "update_sku",
                "name": "Yeni ad",
                "unit": "ədəd",
                f"reorder_{self.wh_a.pk}": "11",
                f"reorder_{self.wh_b.pk}": "22",
                "submit_token": "txn-ok-1",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, url)
        self.sku.refresh_from_db()
        self.link_a.refresh_from_db()
        self.link_b.refresh_from_db()
        self.assertEqual(self.sku.name, "Yeni ad")
        self.assertEqual(self.link_a.reorder_level, Decimal("11"))
        self.assertEqual(self.link_b.reorder_level, Decimal("22"))
        self.assertTrue(
            AuditLog.objects.filter(
                action="warehouse.sku.update", entity_id=self.sku.pk
            ).exists()
        )
        self.assertEqual(
            AuditLog.objects.filter(
                action="warehouse.sku.reorder_update", entity_id=self.sku.pk
            ).count(),
            2,
        )

    def test_http_update_rolls_back_when_second_min_negative(self):
        from apps.audit.models import AuditLog

        before_update = AuditLog.objects.filter(
            action="warehouse.sku.update", entity_id=self.sku.pk
        ).count()
        before_reorder = AuditLog.objects.filter(
            action="warehouse.sku.reorder_update", entity_id=self.sku.pk
        ).count()
        url = reverse("erp:warehouse_sku_detail", kwargs={"code": self.sku.code})
        resp = self.client.post(
            url,
            {
                "action": "update_sku",
                "name": "Uğursuz ad",
                "unit": "ədəd",
                f"reorder_{self.wh_a.pk}": "15",
                f"reorder_{self.wh_b.pk}": "-3",
                "submit_token": "txn-fail-1",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, url)
        # Error message prepared after atomic exit
        follow = self.client.get(url)
        self.assertContains(follow, "mənfi")
        self.sku.refresh_from_db()
        self.link_a.refresh_from_db()
        self.link_b.refresh_from_db()
        self.assertEqual(self.sku.name, "Köhnə ad")
        self.assertEqual(self.link_a.reorder_level, Decimal("5"))
        self.assertEqual(self.link_b.reorder_level, Decimal("8"))
        self.assertEqual(
            AuditLog.objects.filter(
                action="warehouse.sku.update", entity_id=self.sku.pk
            ).count(),
            before_update,
        )
        self.assertEqual(
            AuditLog.objects.filter(
                action="warehouse.sku.reorder_update", entity_id=self.sku.pk
            ).count(),
            before_reorder,
        )

"""Regression: warehouse issue confirm notification opens WO detail."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Role
from apps.comms.links import notification_target_url
from apps.comms.models import Notification
from apps.maintenance.models import WorkOrder, WorkOrderPriority, WorkOrderStatus
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import SKU, Warehouse
from apps.warehouse.services import adjust_stock, confirm_issue, request_issue_line

User = get_user_model()


class WarehouseIssueNotifyLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.fm = User.objects.create_user(
            username="wh-notify-fm",
            email="wh-notify-fm@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.fm, "supply.head")
        grant_user_permission(self.fm, "work_order.view")
        grant_user_permission(self.fm, "warehouse.edit")
        self.wh = Warehouse.objects.create(code="WH-N", name="Notify WH")
        self.sku = SKU.objects.create(code="SKU-N", name="Notify SKU", unit="eded")
        adjust_stock(
            sku=self.sku, warehouse=self.wh, new_quantity="5", reason="seed", actor=self.fm
        )
        self.wo = WorkOrder.objects.create(
            code="WO-NOTIFY-1",
            title="Notify WO",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
            assigned_to=self.fm,
        )

    def test_confirm_issue_notification_opens_wo_detail(self):
        issue = request_issue_line(
            work_order=self.wo,
            warehouse=self.wh,
            sku=self.sku,
            quantity=Decimal("1"),
            actor=self.fm,
        )
        confirm_issue(
            issue,
            actor=self.fm,
            lines=[{"id": issue.lines.get().pk, "issued_qty": "1", "unit_cost": "2"}],
        )
        note = Notification.objects.get(
            user=self.fm, event_key=f"warehouse.issue.confirm.{issue.pk}"
        )
        url = notification_target_url(note, None, self.fm, "erp")
        self.assertEqual(url, reverse("erp:work_order_detail", kwargs={"code": self.wo.code}))

    def test_denied_viewer_falls_back_to_work_orders_list(self):
        outsider = User.objects.create_user(
            username="wh-notify-out",
            email="wh-notify-out@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(outsider, "work_order.view")
        note = Notification(
            user=outsider,
            message="Material WO-ya verildi: WX-X",
            event_key="warehouse.issue.confirm.999999",
        )
        url = notification_target_url(note, None, outsider, "erp")
        self.assertEqual(url, reverse("erp:work_orders"))

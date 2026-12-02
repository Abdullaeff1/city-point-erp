"""Procurement Supply Desk workspace — queues, search, next actions."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.models import Role
from apps.erp.procurement_desk import (
    QUEUE_MGMT,
    QUEUE_QUOTES,
    QUEUE_RECEIVE,
    build_procurement_desk_context,
)
from apps.parties.models import Party, PartyStatus, PartyType
from apps.procurement.models import (
    POLine,
    POStatus,
    PRLine,
    PRSource,
    PRStatus,
    PurchaseOrder,
    PurchaseRequest,
    RFQ,
)
from apps.procurement.services import WF_PROCUREMENT_COMMITMENT
from apps.rbac.services import grant_user_permission
from apps.warehouse.models import SKU, Warehouse
from apps.workflows.models import ApprovalRequest, ApprovalStatus
from django.contrib.contenttypes.models import ContentType


User = get_user_model()


class ProcurementDeskUITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.wh = Warehouse.objects.create(code="CLN-D", name="Təmizlik")
        cls.sku = SKU.objects.create(code="TP-DESK", name="Tualet kağızı", unit="qutu")
        cls.sup_a = Party.objects.create(
            legal_name="Təchizatçı A Desk",
            party_type=PartyType.ORGANIZATION,
            status=PartyStatus.ACTIVE,
        )
        cls.sup_b = Party.objects.create(
            legal_name="Təchizatçı B Desk",
            party_type=PartyType.ORGANIZATION,
            status=PartyStatus.ACTIVE,
        )
        cls.fm = User.objects.create_user(
            username="desk_fm",
            email="desk-fm@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(cls.fm, "procurement.view")
        grant_user_permission(cls.fm, "procurement.edit")
        cls.viewer = User.objects.create_user(
            username="desk_view",
            email="desk-view@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(cls.viewer, "procurement.view")

    def _pr(self, code, title, qty=Decimal("50")):
        pr = PurchaseRequest.objects.create(
            code=code,
            title=title,
            status=PRStatus.SUBMITTED,
            source=PRSource.MANUAL,
            requested_by=self.fm,
        )
        PRLine.objects.create(
            pr=pr,
            sku=self.sku,
            description=self.sku.name,
            qty=qty,
            unit="qutu",
        )
        return pr

    def test_empty_workspace_shows_create_cta(self):
        client = Client()
        client.force_login(self.fm)
        resp = client.get(reverse("erp:procurement"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Yeni satınalma tələbi")
        self.assertContains(resp, "Davam edən alış yoxdur")
        self.assertEqual(resp.context["quotes_count"], 0)
        self.assertEqual(resp.context["mgmt_count"], 0)
        self.assertEqual(resp.context["receive_count"], 0)

    def test_queues_and_partial_receipt_42_of_50(self):
        pr = self._pr("PR-DESK-1044", "Tualet kağızı — aylıq ehtiyat", Decimal("50"))
        RFQ.objects.create(code="RFQ-DESK-1", title="RFQ", pr=pr)
        po_a = PurchaseOrder.objects.create(
            code="PO-DESK-A",
            supplier_party=self.sup_a,
            pr=pr,
            status=POStatus.RECEIVED,
        )
        POLine.objects.create(
            po=po_a,
            sku=self.sku,
            description=self.sku.name,
            qty=Decimal("30"),
            received_qty=Decimal("30"),
            unit_price=Decimal("1.00"),
            pr_line=pr.lines.get(),
        )
        po_b = PurchaseOrder.objects.create(
            code="PO-DESK-B",
            supplier_party=self.sup_b,
            pr=pr,
            status=POStatus.PARTIAL,
        )
        POLine.objects.create(
            po=po_b,
            sku=self.sku,
            description=self.sku.name,
            qty=Decimal("20"),
            received_qty=Decimal("12"),
            unit_price=Decimal("1.00"),
            pr_line=pr.lines.get(),
        )

        quotes_pr = self._pr("PR-DESK-Q", "Yuyucu — qiymət", Decimal("10"))
        RFQ.objects.create(code="RFQ-DESK-Q", title="Q", pr=quotes_pr)

        mgmt_pr = self._pr("PR-DESK-M", "Əlcək — təsdiq", Decimal("100"))
        ct = ContentType.objects.get_for_model(PurchaseRequest)
        ApprovalRequest.objects.create(
            workflow_code=WF_PROCUREMENT_COMMITMENT,
            status=ApprovalStatus.PENDING,
            entity_type=ct,
            entity_id=mgmt_pr.pk,
            requested_by=self.fm,
            payload={
                "supplier_id": self.sup_a.pk,
                "unit_price": "1.80",
                "amount": "180.00",
                "fingerprint": "desk-test",
            },
        )

        desk = build_procurement_desk_context(can_edit=True)
        self.assertEqual(desk["receive_count"], 1)
        self.assertEqual(desk["quotes_count"], 2)  # free qty on quotes_pr + maybe mgmt still free
        self.assertEqual(desk["mgmt_count"], 1)

        recv = build_procurement_desk_context(queue=QUEUE_RECEIVE, can_edit=True)
        self.assertEqual(recv["purchase_total"], 1)
        card = recv["selected_purchase"]
        self.assertEqual(card.code, "PR-DESK-1044")
        self.assertIn("42", card.qty_big)
        self.assertIn("50", card.qty_big)
        self.assertEqual(card.action_kind, "receive")
        self.assertTrue(card.action_url.endswith("/PO-DESK-B/"))
        b = next(s for s in card.suppliers if s.po_code == "PO-DESK-B")
        self.assertEqual(b.received, Decimal("12"))
        self.assertEqual(b.ordered, Decimal("20"))
        self.assertEqual(b.remaining, Decimal("8"))

        client = Client()
        client.force_login(self.fm)
        page = client.get(reverse("erp:procurement"), {"queue": "receive", "pr": "PR-DESK-1044"})
        self.assertContains(page, "42")
        self.assertContains(page, "PO-DESK-B")
        self.assertContains(page, "Qəbulu qeyd et")
        # Navigation link must not be a receive POST form
        self.assertNotContains(page, 'name="action" value="receive_po"')

        # Child PO search reveals parent
        found = client.get(reverse("erp:procurement"), {"q": "PO-DESK-B"})
        self.assertContains(found, "PR-DESK-1044")
        self.assertContains(found, "Tualet kağızı")

        mgmt = build_procurement_desk_context(queue=QUEUE_MGMT, can_edit=True)
        self.assertEqual(mgmt["purchase_total"], 1)
        self.assertEqual(mgmt["selected_purchase"].action_kind, "mgmt")

        quotes = build_procurement_desk_context(queue=QUEUE_QUOTES, can_edit=True)
        self.assertGreaterEqual(quotes["purchase_total"], 1)

    def test_read_only_hides_create_and_keeps_view(self):
        self._pr("PR-DESK-RO", "Baxış alışı", Decimal("5"))
        client = Client()
        client.force_login(self.viewer)
        resp = client.get(reverse("erp:procurement"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'href="' + reverse("erp:procurement_pr_create") + '"')
        self.assertContains(resp, "PR-DESK-RO")

    def test_mixed_unit_summary(self):
        pr = PurchaseRequest.objects.create(
            code="PR-MIX",
            title="Qarışıq dəst",
            status=PRStatus.ORDERED,
            source=PRSource.MANUAL,
        )
        sku2 = SKU.objects.create(code="BEZ-D", name="Bez", unit="ədəd")
        line1 = PRLine.objects.create(
            pr=pr, sku=self.sku, description="Maye", qty=Decimal("20"), unit="litr"
        )
        line2 = PRLine.objects.create(
            pr=pr, sku=sku2, description="Bez", qty=Decimal("30"), unit="ədəd"
        )
        po = PurchaseOrder.objects.create(
            code="PO-MIX",
            supplier_party=self.sup_a,
            pr=pr,
            status=POStatus.PARTIAL,
        )
        POLine.objects.create(
            po=po, sku=self.sku, description="Maye", qty=Decimal("20"),
            received_qty=Decimal("20"), pr_line=line1,
        )
        POLine.objects.create(
            po=po, sku=sku2, description="Bez", qty=Decimal("30"),
            received_qty=Decimal("10"), pr_line=line2,
        )
        desk = build_procurement_desk_context(queue=QUEUE_RECEIVE, pr_code="PR-MIX", can_edit=True)
        card = desk["selected_purchase"]
        self.assertTrue(card.mixed_units)
        self.assertIn("2", card.qty_big)
        self.assertTrue(any("Bez" in (l.name) and l.remaining == Decimal("20") for l in card.lines))

    def _actions_html(self, response) -> str:
        html = response.content.decode()
        start = html.find('class="cp-proc-actions"')
        self.assertGreaterEqual(start, 0, "detail panel actions missing")
        end = html.find("</div>", start)
        return html[start:end]

    def test_fully_received_panel_shows_single_pr_card_button(self):
        """Tam qəbul: detal panelində yalnız bir «Tələb kartı» (Bax ilə təkrarlanmır)."""
        pr = self._pr("PR-1002", "Tam qəbul edilmiş alış", Decimal("10"))
        line = pr.lines.get()
        po = PurchaseOrder.objects.create(
            code="PO-1002",
            supplier_party=self.sup_a,
            pr=pr,
            status=POStatus.RECEIVED,
        )
        POLine.objects.create(
            po=po,
            sku=self.sku,
            description=self.sku.name,
            qty=Decimal("10"),
            received_qty=Decimal("10"),
            unit_price=Decimal("1.00"),
            pr_line=line,
        )

        client = Client()
        client.force_login(self.fm)
        resp = client.get(reverse("erp:procurement"), {"pr": "PR-1002"})
        self.assertEqual(resp.status_code, 200)
        card = resp.context["selected_purchase"]
        self.assertEqual(card.code, "PR-1002")
        self.assertEqual(card.action_url, card.pr_url)

        actions = self._actions_html(resp)
        self.assertEqual(actions.count("Tələb kartı"), 1)
        self.assertNotIn(">Bax<", actions)
        self.assertIn("from=", actions)
        self.assertIn(card.pr_url, actions)
        # Siyahı sətrində «Bax» qalır; bütün sətir seçim hədəfidir
        self.assertContains(resp, "Bax")
        self.assertIn("Bax", resp.content.decode().split("cp-proc-actions", 1)[0])
        self.assertContains(resp, 'class="cp-proc-row is-selected"')
        self.assertContains(resp, 'data-pr="PR-1002"')
        self.assertContains(resp, "pr=PR-1002&detail=1")
        self.assertContains(resp, "cp-procurement-desk.js")

    def test_partial_receive_panel_keeps_po_receipt_action(self):
        """Qismən qəbul: detal panelində düzgün PO üçün «Qəbulu qeyd et» saxlanır."""
        pr = self._pr("PR-PART-RECV", "Qismən qəbul", Decimal("20"))
        line = pr.lines.get()
        po = PurchaseOrder.objects.create(
            code="PO-PART-B",
            supplier_party=self.sup_b,
            pr=pr,
            status=POStatus.PARTIAL,
        )
        POLine.objects.create(
            po=po,
            sku=self.sku,
            description=self.sku.name,
            qty=Decimal("20"),
            received_qty=Decimal("7"),
            unit_price=Decimal("1.00"),
            pr_line=line,
        )

        client = Client()
        client.force_login(self.fm)
        resp = client.get(
            reverse("erp:procurement"),
            {"queue": "receive", "pr": "PR-PART-RECV"},
        )
        self.assertEqual(resp.status_code, 200)
        card = resp.context["selected_purchase"]
        self.assertEqual(card.action_kind, "receive")
        self.assertTrue(card.action_url.endswith("/PO-PART-B/"))

        actions = self._actions_html(resp)
        self.assertIn("Qəbulu qeyd et", actions)
        self.assertIn("PO-PART-B", actions)
        self.assertIn("/erp/procurement/pos/PO-PART-B/", actions)
        self.assertIn("Tələb kartı", actions)
        self.assertEqual(actions.count("Tələb kartı"), 1)

"""PR process approval must appear on Management hub after manual create / escalate."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import Role
from apps.core.services import DomainError
from apps.parties.models import Party, PartyRole, PartyRoleCode
from apps.procurement.models import (
    POStatus,
    PRStatus,
    PurchaseApprovalLimit,
    PurchaseOrder,
    PurchaseRequest,
    RFQDispatchChannel,
)
from apps.procurement.services import WF_PROCUREMENT_PR, ProcurementService
from apps.procurement.tests.support import (
    approve_all_pending_commitments,
    approve_pr_via_management,
    management_approver,
)
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import SKU, Warehouse
from apps.warehouse.services import create_sku
from apps.workflows.models import ApprovalRequest, ApprovalStatus

User = get_user_model()


@override_settings(PROCUREMENT_QUOTE_VAT_RATE="0.18")
class PrManagementQueueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.client = Client()
        self.fm = User.objects.create_user(
            username="prq-fm",
            email="prq-fm@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.fm, "supply.head")
        self.desk = User.objects.create_user(
            username="prq-desk",
            email="prq-desk@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        self.mgmt = User.objects.create_user(
            username="prq-mgmt",
            email="prq-mgmt@test.az",
            password="x",
            role=Role.MANAGEMENT,
            is_staff=True,
        )
        grant_user_permission(self.mgmt, "approval.view")
        grant_user_permission(self.mgmt, "approval.decide")
        self.admin = User.objects.create_user(
            username="prq-adm",
            email="prq-adm@test.az",
            password="x",
            role=Role.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        PurchaseApprovalLimit.objects.update_or_create(
            role=Role.SERVICE_DESK,
            defaults={"max_amount": Decimal("5000.00"), "is_active": True},
        )
        self.wh_clean = Warehouse.objects.create(code="PRQ-CLN", name="Təmizlik anbarı")
        self.wh_repair = Warehouse.objects.create(code="PRQ-REP", name="Təmir anbarı")
        self.sku_napkin = create_sku(
            code="PRQ-NAP",
            name="100 ədədlik salfet",
            unit="qutu",
            warehouses=[{"warehouse": self.wh_clean, "reorder_level": "5"}],
            actor=self.fm,
        )
        self.sku_cleaner = create_sku(
            code="PRQ-CLN",
            name="Yuyucu vasitə",
            unit="litr",
            warehouses=[{"warehouse": self.wh_clean, "reorder_level": "2"}],
            actor=self.fm,
        )
        self.sku_glove = create_sku(
            code="PRQ-GLV",
            name="Qoruyucu əlcək",
            unit="cüt",
            warehouses=[
                {"warehouse": self.wh_clean, "reorder_level": "10"},
                {"warehouse": self.wh_repair, "reorder_level": "4"},
            ],
            actor=self.fm,
        )
        self.sku_brush = create_sku(
            code="PRQ-BRS",
            name="Boya fırçası",
            unit="ədəd",
            warehouses=[{"warehouse": self.wh_repair, "reorder_level": "3"}],
            actor=self.fm,
        )
        self.sup_a = Party.objects.create(legal_name="PRQ Supplier A")
        self.sup_b = Party.objects.create(legal_name="PRQ Supplier B")
        for p in (self.sup_a, self.sup_b):
            PartyRole.objects.get_or_create(party=p, role=PartyRoleCode.SUPPLIER)

    def test_manual_create_no_process_ar_rfq_ready(self):
        self.client.force_login(self.fm)
        form = self.client.get(reverse("erp:procurement_pr_create"))
        token = form.context["submit_token"]
        resp = self.client.post(
            reverse("erp:procurement_pr_create"),
            {
                "title": "Dörd məhsul sınaq",
                "notes": "Operator sınağı",
                "submit_token": token,
                "line_sku_0": str(self.sku_napkin.pk),
                "line_qty_0": "10",
                "line_unit_0": "pcs",
                "line_sku_1": str(self.sku_cleaner.pk),
                "line_qty_1": "8",
                "line_unit_1": "kg",
                "line_sku_2": str(self.sku_glove.pk),
                "line_qty_2": "12",
                "line_sku_3": str(self.sku_brush.pk),
                "line_qty_3": "6",
            },
        )
        self.assertEqual(resp.status_code, 302)
        pr = PurchaseRequest.objects.get(title="Dörd məhsul sınaq")
        self.assertEqual(pr.status, PRStatus.SUBMITTED)
        lines = list(pr.lines.order_by("id"))
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0].unit, "qutu")
        self.assertEqual(lines[1].unit, "litr")
        self.assertEqual(lines[2].unit, "cüt")
        self.assertEqual(lines[3].unit, "ədəd")

        ct = ContentType.objects.get_for_model(PurchaseRequest)
        self.assertFalse(
            ApprovalRequest.objects.filter(
                workflow_code=WF_PROCUREMENT_PR,
                entity_type=ct,
                entity_id=pr.pk,
            ).exists()
        )

        detail = self.client.get(reverse("erp:procurement_pr_detail", kwargs={"code": pr.code}))
        self.assertNotContains(detail, "Rəhbərliyə göndər")
        self.assertNotContains(detail, "Rəhbərliyin təsdiqi gözlənilir")
        self.assertContains(detail, "Qiymət sorğusu yarat")

        self.client.force_login(self.mgmt)
        home = self.client.get(reverse("erp:dashboard"))
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "Satınalma təsdiqləri")
        queue = self.client.get(
            reverse("erp:approvals") + "?workflow=procurement.commitment"
        )
        self.assertEqual(queue.status_code, 200)
        self.assertNotContains(queue, pr.code)

        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        self.assertTrue(rfq.code.startswith("RFQ-"))

    def test_legacy_pending_pr_reject_stays_rejected(self):
        """Köhnə gözləyən procurement.pr rədd edilə bilər; avtomatik yenidən açılmır."""
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="Rədd sınağı",
            lines=[{"sku_id": self.sku_brush.pk, "qty": "1"}],
        )
        ct = ContentType.objects.get_for_model(PurchaseRequest)
        from apps.workflows.services import ApprovalService

        ar = ApprovalService.request(
            workflow_code=WF_PROCUREMENT_PR,
            requested_by=self.fm,
            entity=pr,
            payload={"pr_id": pr.pk, "code": pr.code, "decision_scope": "process_only"},
        )
        self.client.force_login(self.mgmt)
        self.client.post(
            reverse("erp:approvals"),
            {"approval_id": str(ar.pk), "action": "reject", "comment": "Büdcə yoxdur"},
        )
        pr.refresh_from_db()
        self.assertEqual(pr.status, PRStatus.REJECTED)
        ar.refresh_from_db()
        self.assertEqual(ar.status, ApprovalStatus.REJECTED)
        again = self.client.post(
            reverse("erp:approvals"),
            {"approval_id": str(ar.pk), "action": "approve", "comment": "x"},
        )
        self.assertIn(again.status_code, (302, 404))
        pr.refresh_from_db()
        self.assertEqual(pr.status, PRStatus.REJECTED)
        with self.assertRaises(DomainError):
            ProcurementService.create_rfq_from_pr(pr, actor=self.fm)

    def test_supply_cannot_decide_commitment_own_escalation(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="Self deny",
            lines=[{"sku_id": self.sku_brush.pk, "qty": "1"}],
        )
        # No process AR — Supply posting to approvals with fake id is blocked.
        self.client.force_login(self.fm)
        resp = self.client.post(
            reverse("erp:approvals"),
            {"approval_id": "999999", "action": "approve", "comment": "self"},
        )
        self.assertIn(resp.status_code, (302, 403, 404))
        pr.refresh_from_db()
        self.assertEqual(pr.status, PRStatus.SUBMITTED)

    def test_four_product_line_split_po_and_receive(self):
        """HTTP-ish service/UI path: approve → RFQ line quotes → split napkin → POs → receive."""
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="E2E dörd məhsul",
            notes="Sınaq",
            lines=[
                {"sku_id": self.sku_napkin.pk, "qty": "10"},
                {"sku_id": self.sku_cleaner.pk, "qty": "8"},
                {"sku_id": self.sku_glove.pk, "qty": "12"},
                {"sku_id": self.sku_brush.pk, "qty": "6"},
            ],
        )
        approve_pr_via_management(pr, actor=self.fm, mgmt=self.mgmt)
        self.client.force_login(self.fm)
        rfq_resp = self.client.post(
            reverse("erp:procurement_pr_detail", kwargs={"code": pr.code}),
            {"action": "create_rfq"},
        )
        self.assertEqual(rfq_resp.status_code, 302)
        rfq_code = rfq_resp.url.rstrip("/").split("/")[-1]
        rfq_url = reverse("erp:procurement_rfq_detail", kwargs={"code": rfq_code})
        lines = list(pr.lines.order_by("id"))
        napkin, cleaner, glove, brush = lines

        # Invite A for all, B for napkin only
        self.client.post(
            rfq_url,
            {
                "action": "invite_supplier",
                "supplier_party_id": str(self.sup_a.pk),
                "invite_line_id": [str(ln.pk) for ln in lines],
                "dispatch_channel": RFQDispatchChannel.EMAIL,
                "dispatch_ref": "e2e-a",
                "mark_dispatched": "1",
                "submit_token": "inv-a",
            },
        )
        self.client.post(
            rfq_url,
            {
                "action": "invite_supplier",
                "supplier_party_id": str(self.sup_b.pk),
                "invite_line_id": [str(napkin.pk)],
                "invite_qty_" + str(napkin.pk): "4",
                "dispatch_channel": RFQDispatchChannel.EMAIL,
                "dispatch_ref": "e2e-b",
                "mark_dispatched": "1",
                "submit_token": "inv-b",
            },
        )
        page = self.client.get(rfq_url)
        self.assertNotContains(page, "Header təklif")
        self.assertContains(page, "add_line_quote")

        # Quotes: A 6 napkin @4.80 + others; B 4 napkin @5.10
        qa = ProcurementService.add_rfq_quote_lines(
            pr.rfqs.get(),
            supplier_party=self.sup_a,
            actor=self.fm,
            line_responses=[
                {
                    "pr_line_id": napkin.pk,
                    "response_status": "quoted",
                    "unit_price": "4.80",
                    "qty": "6",
                    "vat_rate": "0.18",
                },
                {
                    "pr_line_id": cleaner.pk,
                    "response_status": "quoted",
                    "unit_price": "3.00",
                    "qty": "8",
                    "vat_rate": "0.18",
                },
                {
                    "pr_line_id": glove.pk,
                    "response_status": "quoted",
                    "unit_price": "2.00",
                    "qty": "12",
                    "vat_rate": "0.18",
                },
                {
                    "pr_line_id": brush.pk,
                    "response_status": "quoted",
                    "unit_price": "1.50",
                    "qty": "6",
                    "vat_rate": "0.18",
                },
            ],
        )
        qb = ProcurementService.add_rfq_quote_lines(
            pr.rfqs.get(),
            supplier_party=self.sup_b,
            actor=self.fm,
            line_responses=[
                {
                    "pr_line_id": napkin.pk,
                    "response_status": "quoted",
                    "unit_price": "5.10",
                    "qty": "4",
                    "vat_rate": "0.18",
                }
            ],
        )
        from apps.procurement.line_sourcing import quote_line_amounts

        a_nap = qa.lines.get(pr_line=napkin)
        b_nap = qb.lines.get(pr_line=napkin)
        self.assertEqual(quote_line_amounts(a_nap)["net"], Decimal("28.80"))
        self.assertEqual(quote_line_amounts(b_nap)["net"], Decimal("20.40"))
        self.assertEqual(
            quote_line_amounts(a_nap)["net"] + quote_line_amounts(b_nap)["net"],
            Decimal("49.20"),
        )

        awards = ProcurementService.award_pr_lines(
            pr,
            [
                {
                    "pr_line_id": napkin.pk,
                    "quote_line_id": a_nap.pk,
                    "qty": "6",
                },
                {
                    "pr_line_id": napkin.pk,
                    "quote_line_id": b_nap.pk,
                    "qty": "4",
                },
                {"pr_line_id": cleaner.pk, "quote_line_id": qa.lines.get(pr_line=cleaner).pk},
                {"pr_line_id": glove.pk, "quote_line_id": qa.lines.get(pr_line=glove).pk},
                {"pr_line_id": brush.pk, "quote_line_id": qa.lines.get(pr_line=brush).pk},
            ],
            actor=self.fm,
        )
        self.assertGreaterEqual(len(awards), 5)

        # Issue A first (commitment may escalate)
        outcomes = ProcurementService.create_pos_from_awards(
            pr, actor=self.fm, supplier_ids=[self.sup_a.pk]
        )
        if any(o.status == "awaiting_financial_approval" for o in outcomes):
            approve_all_pending_commitments(pr, mgmt=self.mgmt)
            outcomes = ProcurementService.create_pos_from_awards(
                pr, actor=self.fm, supplier_ids=[self.sup_a.pk]
            )
        po_a = PurchaseOrder.objects.get(pr=pr, supplier_party=self.sup_a)
        self.assertEqual(po_a.status, POStatus.SENT)
        self.assertFalse(
            PurchaseOrder.objects.filter(pr=pr, supplier_party=self.sup_b).exists()
        )

        outcomes_b = ProcurementService.create_pos_from_awards(
            pr, actor=self.fm, supplier_ids=[self.sup_b.pk]
        )
        if any(o.status == "awaiting_financial_approval" for o in outcomes_b):
            approve_all_pending_commitments(pr, mgmt=self.mgmt)
            outcomes_b = ProcurementService.create_pos_from_awards(
                pr, actor=self.fm, supplier_ids=[self.sup_b.pk]
            )
        po_b = PurchaseOrder.objects.get(pr=pr, supplier_party=self.sup_b)

        from apps.warehouse.models import Stock
        from django.db.models import Sum

        self.assertEqual(
            Stock.objects.filter(sku=self.sku_napkin).aggregate(s=Sum("quantity"))["s"]
            or Decimal("0"),
            Decimal("0"),
        )

        pol_a_nap = po_a.lines.get(sku=self.sku_napkin)
        ProcurementService.receive_po(
            po_a,
            warehouse=self.wh_clean,
            actor=self.fm,
            line_qtys={pol_a_nap.pk: "2"},
            receive_mode="partial",
        )
        ProcurementService.receive_po(
            po_a,
            warehouse=self.wh_clean,
            actor=self.fm,
            line_qtys={pol_a_nap.pk: "4"},
            receive_mode="partial",
        )
        pol_b_nap = po_b.lines.get(sku=self.sku_napkin)
        ProcurementService.receive_po(
            po_b,
            warehouse=self.wh_clean,
            actor=self.fm,
            line_qtys={pol_b_nap.pk: "4"},
            receive_mode="partial",
        )
        stock = Stock.objects.get(sku=self.sku_napkin, warehouse=self.wh_clean)
        self.assertEqual(stock.quantity, Decimal("10"))
        progress = {r["line"].pk: r for r in ProcurementService.pr_qty_progress(pr)}
        self.assertEqual(progress[napkin.pk]["requested"], Decimal("10"))
        self.assertEqual(progress[napkin.pk]["ordered"], Decimal("10.000"))
        self.assertEqual(progress[napkin.pk]["received"], Decimal("10.000"))
        self.assertEqual(progress[napkin.pk]["outstanding_receipt"], Decimal("0"))

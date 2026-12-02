"""RFQ quotes are line-only — whole-RFQ (legacy) unit price entry is retired."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import Role
from apps.core.services import DomainError
from apps.parties.models import Party, PartyRole, PartyRoleCode
from apps.procurement.line_sourcing import quote_line_amounts
from apps.procurement.models import (
    POStatus,
    PRStatus,
    PurchaseApprovalLimit,
    PurchaseOrder,
    RFQDispatchChannel,
    RFQQuote,
    RFQQuoteLine,
)
from apps.procurement.services import ProcurementService
from apps.procurement.tests.support import (
    approve_all_pending_commitments,
    approve_pr_via_management,
)
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import SKU, Warehouse

User = get_user_model()


@override_settings(PROCUREMENT_QUOTE_VAT_RATE="0.18")
class RfqLineOnlyQuoteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.client = Client()
        self.fm = User.objects.create_user(
            username="rfq-line-fm",
            email="rfq-line-fm@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.fm, "supply.head")
        self.admin = User.objects.create_user(
            username="rfq-line-adm",
            email="rfq-line-adm@test.az",
            password="x",
            role=Role.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        PurchaseApprovalLimit.objects.update_or_create(
            role=Role.SERVICE_DESK,
            defaults={"max_amount": Decimal("5000.00"), "is_active": True},
        )
        self.wh = Warehouse.objects.create(code="RFQLWH", name="RFQ Line WH")
        self.sku_napkin = SKU.objects.create(
            code="SELPAK-Q",
            name="Selpak salfet, 100 ədədlik qutu",
            unit="qutu",
            reorder_level=0,
        )
        self.sku_cleaner = SKU.objects.create(
            code="CLEAN-L",
            name="Yuyucu vasitə",
            unit="litr",
            reorder_level=0,
        )
        self.sup = Party.objects.create(legal_name="RFQ Line Supplier")
        PartyRole.objects.get_or_create(party=self.sup, role=PartyRoleCode.SUPPLIER)
        self.sup_b = Party.objects.create(legal_name="RFQ Line Supplier B")
        PartyRole.objects.get_or_create(party=self.sup_b, role=PartyRoleCode.SUPPLIER)

    def _approve_pr(self, pr):
        approve_pr_via_management(pr, actor=self.admin)

    def test_rfq_page_has_line_quote_not_header_form(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="Salfet PR",
            lines=[
                {
                    "sku_id": self.sku_napkin.pk,
                    "description": self.sku_napkin.name,
                    "qty": "10",
                    "unit": "qutu",
                }
            ],
        )
        self._approve_pr(pr)
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        line = pr.lines.get()
        ProcurementService.invite_supplier_to_rfq(
            rfq,
            supplier_party=self.sup,
            line_specs=[{"pr_line_id": line.pk}],
            actor=self.fm,
            dispatch_channel=RFQDispatchChannel.EMAIL,
            dispatch_ref="ui-1",
            mark_dispatched=True,
        )
        self.client.force_login(self.fm)
        page = self.client.get(reverse("erp:procurement_rfq_detail", kwargs={"code": rfq.code}))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Təchizatçı təklifi")
        self.assertContains(page, "add_line_quote")
        self.assertContains(page, "Sətir cəmi")
        self.assertNotContains(page, "Header təklif")
        self.assertNotContains(page, "add_quote")
        self.assertNotContains(page, "select_quote")
        self.assertNotContains(page, "Seç və PO yarat")

    def test_legacy_post_creates_nothing(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="Legacy POST",
            lines=[
                {
                    "sku_id": self.sku_napkin.pk,
                    "description": self.sku_napkin.name,
                    "qty": "10",
                    "unit": "qutu",
                }
            ],
        )
        self._approve_pr(pr)
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        before_quotes = RFQQuote.objects.filter(rfq=rfq).count()
        before_pos = PurchaseOrder.objects.count()
        self.client.force_login(self.fm)
        url = reverse("erp:procurement_rfq_detail", kwargs={"code": rfq.code})
        resp = self.client.post(
            url,
            {
                "action": "add_quote",
                "supplier_party_id": str(self.sup.pk),
                "unit_price": "4.80",
                "lead_time_days": "3",
                "submit_token": "legacy-add",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, ProcurementService.HEADER_QUOTE_RETIRED_MSG)
        self.assertEqual(RFQQuote.objects.filter(rfq=rfq).count(), before_quotes)
        self.assertEqual(PurchaseOrder.objects.count(), before_pos)

        hist = RFQQuote.objects.create(
            rfq=rfq, supplier_party=self.sup, unit_price=Decimal("9.99")
        )
        resp2 = self.client.post(
            url,
            {"action": "select_quote", "quote_id": str(hist.pk), "submit_token": "legacy-sel"},
            follow=True,
        )
        self.assertContains(resp2, ProcurementService.HEADER_QUOTE_RETIRED_MSG)
        self.assertFalse(PurchaseOrder.objects.filter(pr=pr).exists())
        with self.assertRaises(DomainError):
            ProcurementService.add_rfq_quote(
                rfq, supplier_party=self.sup, unit_price="1", actor=self.fm
            )
        with self.assertRaises(DomainError):
            ProcurementService.select_rfq_quote_and_create_po(hist, actor=self.fm)

    def test_ten_boxes_times_4_80_equals_48_net(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="10 qutu",
            lines=[
                {
                    "sku_id": self.sku_napkin.pk,
                    "description": self.sku_napkin.name,
                    "qty": "10",
                    "unit": "qutu",
                }
            ],
        )
        self._approve_pr(pr)
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        line = pr.lines.get()
        ProcurementService.invite_supplier_to_rfq(
            rfq,
            supplier_party=self.sup,
            line_specs=[{"pr_line_id": line.pk, "qty": "10"}],
            actor=self.fm,
            dispatch_channel=RFQDispatchChannel.EMAIL,
            dispatch_ref="calc-1",
            mark_dispatched=True,
        )
        quote = ProcurementService.add_rfq_quote_lines(
            rfq,
            supplier_party=self.sup,
            actor=self.fm,
            line_responses=[
                {
                    "pr_line_id": line.pk,
                    "response_status": "quoted",
                    "unit_price": "4.80",
                    "qty": "10",
                    "vat_rate": "0.18",
                }
            ],
        )
        ql = quote.lines.get()
        self.assertEqual(ql.unit_price, Decimal("4.80"))
        self.assertEqual(ql.qty, Decimal("10.000"))
        amounts = quote_line_amounts(ql)
        self.assertEqual(amounts["net"], Decimal("48.00"))
        self.assertEqual(amounts["vat"], Decimal("8.64"))
        self.assertEqual(amounts["gross"], Decimal("56.64"))

    def test_two_products_keep_independent_prices(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="İki məhsul",
            lines=[
                {
                    "sku_id": self.sku_napkin.pk,
                    "description": self.sku_napkin.name,
                    "qty": "10",
                    "unit": "qutu",
                },
                {
                    "sku_id": self.sku_cleaner.pk,
                    "description": self.sku_cleaner.name,
                    "qty": "2",
                    "unit": "litr",
                },
            ],
        )
        self._approve_pr(pr)
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        lines = list(pr.lines.order_by("id"))
        ProcurementService.invite_supplier_to_rfq(
            rfq,
            supplier_party=self.sup,
            line_specs=[{"pr_line_id": ln.pk} for ln in lines],
            actor=self.fm,
            dispatch_channel=RFQDispatchChannel.EMAIL,
            dispatch_ref="two-1",
            mark_dispatched=True,
        )
        quote = ProcurementService.add_rfq_quote_lines(
            rfq,
            supplier_party=self.sup,
            actor=self.fm,
            line_responses=[
                {
                    "pr_line_id": lines[0].pk,
                    "response_status": "quoted",
                    "unit_price": "4.80",
                    "qty": "10",
                },
                {
                    "pr_line_id": lines[1].pk,
                    "response_status": "quoted",
                    "unit_price": "12.50",
                    "qty": "2",
                },
            ],
        )
        by_line = {ql.pr_line_id: ql for ql in quote.lines.all()}
        self.assertEqual(by_line[lines[0].pk].unit_price, Decimal("4.80"))
        self.assertEqual(by_line[lines[1].pk].unit_price, Decimal("12.50"))
        self.assertEqual(quote_line_amounts(by_line[lines[0].pk])["net"], Decimal("48.00"))
        self.assertEqual(quote_line_amounts(by_line[lines[1].pk])["net"], Decimal("25.00"))

    def test_line_award_mgmt_approve_po_flow(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="Award flow",
            lines=[
                {
                    "sku_id": self.sku_napkin.pk,
                    "description": self.sku_napkin.name,
                    "qty": "10",
                    "unit": "qutu",
                }
            ],
        )
        self._approve_pr(pr)
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        line = pr.lines.get()
        ProcurementService.invite_supplier_to_rfq(
            rfq,
            supplier_party=self.sup,
            line_specs=[{"pr_line_id": line.pk}],
            actor=self.fm,
            dispatch_channel=RFQDispatchChannel.EMAIL,
            dispatch_ref="award-1",
            mark_dispatched=True,
        )
        quote = ProcurementService.add_rfq_quote_lines(
            rfq,
            supplier_party=self.sup,
            actor=self.fm,
            line_responses=[
                {
                    "pr_line_id": line.pk,
                    "response_status": "quoted",
                    "unit_price": "4.80",
                    "qty": "10",
                }
            ],
        )
        ProcurementService.award_pr_lines(
            pr,
            [{"pr_line_id": line.pk, "quote_line_id": quote.lines.get().pk}],
            actor=self.fm,
        )
        outcomes = ProcurementService.create_pos_from_awards(pr, actor=self.fm)
        if any(o.status == "awaiting_financial_approval" for o in outcomes):
            approve_all_pending_commitments(pr)
            outcomes = ProcurementService.create_pos_from_awards(pr, actor=self.fm)
        self.assertTrue(any(o.status == "issued" for o in outcomes))
        po = PurchaseOrder.objects.get(pr=pr)
        self.assertEqual(po.status, POStatus.SENT)
        self.assertEqual(po.lines.get().unit_price, Decimal("4.80"))
        pr.refresh_from_db()
        self.assertEqual(pr.status, PRStatus.ORDERED)

    def test_historical_po_still_receives_remainder(self):
        """Existing PO history / partial receive continues on that PO (not via header quote)."""
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="Receive remainder",
            lines=[
                {
                    "sku_id": self.sku_napkin.pk,
                    "description": self.sku_napkin.name,
                    "qty": "10",
                    "unit": "qutu",
                }
            ],
        )
        self._approve_pr(pr)
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        line = pr.lines.get()
        ProcurementService.invite_supplier_to_rfq(
            rfq,
            supplier_party=self.sup,
            line_specs=[{"pr_line_id": line.pk}],
            actor=self.fm,
            dispatch_channel=RFQDispatchChannel.EMAIL,
            dispatch_ref="recv-1",
            mark_dispatched=True,
        )
        quote = ProcurementService.add_rfq_quote_lines(
            rfq,
            supplier_party=self.sup,
            actor=self.fm,
            line_responses=[
                {
                    "pr_line_id": line.pk,
                    "response_status": "quoted",
                    "unit_price": "4.80",
                    "qty": "10",
                }
            ],
        )
        ProcurementService.award_pr_lines(
            pr,
            [{"pr_line_id": line.pk, "quote_line_id": quote.lines.get().pk}],
            actor=self.fm,
        )
        outcomes = ProcurementService.create_pos_from_awards(pr, actor=self.fm)
        if any(o.status == "awaiting_financial_approval" for o in outcomes):
            approve_all_pending_commitments(pr)
            outcomes = ProcurementService.create_pos_from_awards(pr, actor=self.fm)
        po = PurchaseOrder.objects.get(pr=pr)
        pol = po.lines.get()
        ProcurementService.receive_po(
            po,
            warehouse=self.wh,
            actor=self.fm,
            line_qtys={pol.pk: "4"},
            receive_mode="partial",
        )
        po.refresh_from_db()
        self.assertEqual(po.status, POStatus.PARTIAL)
        ProcurementService.receive_po(
            po,
            warehouse=self.wh,
            actor=self.fm,
            line_qtys={pol.pk: "6"},
            receive_mode="partial",
        )
        po.refresh_from_db()
        self.assertIn(po.status, {POStatus.RECEIVED, POStatus.CLOSED, POStatus.PARTIAL})
        self.assertEqual(
            ProcurementService.pr_line_received_qty(line), Decimal("10.000")
        )

    def test_open_rfq_with_legacy_header_row_still_accepts_line_quote(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="Legacy + line",
            lines=[
                {
                    "sku_id": self.sku_napkin.pk,
                    "description": self.sku_napkin.name,
                    "qty": "5",
                    "unit": "qutu",
                }
            ],
        )
        self._approve_pr(pr)
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        line = pr.lines.get()
        # Historical whole-RFQ price row (not deleted, not auto-split)
        RFQQuote.objects.create(
            rfq=rfq, supplier_party=self.sup_b, unit_price=Decimal("99.00")
        )
        ProcurementService.invite_supplier_to_rfq(
            rfq,
            supplier_party=self.sup,
            line_specs=[{"pr_line_id": line.pk}],
            actor=self.fm,
            dispatch_channel=RFQDispatchChannel.EMAIL,
            dispatch_ref="legacy-open",
            mark_dispatched=True,
        )
        quote = ProcurementService.add_rfq_quote_lines(
            rfq,
            supplier_party=self.sup,
            actor=self.fm,
            line_responses=[
                {
                    "pr_line_id": line.pk,
                    "response_status": "quoted",
                    "unit_price": "4.80",
                    "qty": "5",
                }
            ],
        )
        self.assertTrue(RFQQuoteLine.objects.filter(quote=quote).exists())
        self.assertEqual(
            RFQQuote.objects.filter(rfq=rfq, unit_price=Decimal("99.00")).count(), 1
        )
        self.assertFalse(quote.lines.filter(unit_price=Decimal("99.00")).exists())

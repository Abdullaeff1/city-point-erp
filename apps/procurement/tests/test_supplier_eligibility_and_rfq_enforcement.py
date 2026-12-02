"""Regression checks for active supplier enforcement, directory filter, RFQ-only POs, and seed safety."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.accounting.services import seed_minimal_coa
from apps.accounts.models import Role
from apps.core.services import DomainError
from apps.finance.ap_services import SupplierInvoiceService, payable_balance
from apps.parties.models import Party, PartyRole, PartyRoleCode, PartyStatus, PartyType
from apps.procurement.models import (
    POStatus,
    PurchaseOrder,
    PurchaseRequest,
    RFQDispatchChannel,
)
from apps.procurement.services import ProcurementService
from apps.procurement.tests.support import (
    approve_all_pending_commitments,
    approve_pr_via_management,
    issue_priced_po,
)
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import Stock, Warehouse
from apps.warehouse.services import create_sku

User = get_user_model()


@override_settings(PROCUREMENT_QUOTE_VAT_RATE="0.18")
class SupplierEligibilityAndRFQEnforcementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()
        seed_minimal_coa()

    def setUp(self):
        self.head = User.objects.create_user(
            username="elg-head",
            email="elg-head@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.head, "supply.head")
        grant_user_permission(self.head, "procurement.view")
        grant_user_permission(self.head, "procurement.edit")
        grant_user_permission(self.head, "warehouse.view")
        grant_user_permission(self.head, "warehouse.edit")

        self.mgmt = User.objects.create_user(
            username="elg-mgmt",
            email="elg-mgmt@test.az",
            password="x",
            role=Role.MANAGEMENT,
            is_staff=True,
        )
        grant_user_permission(self.mgmt, "approval.decide")

        self.acct = User.objects.create_user(
            username="elg-acct",
            email="elg-acct@test.az",
            password="x",
            role=Role.ACCOUNTANT,
            is_staff=True,
        )

        self.wh = Warehouse.objects.create(code="ELGWH", name="Elg WH")
        self.sku = create_sku(
            code="ELG-01", name="Elg Item", unit="ədəd", actor=self.head
        )
        self.active_sup = Party.objects.create(
            legal_name="Active Supplier MMC",
            tax_id="1000000001",
            party_type=PartyType.ORGANIZATION,
            status=PartyStatus.ACTIVE,
        )
        PartyRole.objects.create(party=self.active_sup, role=PartyRoleCode.SUPPLIER)

        self.hist_sup = Party.objects.create(
            legal_name="Historical Retired MMC",
            tax_id="1000000002",
            party_type=PartyType.ORGANIZATION,
            status=PartyStatus.ACTIVE,
        )
        PartyRole.objects.create(party=self.hist_sup, role=PartyRoleCode.SUPPLIER)

        self.head_client = Client()
        self.head_client.force_login(self.head)
        self.acct_client = Client()
        self.acct_client.force_login(self.acct)

    def _create_historical_sent_po(self) -> PurchaseOrder:
        pr = ProcurementService.create_manual_pr(
            actor=self.head,
            title="Historical open PO",
            lines=[{"sku_id": self.sku.pk, "qty": "5", "unit": "ədəd"}],
        )
        approve_pr_via_management(pr, actor=self.head, mgmt=self.mgmt)
        po = issue_priced_po(
            pr,
            supplier=self.hist_sup,
            unit_price="10.00",
            actor=self.head,
            mgmt=self.mgmt,
        )
        self.hist_sup.status = PartyStatus.INACTIVE
        self.hist_sup.save(update_fields=["status"])
        return po

    def test_directory_defaults_to_active_and_exposes_inactive_filter(self):
        self.hist_sup.status = PartyStatus.INACTIVE
        self.hist_sup.save(update_fields=["status"])

        url = reverse("erp:procurement_suppliers")
        resp_default = self.head_client.get(url)
        self.assertEqual(resp_default.status_code, 200)
        self.assertContains(resp_default, self.active_sup.legal_name)
        self.assertNotContains(resp_default, self.hist_sup.legal_name)

        resp_inactive = self.head_client.get(f"{url}?status=inactive")
        self.assertEqual(resp_inactive.status_code, 200)
        self.assertNotContains(resp_inactive, self.active_sup.legal_name)
        self.assertContains(resp_inactive, self.hist_sup.legal_name)

        resp_all = self.head_client.get(f"{url}?status=all")
        self.assertEqual(resp_all.status_code, 200)
        self.assertContains(resp_all, self.active_sup.legal_name)
        self.assertContains(resp_all, self.hist_sup.legal_name)

    def test_historical_docs_receipt_and_ap_settlement_continue_for_inactive_supplier(self):
        po = self._create_historical_sent_po()
        rfq = po.pr.rfqs.get()

        # Historical pages remain readable with retired supplier identity
        self.assertContains(
            self.head_client.get(
                reverse("erp:procurement_supplier_detail", kwargs={"pk": self.hist_sup.pk})
            ),
            self.hist_sup.legal_name,
        )
        self.assertContains(
            self.head_client.get(
                reverse("erp:procurement_rfq_detail", kwargs={"code": rfq.code})
            ),
            self.hist_sup.legal_name,
        )
        po_resp = self.head_client.get(
            reverse("erp:procurement_po_detail", kwargs={"code": po.code})
        )
        self.assertContains(po_resp, self.hist_sup.legal_name)
        self.assertNotContains(po_resp, "Bu sifariş əsasında yenisini yarat")

        # Valid receipt against previously issued SENT PO succeeds
        ProcurementService.receive_po(
            po,
            warehouse=self.wh,
            actor=self.head,
            operation_key="hist-recv-1",
            receive_mode="full",
        )
        po.refresh_from_db()
        self.assertEqual(po.status, POStatus.RECEIVED)
        self.assertEqual(
            Stock.objects.get(sku=self.sku, warehouse=self.wh).quantity,
            Decimal("5.000"),
        )

        # Finance AP create view and settlement work for historical inactive supplier
        ap_form = self.acct_client.get(reverse("finance:payable_create"))
        self.assertContains(ap_form, self.hist_sup.legal_name)

        po_line = po.lines.get()
        ap_inv = SupplierInvoiceService.create_draft(
            supplier_party=self.hist_sup,
            supplier_invoice_no="HIST-INV-001",
            invoice_date=date(2026, 12, 2),
            lines=[
                {
                    "po_line_id": po_line.pk,
                    "qty_invoiced": Decimal("5"),
                    "unit_price": Decimal("10.00"),
                }
            ],
            actor=self.acct,
        )
        SupplierInvoiceService.validate_and_match_or_hold(ap_inv, actor=self.acct)
        SupplierInvoiceService.recognize_payable(ap_inv, actor=self.acct)
        payment = SupplierInvoiceService.settle_under_commitment(
            ap_inv,
            amount=Decimal("50.00"),
            paid_at=date(2026, 12, 2),
            reference="HIST-PAY-001",
            actor=self.acct,
        )
        self.assertEqual(payment.amount, Decimal("50.00"))
        self.assertEqual(payable_balance(ap_inv), Decimal("0.00"))

    def test_inactive_supplier_blocked_across_rfq_award_po_and_reorder(self):
        po = self._create_historical_sent_po()
        # Complete historical PO first so eligibility check (not status) is isolated on reorder
        ProcurementService.receive_po(
            po,
            warehouse=self.wh,
            actor=self.head,
            operation_key="hist-recv-2",
            receive_mode="full",
        )

        # Reorder blocked on service + UI GET/POST for inactive supplier
        with self.assertRaises(DomainError):
            ProcurementService.assert_can_reorder_po(self.head, po)
        with self.assertRaises(DomainError):
            ProcurementService.reorder_from_po(
                po,
                actor=self.head,
                lines=[
                    {
                        "sku_id": self.sku.pk,
                        "description": self.sku.name,
                        "qty": "2",
                        "unit": "ədəd",
                        "unit_price": "10.00",
                    }
                ],
            )
        pr_before = PurchaseRequest.objects.count()
        reorder_url = reverse("erp:procurement_po_reorder", kwargs={"code": po.code})
        self.assertIn(self.head_client.get(reorder_url).status_code, (302, 403))
        self.assertIn(self.head_client.post(reorder_url, {}).status_code, (302, 403))
        self.assertEqual(PurchaseRequest.objects.count(), pr_before)

        # New PR / RFQ cannot invite, quote, award, or issue PO for inactive supplier
        pr = ProcurementService.create_manual_pr(
            actor=self.head,
            title="New blocked purchase",
            lines=[{"sku_id": self.sku.pk, "qty": "3", "unit": "ədəd"}],
        )
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.head)
        line = pr.lines.get()

        rfq_html = self.head_client.get(
            reverse("erp:procurement_rfq_detail", kwargs={"code": rfq.code})
        )
        self.assertContains(rfq_html, self.active_sup.legal_name)
        self.assertNotContains(rfq_html, self.hist_sup.legal_name)

        with self.assertRaises(DomainError):
            ProcurementService.invite_supplier_to_rfq(
                rfq,
                supplier_party=self.hist_sup,
                line_specs=[{"pr_line_id": line.pk, "qty": "3"}],
                actor=self.head,
                dispatch_channel=RFQDispatchChannel.MANUAL,
                dispatch_ref="blk-1",
                mark_dispatched=True,
            )

        # Deactivation mid-flight between invite/quote/award/approval/PO issuance
        mid_sup = Party.objects.create(
            legal_name="Mid Flight Supplier MMC",
            tax_id="1000000003",
            party_type=PartyType.ORGANIZATION,
            status=PartyStatus.ACTIVE,
        )
        PartyRole.objects.create(party=mid_sup, role=PartyRoleCode.SUPPLIER)
        inv = ProcurementService.invite_supplier_to_rfq(
            rfq,
            supplier_party=mid_sup,
            line_specs=[{"pr_line_id": line.pk, "qty": "3"}],
            actor=self.head,
            dispatch_channel=RFQDispatchChannel.MANUAL,
            dispatch_ref="mid-1",
            mark_dispatched=True,
        )
        quote = ProcurementService.add_rfq_quote_lines(
            rfq,
            supplier_party=mid_sup,
            actor=self.head,
            invitation=inv,
            line_responses=[
                {
                    "pr_line_id": line.pk,
                    "response_status": "quoted",
                    "unit_price": "12.00",
                    "qty": "3",
                    "vat_rate": "0",
                    "price_includes_vat": True,
                }
            ],
        )
        ql = quote.lines.get()
        ProcurementService.award_pr_lines(
            pr,
            [{"pr_line_id": line.pk, "quote_line_id": ql.pk, "qty": "3"}],
            actor=self.head,
        )
        ProcurementService.create_pos_from_awards(pr, actor=self.head)
        approve_all_pending_commitments(pr, mgmt=self.mgmt)

        mid_sup.status = PartyStatus.INACTIVE
        mid_sup.save(update_fields=["status"])

        outcomes = ProcurementService.create_pos_from_awards(pr, actor=self.head)
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0].status, "failed")
        self.assertEqual(pr.purchase_orders.count(), 0)

    def test_direct_po_bypass_retired_on_service_and_views(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.head,
            title="No direct PO",
            lines=[{"sku_id": self.sku.pk, "qty": "2", "unit": "ədəd"}],
        )
        with self.assertRaises(DomainError):
            ProcurementService.create_po_from_pr(
                pr, supplier_party=self.active_sup, actor=self.head, unit_price="5"
            )
        pr_url = reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
        self.assertNotContains(self.head_client.get(pr_url), 'value="create_po"')
        self.head_client.post(
            pr_url,
            {"action": "create_po", "supplier_party_id": str(self.active_sup.pk)},
        )
        self.head_client.post(
            reverse("erp:procurement"),
            {
                "action": "create_po",
                "pr_id": str(pr.pk),
                "supplier_party_id": str(self.active_sup.pk),
            },
        )
        self.assertEqual(PurchaseOrder.objects.count(), 0)

    def test_seed_procurement_demo_refuses_nonempty_operator_db(self):
        with self.assertRaises(CommandError):
            call_command("seed_procurement_demo")

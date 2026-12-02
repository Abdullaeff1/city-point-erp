"""§4 — Bir rəhbərlik təsdiqi: PR→RFQ→commitment→PO→pay without second AR."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounting.services import seed_minimal_coa
from apps.accounts.models import Role
from apps.core.services import DomainError
from apps.finance.ap_services import SupplierInvoiceService, WF_SUPPLIER_PAYMENT
from apps.parties.models import Party, PartyRole, PartyRoleCode
from apps.procurement.models import (
    POStatus,
    PRStatus,
    PurchaseApprovalLimit,
    PurchaseRequest,
    RFQDispatchChannel,
)
from apps.procurement.services import (
    RULE_VERSION_SINGLE_MGMT,
    WF_PROCUREMENT_COMMITMENT,
    WF_PROCUREMENT_PR,
    ProcurementService,
)
from apps.procurement.tests.support import (
    approve_pending_commitment,
    management_approver,
)
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import Warehouse
from apps.warehouse.services import create_sku
from apps.workflows.models import ApprovalRequest, ApprovalStatus

User = get_user_model()


@override_settings(PROCUREMENT_QUOTE_VAT_RATE="0")
class SingleMgmtApprovalAcceptanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()
        seed_minimal_coa()

    def setUp(self):
        self.client = Client()
        self.fm = User.objects.create_user(
            username="sma-fm",
            email="sma-fm@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.fm, "supply.head")
        self.mgmt = User.objects.create_user(
            username="sma-mgmt",
            email="sma-mgmt@test.az",
            password="x",
            role=Role.MANAGEMENT,
            is_staff=True,
        )
        grant_user_permission(self.mgmt, "approval.view")
        grant_user_permission(self.mgmt, "approval.decide")
        self.accountant = User.objects.create_user(
            username="sma-acc",
            email="sma-acc@test.az",
            password="x",
            role=Role.ACCOUNTANT,
            is_staff=True,
        )
        grant_user_permission(self.accountant, "finance.edit")
        PurchaseApprovalLimit.objects.update_or_create(
            role=Role.SERVICE_DESK,
            defaults={"max_amount": Decimal("5000.00"), "is_active": True},
        )
        self.wh = Warehouse.objects.create(code="SMA-WH", name="SMA anbar")
        self.sku = create_sku(
            code="SMA-BOX",
            name="Sınaq qutu",
            unit="qutu",
            warehouses=[{"warehouse": self.wh, "reorder_level": "1"}],
            actor=self.fm,
        )
        self.sup_a = Party.objects.create(legal_name="SMA Supplier A")
        self.sup_b = Party.objects.create(legal_name="SMA Supplier B")
        for p in (self.sup_a, self.sup_b):
            PartyRole.objects.get_or_create(party=p, role=PartyRoleCode.SUPPLIER)

    def _quote_and_award(self, pr, *, supplier, qty, unit_price):
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        line = pr.lines.get()
        ProcurementService.invite_supplier_to_rfq(
            rfq,
            supplier_party=supplier,
            line_specs=[{"pr_line_id": line.pk, "qty": qty}],
            actor=self.fm,
            dispatch_channel=RFQDispatchChannel.EMAIL,
            dispatch_ref="sma",
            mark_dispatched=True,
        )
        quote = ProcurementService.add_rfq_quote_lines(
            rfq,
            supplier_party=supplier,
            actor=self.fm,
            line_responses=[
                {
                    "pr_line_id": line.pk,
                    "response_status": "quoted",
                    "unit_price": unit_price,
                    "qty": qty,
                    "vat_rate": "0",
                    "price_includes_vat": True,
                }
            ],
        )
        ql = quote.lines.get(pr_line_id=line.pk)
        awards = ProcurementService.award_pr_lines(
            pr,
            [{"pr_line_id": line.pk, "quote_line_id": ql.pk, "qty": qty}],
            actor=self.fm,
        )
        return rfq, awards

    def test_pr_no_process_ar_rfq_then_one_commitment_and_split_pay(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="50 qutu alış",
            notes="Operator ehtiyacı",
            lines=[{"sku_id": self.sku.pk, "qty": "50"}],
        )
        self.assertEqual(pr.status, PRStatus.SUBMITTED)
        ct = ContentType.objects.get_for_model(PurchaseRequest)
        self.assertFalse(
            ApprovalRequest.objects.filter(
                workflow_code=WF_PROCUREMENT_PR, entity_type=ct, entity_id=pr.pk
            ).exists()
        )

        self.client.force_login(self.mgmt)
        home = self.client.get(reverse("erp:dashboard"))
        self.assertContains(home, "Satınalma təsdiqləri")
        self.assertEqual(
            ApprovalRequest.objects.filter(
                workflow_code=WF_PROCUREMENT_COMMITMENT, status=ApprovalStatus.PENDING
            ).count(),
            0,
        )

        self.client.force_login(self.fm)
        detail = self.client.get(
            reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
        )
        self.assertContains(detail, "Qiymət sorğusu yarat")
        self.assertNotContains(detail, "Rəhbərliyə göndər")
        self.assertNotContains(detail, "Rəhbərliyin təsdiqi gözlənilir")

        rfq, awards = self._quote_and_award(
            pr, supplier=self.sup_a, qty="50", unit_price="12"
        )
        del rfq
        outcomes = ProcurementService.create_pos_from_awards(pr, actor=self.fm)
        self.assertTrue(
            any(o.status == "awaiting_financial_approval" for o in outcomes)
        )
        pending = ApprovalRequest.objects.filter(
            workflow_code=WF_PROCUREMENT_COMMITMENT,
            status=ApprovalStatus.PENDING,
            entity_id=pr.pk,
        )
        self.assertEqual(pending.count(), 1)
        req = pending.get()
        payload = req.payload or {}
        self.assertEqual(payload.get("rule_version"), RULE_VERSION_SINGLE_MGMT)
        self.assertTrue(payload.get("grants_payment_authority"))
        self.assertEqual(Decimal(payload["amount"]), Decimal("600.00"))

        self.client.force_login(self.mgmt)
        queue = self.client.get(
            reverse("erp:approvals") + "?workflow=procurement.commitment"
        )
        self.assertContains(queue, pr.code)
        self.assertContains(queue, "600")
        decide = self.client.post(
            reverse("erp:approvals"),
            {"approval_id": str(req.pk), "action": "approve", "comment": "ok"},
        )
        self.assertEqual(decide.status_code, 302)
        # Exactly one Management purchase decision for this PR.
        self.assertEqual(
            ApprovalRequest.objects.filter(
                workflow_code=WF_PROCUREMENT_COMMITMENT,
                status=ApprovalStatus.APPROVED,
                entity_id=pr.pk,
            ).count(),
            1,
        )

        outcomes2 = ProcurementService.create_pos_from_awards(pr, actor=self.fm)
        self.assertEqual(outcomes2[0].status, "issued")
        po = pr.purchase_orders.get()
        self.assertEqual(po.status, POStatus.SENT)
        self.assertEqual(po.supplier_party_id, self.sup_a.pk)

        ProcurementService.receive_po(
            po, warehouse=self.wh, actor=self.fm, receive_mode="full"
        )
        line = po.lines.get()
        inv = SupplierInvoiceService.create_draft(
            supplier_party=self.sup_a,
            supplier_invoice_no="SMA-INV-1",
            lines=[
                {
                    "po_line": line,
                    "qty_invoiced": Decimal("50"),
                    "unit_price": Decimal("12"),
                    "tax_rate": Decimal("0"),
                }
            ],
            actor=self.accountant,
        )
        inv = SupplierInvoiceService.validate_and_match_or_hold(inv, actor=self.accountant)
        inv = SupplierInvoiceService.recognize_payable(inv, actor=self.accountant)

        # No finance.supplier_payment — settle under commitment.
        before_sp = ApprovalRequest.objects.filter(
            workflow_code=WF_SUPPLIER_PAYMENT
        ).count()
        p1 = SupplierInvoiceService.settle_under_commitment(
            inv,
            amount=Decimal("400.00"),
            actor=self.accountant,
            reference="TRX-SMA-400",
            paid_at=timezone.localdate(),
        )
        self.assertEqual(p1.amount, Decimal("400.00"))
        p2 = SupplierInvoiceService.settle_under_commitment(
            inv,
            amount=Decimal("200.00"),
            actor=self.accountant,
            reference="TRX-SMA-200",
            paid_at=timezone.localdate(),
        )
        self.assertEqual(p2.amount, Decimal("200.00"))
        self.assertEqual(
            ApprovalRequest.objects.filter(workflow_code=WF_SUPPLIER_PAYMENT).count(),
            before_sp,
        )

        req.refresh_from_db()
        remaining = ProcurementService.remaining_payment_authority(
            req.payload, supplier_id=self.sup_a.pk
        )
        self.assertEqual(remaining, Decimal("0.00"))

        with self.assertRaises(DomainError):
            SupplierInvoiceService.settle_under_commitment(
                inv,
                amount=Decimal("1.00"),
                actor=self.accountant,
                reference="TRX-SMA-EXTRA",
            )
        with self.assertRaises(DomainError):
            SupplierInvoiceService.settle_under_commitment(
                inv,
                amount=Decimal("200.00"),
                actor=self.accountant,
                reference="TRX-SMA-400",  # duplicate bank ref
            )

        # Other supplier cannot spend this ceiling.
        # Other supplier invoice (no matching consumed commitment for B).
        inv_b = SupplierInvoiceService.create_draft(
            supplier_party=self.sup_b,
            supplier_invoice_no="SMA-INV-B",
            lines=[
                {
                    "po_line": line,
                    "qty_invoiced": Decimal("1"),
                    "unit_price": Decimal("1"),
                    "tax_rate": Decimal("0"),
                }
            ],
            actor=self.accountant,
        )
        self.assertIsNone(
            ProcurementService.find_payment_authority_for_invoice(inv_b)
        )
        del awards

    def test_legacy_commitment_without_payment_flag_needs_finance_ar(self):
        """Köhnə təsdiqlərə geriyə dönük ödəniş səlahiyyəti vermə."""
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="Legacy pay",
            lines=[{"sku_id": self.sku.pk, "qty": "2"}],
        )
        self._quote_and_award(pr, supplier=self.sup_a, qty="2", unit_price="10")
        ProcurementService.create_pos_from_awards(pr, actor=self.fm)
        req = ApprovalRequest.objects.get(
            workflow_code=WF_PROCUREMENT_COMMITMENT,
            status=ApprovalStatus.PENDING,
            entity_id=pr.pk,
        )
        # Strip new-rule flags before approve (simulate historical payload).
        payload = dict(req.payload or {})
        payload.pop("grants_payment_authority", None)
        payload.pop("rule_version", None)
        payload.pop("payment_consumed", None)
        req.payload = payload
        req.save(update_fields=["payload", "updated_at"])
        approve_pending_commitment(pr, mgmt=self.mgmt)
        outcomes = ProcurementService.create_pos_from_awards(pr, actor=self.fm)
        self.assertEqual(outcomes[0].status, "issued")
        po = pr.purchase_orders.get()
        ProcurementService.receive_po(
            po, warehouse=self.wh, actor=self.fm, receive_mode="full"
        )
        line = po.lines.get()
        inv = SupplierInvoiceService.create_draft(
            supplier_party=self.sup_a,
            supplier_invoice_no="LEG-1",
            lines=[
                {
                    "po_line": line,
                    "qty_invoiced": Decimal("2"),
                    "unit_price": Decimal("10"),
                    "tax_rate": Decimal("0"),
                }
            ],
            actor=self.accountant,
        )
        inv = SupplierInvoiceService.validate_and_match_or_hold(inv, actor=self.accountant)
        inv = SupplierInvoiceService.recognize_payable(inv, actor=self.accountant)
        self.assertEqual(
            SupplierInvoiceService.commitment_payment_headroom(inv), Decimal("0.00")
        )
        with self.assertRaises(DomainError):
            SupplierInvoiceService.settle_under_commitment(
                inv,
                amount=Decimal("20.00"),
                actor=self.accountant,
                reference="TRX-LEG",
            )
        # Classic path still works.
        pay_req = SupplierInvoiceService.request_supplier_payment(
            inv, amount=Decimal("20.00"), actor=self.accountant
        )
        self.assertEqual(pay_req.workflow_code, WF_SUPPLIER_PAYMENT)

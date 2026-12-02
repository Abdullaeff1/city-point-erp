"""Remaining operator acceptance: legacy escalate, reject reason, warehouse split, AP pay.

Uses Django test client against isolated test DB (same views/templates as browser).
Does not write to the live operator database.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db.models import Sum
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.accounting.services import AccountingService, seed_minimal_coa
from apps.accounts.models import Role
from apps.core.services import DomainError
from apps.finance.ap_services import (
    payable_balance,
    posted_ap_balance,
)
from apps.billing.models import SupplierInvoice
from apps.maintenance.models import WorkOrder, WorkOrderPriority, WorkOrderStatus
from apps.parties.models import Party, PartyRole, PartyRoleCode, PartyType
from apps.procurement.models import (
    POStatus,
    PRLine,
    PRSource,
    PRStatus,
    PurchaseApprovalLimit,
    PurchaseOrder,
    PurchaseRequest,
    RFQ,
    RFQDispatchChannel,
)
from apps.procurement.services import WF_PROCUREMENT_PR, ProcurementService
from apps.procurement.tests.support import (
    approve_all_pending_commitments,
    approve_pr_via_management,
    issue_priced_po,
)
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import Stock, Warehouse, WarehouseIssue
from apps.warehouse.services import create_sku
from apps.workflows.models import ApprovalRequest, ApprovalStatus

User = get_user_model()


@override_settings(PROCUREMENT_QUOTE_VAT_RATE="0.18")
class LegacyPrEscalateHttpTests(TestCase):
    """submitted + RFQ, no process AR → Rəhbərliyə göndər → Management queue."""

    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.fm = User.objects.create_user(
            username="oa-leg-fm",
            email="oa-leg-fm@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.fm, "supply.head")
        self.mgmt = User.objects.create_user(
            username="oa-leg-mgmt",
            email="oa-leg-mgmt@test.az",
            password="x",
            role=Role.MANAGEMENT,
            is_staff=True,
        )
        grant_user_permission(self.mgmt, "approval.view")
        grant_user_permission(self.mgmt, "approval.decide")
        self.desk = User.objects.create_user(
            username="oa-leg-desk",
            email="oa-leg-desk@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        PurchaseApprovalLimit.objects.update_or_create(
            role=Role.SERVICE_DESK,
            defaults={"max_amount": Decimal("5000.00"), "is_active": True},
        )
        self.wh = Warehouse.objects.create(code="OA-LEG-WH", name="Leg WH")
        self.sku = create_sku(
            code="OA-LEG-SKU",
            name="Legacy item",
            unit="qutu",
            warehouses=[{"warehouse": self.wh, "reorder_level": "1"}],
            actor=self.fm,
        )
        self.sup = Party.objects.create(legal_name="OA Leg Supplier")
        PartyRole.objects.get_or_create(party=self.sup, role=PartyRoleCode.SUPPLIER)
        # Mimic pre-fix PR-1001: submitted MANUAL + RFQ, no process ApprovalRequest
        self.pr = PurchaseRequest.objects.create(
            code="PR-OA-LEG",
            title="Köhnə submitted PR",
            status=PRStatus.SUBMITTED,
            source=PRSource.MANUAL,
            requested_by=self.fm,
            notes="legacy",
        )
        self.line = PRLine.objects.create(
            pr=self.pr,
            sku=self.sku,
            description=self.sku.name,
            qty=Decimal("10"),
            unit="qutu",
        )
        self.rfq = RFQ.objects.create(
            code="RFQ-OA-LEG", title="Legacy RFQ", pr=self.pr
        )
        ct = ContentType.objects.get_for_model(PurchaseRequest)
        self.assertFalse(
            ApprovalRequest.objects.filter(
                workflow_code=WF_PROCUREMENT_PR, entity_type=ct, entity_id=self.pr.pk
            ).exists()
        )
        self.fm_client = Client()
        self.fm_client.force_login(self.fm)
        self.mgmt_client = Client()
        self.mgmt_client.force_login(self.mgmt)
        self.desk_client = Client()
        self.desk_client.force_login(self.desk)

    def test_submitted_pr_ready_for_rfq_without_process_ar(self):
        url = reverse("erp:procurement_pr_detail", kwargs={"code": self.pr.code})
        page = self.fm_client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Rəhbərliyə göndər")
        self.assertNotContains(page, "Rəhbərliyin təsdiqi gözlənilir")
        self.assertContains(page, "Qiymət sorğusu yarat")
        self.assertContains(page, self.rfq.code)

        # approve_pr retired — does not create process AR
        before = ApprovalRequest.objects.filter(workflow_code=WF_PROCUREMENT_PR).count()
        post = self.fm_client.post(
            url,
            {"action": "approve_pr", "submit_token": "esc-1"},
            follow=True,
        )
        self.assertEqual(post.status_code, 200)
        self.assertEqual(
            ApprovalRequest.objects.filter(workflow_code=WF_PROCUREMENT_PR).count(),
            before,
        )

        home = self.mgmt_client.get(reverse("erp:dashboard"))
        self.assertContains(home, "Satınalma təsdiqləri")
        self.assertTrue(RFQ.objects.filter(pk=self.rfq.pk, pr=self.pr).exists())
        self.pr.refresh_from_db()
        self.assertEqual(self.pr.status, PRStatus.SUBMITTED)


@override_settings(PROCUREMENT_QUOTE_VAT_RATE="0.18")
class NewPrStatusAndRejectHttpTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.fm = User.objects.create_user(
            username="oa-new-fm",
            email="oa-new-fm@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.fm, "supply.head")
        self.mgmt = User.objects.create_user(
            username="oa-new-mgmt",
            email="oa-new-mgmt@test.az",
            password="x",
            role=Role.MANAGEMENT,
            is_staff=True,
        )
        grant_user_permission(self.mgmt, "approval.view")
        grant_user_permission(self.mgmt, "approval.decide")
        PurchaseApprovalLimit.objects.update_or_create(
            role=Role.SERVICE_DESK,
            defaults={"max_amount": Decimal("5000.00"), "is_active": True},
        )
        self.wh = Warehouse.objects.create(code="OA-NEW-WH", name="New WH")
        self.sku = create_sku(
            code="OA-NEW-SKU",
            name="New item",
            unit="ədəd",
            warehouses=[{"warehouse": self.wh, "reorder_level": "0"}],
            actor=self.fm,
        )
        self.fm_client = Client()
        self.fm_client.force_login(self.fm)
        self.mgmt_client = Client()
        self.mgmt_client.force_login(self.mgmt)

    def test_new_pr_no_waiting_copy_and_legacy_reject_reason(self):
        form = self.fm_client.get(reverse("erp:procurement_pr_create"))
        token = form.context["submit_token"]
        self.fm_client.post(
            reverse("erp:procurement_pr_create"),
            {
                "title": "Avtomatik növbə",
                "submit_token": token,
                "line_sku_0": str(self.sku.pk),
                "line_qty_0": "2",
            },
        )
        pr = PurchaseRequest.objects.get(title="Avtomatik növbə")
        detail = self.fm_client.get(
            reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
        )
        self.assertNotContains(detail, "Rəhbərliyin təsdiqi gözlənilir")
        self.assertNotContains(detail, "Rəhbərliyə göndər")
        self.assertContains(detail, "Qiymət sorğusu yarat")
        listing = self.fm_client.get(reverse("erp:procurement"))
        self.assertNotContains(listing, "Rəhbərliyin təsdiqi gözlənilir")

        # Legacy reject path: historical process AR still decidable.
        from apps.workflows.services import ApprovalService

        ar = ApprovalService.request(
            workflow_code=WF_PROCUREMENT_PR,
            requested_by=self.fm,
            entity=pr,
            payload={"pr_id": pr.pk, "code": pr.code, "decision_scope": "process_only"},
        )
        self.mgmt_client.post(
            reverse("erp:approvals"),
            {
                "approval_id": str(ar.pk),
                "action": "reject",
                "comment": "Büdcə ayrılmayıb",
            },
        )
        pr.refresh_from_db()
        self.assertEqual(pr.status, PRStatus.REJECTED)
        page = self.fm_client.get(
            reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
        )
        self.assertContains(page, "Rəhbərlik rədd etdi")
        self.assertContains(page, "Büdcə ayrılmayıb")
        self.assertNotContains(page, "Qiymət sorğusu yarat")
        with self.assertRaises(DomainError):
            ProcurementService.create_rfq_from_pr(pr, actor=self.fm)


@override_settings(PROCUREMENT_QUOTE_VAT_RATE="0.18")
class FourProductWarehouseAndApHttpTests(TestCase):
    """Receive split warehouses, issue 2 napkins, AP partial pay via portal HTTP."""

    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        seed_minimal_coa()
        self.fm = User.objects.create_user(
            username="oa-wh-fm",
            email="oa-wh-fm@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(self.fm, "supply.head")
        self.mgmt = User.objects.create_user(
            username="oa-wh-mgmt",
            email="oa-wh-mgmt@test.az",
            password="x",
            role=Role.MANAGEMENT,
            is_staff=True,
        )
        grant_user_permission(self.mgmt, "approval.view")
        grant_user_permission(self.mgmt, "approval.decide")
        self.acct = User.objects.create_user(
            username="oa-wh-acct",
            email="oa-wh-acct@test.az",
            password="x",
            role=Role.ACCOUNTANT,
            is_staff=True,
        )
        self.desk = User.objects.create_user(
            username="oa-wh-desk",
            email="oa-wh-desk@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        PurchaseApprovalLimit.objects.update_or_create(
            role=Role.SERVICE_DESK,
            defaults={"max_amount": Decimal("50000.00"), "is_active": True},
        )
        self.wh_clean = Warehouse.objects.create(code="OA-CLN", name="Təmizlik anbarı")
        self.wh_repair = Warehouse.objects.create(code="OA-REP", name="Təmir anbarı")
        self.sku_napkin = create_sku(
            code="OA-NAP",
            name="100 ədədlik salfet",
            unit="qutu",
            warehouses=[{"warehouse": self.wh_clean, "reorder_level": "5"}],
            actor=self.fm,
        )
        self.sku_cleaner = create_sku(
            code="OA-CLN",
            name="Yuyucu vasitə",
            unit="litr",
            warehouses=[{"warehouse": self.wh_clean, "reorder_level": "2"}],
            actor=self.fm,
        )
        self.sku_glove = create_sku(
            code="OA-GLV",
            name="Qoruyucu əlcək",
            unit="cüt",
            warehouses=[
                {"warehouse": self.wh_clean, "reorder_level": "10"},
                {"warehouse": self.wh_repair, "reorder_level": "4"},
            ],
            actor=self.fm,
        )
        self.sku_brush = create_sku(
            code="OA-BRS",
            name="Boya fırçası",
            unit="ədəd",
            warehouses=[{"warehouse": self.wh_repair, "reorder_level": "3"}],
            actor=self.fm,
        )
        self.sup_a = Party.objects.create(
            legal_name="OA Supplier A", party_type=PartyType.ORGANIZATION
        )
        PartyRole.objects.get_or_create(party=self.sup_a, role=PartyRoleCode.SUPPLIER)
        self.fm_client = Client()
        self.fm_client.force_login(self.fm)
        self.mgmt_client = Client()
        self.mgmt_client.force_login(self.mgmt)
        self.acct_client = Client()
        self.acct_client.force_login(self.acct)
        self.desk_client = Client()
        self.desk_client.force_login(self.desk)

    def _stock(self, sku, wh):
        row = Stock.objects.filter(sku=sku, warehouse=wh).first()
        return row.quantity if row else Decimal("0")

    def test_receive_split_issue_and_ap_payment_http(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="OA dörd məhsul qəbul",
            lines=[
                {"sku_id": self.sku_napkin.pk, "qty": "10"},
                {"sku_id": self.sku_cleaner.pk, "qty": "8"},
                {"sku_id": self.sku_glove.pk, "qty": "12"},
                {"sku_id": self.sku_brush.pk, "qty": "6"},
            ],
        )
        approve_pr_via_management(pr, actor=self.fm, mgmt=self.mgmt)
        lines = list(pr.lines.order_by("id"))
        napkin, cleaner, glove, brush = lines

        # Compliant RFQ → line quote → award → Management commitment → PO for A
        po = issue_priced_po(
            pr,
            supplier=self.sup_a,
            unit_price="4.80",
            line_unit_prices={
                napkin.pk: "4.80",
                cleaner.pk: "3.00",
                glove.pk: "2.00",
                brush.pk: "1.50",
            },
            actor=self.fm,
            mgmt=self.mgmt,
        )
        self.assertEqual(po.status, POStatus.SENT)
        # Zero stock before receive
        for sku in (self.sku_napkin, self.sku_cleaner, self.sku_glove, self.sku_brush):
            self.assertEqual(
                Stock.objects.filter(sku=sku).aggregate(s=Sum("quantity"))["s"]
                or Decimal("0"),
                Decimal("0"),
            )

        po_url = reverse("erp:procurement_po_detail", kwargs={"code": po.code})
        by_sku = {ln.sku_id: ln for ln in po.lines.select_related("sku")}
        pol_nap = by_sku[self.sku_napkin.pk]
        pol_cln = by_sku[self.sku_cleaner.pk]
        pol_glv = by_sku[self.sku_glove.pk]
        pol_brs = by_sku[self.sku_brush.pk]

        # Partial receives via PO detail HTTP
        self.fm_client.post(
            po_url,
            {
                "action": "receive_po",
                "warehouse_id": str(self.wh_clean.pk),
                "receive_mode": "partial",
                f"recv_qty_{pol_nap.pk}": "10",
                f"recv_qty_{pol_cln.pk}": "8",
                f"recv_qty_{pol_glv.pk}": "7",
                "submit_token": "recv-clean",
            },
        )
        self.fm_client.post(
            po_url,
            {
                "action": "receive_po",
                "warehouse_id": str(self.wh_repair.pk),
                "receive_mode": "partial",
                f"recv_qty_{pol_glv.pk}": "5",
                f"recv_qty_{pol_brs.pk}": "6",
                "submit_token": "recv-repair",
            },
        )
        self.assertEqual(self._stock(self.sku_napkin, self.wh_clean), Decimal("10"))
        self.assertEqual(self._stock(self.sku_cleaner, self.wh_clean), Decimal("8"))
        self.assertEqual(self._stock(self.sku_glove, self.wh_clean), Decimal("7"))
        self.assertEqual(self._stock(self.sku_glove, self.wh_repair), Decimal("5"))
        self.assertEqual(self._stock(self.sku_brush, self.wh_repair), Decimal("6"))
        # Repair receive must not change cleaning napkin
        self.assertEqual(self._stock(self.sku_napkin, self.wh_repair), Decimal("0"))

        prog = {r["line"].sku_id: r for r in ProcurementService.pr_qty_progress(pr)}
        self.assertEqual(prog[self.sku_napkin.pk]["received"], Decimal("10.000"))

        # Issue 2 napkins via WO → warehouse confirm (HTTP)
        wo = WorkOrder.objects.create(
            code="WO-OA-1",
            title="Salfet verilişi",
            status=WorkOrderStatus.OPEN,
            priority=WorkOrderPriority.NORMAL,
        )
        wo_url = reverse("erp:work_order_detail", kwargs={"code": wo.code})
        issue_post = self.fm_client.post(
            wo_url,
            {
                "action": "issue",
                "sku": str(self.sku_napkin.pk),
                "warehouse": str(self.wh_clean.pk),
                "quantity": "2",
            },
        )
        self.assertEqual(issue_post.status_code, 302)
        issue = WarehouseIssue.objects.filter(work_order=wo).latest("id")
        line = issue.lines.get()
        wh_page = self.fm_client.get(reverse("erp:warehouse"))
        self.assertContains(wh_page, "Açıq çıxış")
        confirm = self.fm_client.post(
            reverse("erp:warehouse"),
            {
                "action": "confirm_issue",
                "issue_id": str(issue.pk),
                f"issued_qty_{line.pk}": "2",
                f"unit_cost_{line.pk}": "0",
                "submit_token": "iss-1",
            },
        )
        self.assertEqual(confirm.status_code, 302)
        self.assertEqual(self._stock(self.sku_napkin, self.wh_clean), Decimal("8"))
        # Issue does not reduce PR received qty
        prog2 = {r["line"].sku_id: r for r in ProcurementService.pr_qty_progress(pr)}
        self.assertEqual(prog2[self.sku_napkin.pk]["received"], Decimal("10.000"))

        # --- Mühasib AP path (HTTP) ---
        create_page = self.acct_client.get(reverse("finance:payable_create"))
        self.assertEqual(create_page.status_code, 200)
        self.assertContains(create_page, po.code)
        create = self.acct_client.post(
            reverse("finance:payable_create"),
            {
                "supplier_party": str(self.sup_a.pk),
                "supplier_invoice_no": "OA-INV-1",
                "invoice_date": "2026-11-30",
                "currency": "AZN",
                "selected_po_line": [str(pol_nap.pk)],
                "row_po_line_id": [str(pol_nap.pk)],
                "qty_invoiced": ["10"],
                "unit_price": ["4.80"],
                "notes": "salfet",
            },
        )
        self.assertEqual(create.status_code, 302)
        inv = SupplierInvoice.objects.get(supplier_invoice_no="OA-INV-1")
        inv_url = reverse("finance:payable_detail", kwargs={"code": inv.code})
        self.acct_client.post(inv_url, {"action": "validate"})
        self.acct_client.post(inv_url, {"action": "recognize"})
        inv.refresh_from_db()
        bal_after_recognize = payable_balance(inv)
        self.assertEqual(bal_after_recognize, Decimal("48.00"))

        # New-rule commitment already granted payment authority — no second Management AR.
        before_ap = ApprovalRequest.objects.filter(
            workflow_code="finance.supplier_payment"
        ).count()
        detail = self.acct_client.get(inv_url)
        self.assertContains(detail, "Öhdəlik üzrə ödəniş qeyd et")
        self.acct_client.post(
            inv_url,
            {
                "action": "settle_under_commitment",
                "amount": "20.00",
                "paid_at": "2026-11-30",
                "reference": "OA-BANK-20",
                "method": "bank",
            },
        )
        inv.refresh_from_db()
        bal_after_settle = payable_balance(inv)
        self.assertEqual(bal_after_settle, Decimal("28.00"))
        self.assertEqual(
            ApprovalRequest.objects.filter(
                workflow_code="finance.supplier_payment"
            ).count(),
            before_ap,
        )

        from apps.billing.models import SupplierPayment

        pay = SupplierPayment.objects.get(reference="OA-BANK-20")
        posted_before = posted_ap_balance(inv)
        je_url = reverse("finance:journal_detail", kwargs={"code": pay.journal_entry.code})
        self.acct_client.post(je_url, {"action": "post_gl"})
        bal_after_je = payable_balance(inv)
        self.assertEqual(bal_after_je, Decimal("28.00"))  # ops not reduced again
        self.assertNotEqual(posted_ap_balance(inv), posted_before)

        # Snapshot for report
        self.balance_snapshots = {
            "after_recognize": bal_after_recognize,
            "after_mgmt_approve": bal_after_recognize,  # no second Management payment gate
            "after_settle": bal_after_settle,
            "after_je_post": bal_after_je,
        }
        self.assertEqual(
            self.balance_snapshots,
            {
                "after_recognize": Decimal("48.00"),
                "after_mgmt_approve": Decimal("48.00"),
                "after_settle": Decimal("28.00"),
                "after_je_post": Decimal("28.00"),
            },
        )

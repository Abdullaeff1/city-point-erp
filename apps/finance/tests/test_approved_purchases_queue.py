"""Təsdiqlənmiş alışlar — Management approval → Accountant work queue.

Fixture (acceptance scenario): supplier A 10 × 10 AZN, supplier B 5 × 10 AZN,
tax zero → one split Management commitment of 150 AZN.
"""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.test import Client, TestCase
from django.urls import reverse

from apps.accounting.models import JournalEntry
from apps.accounting.services import seed_minimal_coa
from apps.accounts.models import Role
from apps.billing.models import (
    SupplierInvoice,
    SupplierInvoiceStatus,
    SupplierPayment,
)
from apps.comms.models import Notification
from apps.core import events as bus
from apps.core.event_handlers import register_default_handlers
from apps.core.services import DomainError
from apps.finance.approved_purchases import (
    FOCUS_INVOICE,
    FOCUS_RECEIPT,
    STATUS_ALL,
    STATUS_DONE,
    STATUS_OPEN,
    build_purchases,
    filter_purchases,
    get_purchase,
    invoice_ready_purchase_count,
    notify_accountants_of_approved_commitment,
    open_purchase_count,
    queue_counts,
    receipt_wait_purchase_count,
)
from apps.finance.ap_services import SupplierInvoiceService
from apps.finance.dashboard import build_dashboard
from apps.parties.models import Party, PartyRole, PartyRoleCode
from apps.procurement.models import (
    POLine,
    PurchaseOrder,
    PurchaseRequest,
    RFQDispatchChannel,
)
from apps.procurement.services import WF_PROCUREMENT_COMMITMENT, ProcurementService
from apps.procurement.tests.support import approve_pr_via_management
from apps.rbac.services import grant_user_permission, seed_rbac_catalog
from apps.warehouse.models import SKU, Stock, Warehouse
from apps.workflows.models import ApprovalRequest, ApprovalStatus
from apps.workflows.services import ApprovalService

User = get_user_model()

NOTE_PREFIX = "finance.approved_purchase."


def _mk_user(username, role, **kw):
    return User.objects.create_user(
        username=username,
        email=f"{username}@test.az",
        password="x",
        role=role,
        is_staff=True,
        **kw,
    )


class ApprovedPurchasesBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        bus.clear_handlers()
        register_default_handlers()
        seed_minimal_coa()
        self.supply = _mk_user("apq-supply", Role.SERVICE_DESK)
        grant_user_permission(self.supply, "supply.head")
        self.mgmt = _mk_user("apq-mgmt", Role.MANAGEMENT)
        self.acct1 = _mk_user("apq-acct1", Role.ACCOUNTANT)
        self.acct2 = _mk_user("apq-acct2", Role.ACCOUNTANT)
        self.acct_off = _mk_user("apq-acct-off", Role.ACCOUNTANT, is_active=False)
        self.wh = Warehouse.objects.create(code="APQWH", name="APQ WH")
        self.sku_a = SKU.objects.create(code="APQ-A", name="Mal A", unit="pcs", reorder_level=1)
        self.sku_b = SKU.objects.create(code="APQ-B", name="Mal B", unit="pcs", reorder_level=1)
        for sku in (self.sku_a, self.sku_b):
            Stock.objects.create(sku=sku, warehouse=self.wh, quantity=Decimal("0"))
        self.sup_a = Party.objects.create(legal_name="APQ Təchizatçı A")
        self.sup_b = Party.objects.create(legal_name="APQ Təchizatçı B")
        for p in (self.sup_a, self.sup_b):
            PartyRole.objects.get_or_create(party=p, role=PartyRoleCode.SUPPLIER)
        self.client = Client()

    # --- fixture helpers ------------------------------------------------
    def _pr_with_awards(self, title="APQ alış"):
        pr = ProcurementService.create_manual_pr(
            actor=self.supply,
            title=title,
            lines=[
                {"sku_id": self.sku_a.pk, "description": "Mal A", "qty": "10", "unit": "pcs"},
                {"sku_id": self.sku_b.pk, "description": "Mal B", "qty": "5", "unit": "pcs"},
            ],
        )
        approve_pr_via_management(pr, actor=self.supply)
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.supply)
        line_a, line_b = list(pr.lines.order_by("id"))
        quotes = {}
        for sup, line, qty in ((self.sup_a, line_a, "10"), (self.sup_b, line_b, "5")):
            inv = ProcurementService.invite_supplier_to_rfq(
                rfq,
                supplier_party=sup,
                line_specs=[{"pr_line_id": line.pk}],
                actor=self.supply,
                dispatch_channel=RFQDispatchChannel.MANUAL,
                dispatch_ref=f"apq-{sup.pk}",
                mark_dispatched=True,
            )
            quotes[sup.pk] = ProcurementService.add_rfq_quote_lines(
                rfq,
                supplier_party=sup,
                actor=self.supply,
                invitation=inv,
                line_responses=[
                    {
                        "pr_line_id": line.pk,
                        "response_status": "quoted",
                        "unit_price": "10",
                        "qty": qty,
                        "vat_rate": "0",
                        "price_includes_vat": True,
                    }
                ],
            )
        ProcurementService.award_pr_lines(
            pr,
            [
                {
                    "pr_line_id": line_a.pk,
                    "quote_line_id": quotes[self.sup_a.pk].lines.get(pr_line=line_a).pk,
                },
                {
                    "pr_line_id": line_b.pk,
                    "quote_line_id": quotes[self.sup_b.pk].lines.get(pr_line=line_b).pk,
                },
            ],
            actor=self.supply,
        )
        outcomes = ProcurementService.create_pos_from_awards(pr, actor=self.supply)
        self.assertTrue(
            all(o.status == "awaiting_financial_approval" for o in outcomes), outcomes
        )
        return pr

    def _pending(self, pr):
        return ApprovalRequest.objects.get(
            workflow_code=WF_PROCUREMENT_COMMITMENT,
            status=ApprovalStatus.PENDING,
            entity_type=ContentType.objects.get_for_model(PurchaseRequest),
            entity_id=pr.pk,
        )

    def _approve(self, pr):
        req = self._pending(pr)
        ApprovalService.decide(req, approved=True, decided_by=self.mgmt, comment="ok")
        req.refresh_from_db()
        return req

    def _approved_purchase(self, **kw):
        pr = self._pr_with_awards(**kw)
        req = self._approve(pr)
        return pr, req

    def _issue_pos(self, pr):
        outcomes = ProcurementService.create_pos_from_awards(pr, actor=self.supply)
        self.assertTrue(all(o.status == "issued" for o in outcomes), outcomes)
        return (
            PurchaseOrder.objects.get(pr=pr, supplier_party=self.sup_a),
            PurchaseOrder.objects.get(pr=pr, supplier_party=self.sup_b),
        )

    def _receive(self, po, qty):
        line = po.lines.get()
        ProcurementService.receive_po(
            po,
            warehouse=self.wh,
            actor=self.supply,
            line_qtys={line.pk: str(qty)},
            receive_mode="partial",
        )

    def _draft(self, po, number, qty):
        line = po.lines.get()
        return SupplierInvoiceService.create_draft(
            supplier_party=po.supplier_party,
            supplier_invoice_no=number,
            lines=[
                {"po_line": line, "qty_invoiced": Decimal(str(qty)), "unit_price": Decimal("10.00")}
            ],
            actor=self.acct1,
        )

    def _counts(self):
        return {
            "po": PurchaseOrder.objects.count(),
            "inv": SupplierInvoice.objects.count(),
            "pay": SupplierPayment.objects.count(),
            "je": JournalEntry.objects.count(),
        }

    def _alloc(self, purchase, supplier):
        return next(a for a in purchase.allocations if a.supplier_id == supplier.pk)


class QueueAndNotificationTests(ApprovedPurchasesBase):
    def test_purchase_appears_before_any_po_with_both_allocations(self):
        pr, req = self._approved_purchase()
        before = self._counts()
        purchases = build_purchases()
        self.assertEqual(len(purchases), 1)
        p = purchases[0]
        self.assertEqual(p.code, pr.code)
        self.assertEqual(p.approved_total, Decimal("150.00"))
        self.assertEqual(p.approvers, [self.mgmt.display_name])
        self.assertEqual(len(p.allocations), 2)
        a, b = self._alloc(p, self.sup_a), self._alloc(p, self.sup_b)
        self.assertEqual((a.authorized, b.authorized), (Decimal("100.00"), Decimal("50.00")))
        for alloc in (a, b):
            self.assertFalse(alloc.has_po)
            self.assertEqual([x.key for x in alloc.actions], ["await_po"])
            self.assertFalse(alloc.actions[0].is_finance)
        # No liability: nothing recognized, nothing paid.
        self.assertEqual(p.recognized_total, Decimal("0"))
        self.assertEqual(p.open_payable_total, Decimal("0"))
        # Reading the queue created nothing.
        self.assertEqual(before, self._counts())
        self.assertEqual(self._counts()["po"], 0)
        self.assertEqual(self._counts()["inv"], 0)
        self.assertEqual(self._counts()["pay"], 0)

    def test_one_notification_per_eligible_accountant_links_to_purchase(self):
        pr, req = self._approved_purchase()
        notes = Notification.objects.filter(event_key__startswith=NOTE_PREFIX)
        self.assertEqual(notes.count(), 2)
        self.assertEqual(
            set(notes.values_list("user__username", flat=True)),
            {"apq-acct1", "apq-acct2"},
        )
        self.assertFalse(notes.filter(user=self.acct_off).exists())
        self.assertFalse(notes.filter(user__role=Role.MANAGEMENT).exists())
        self.client.force_login(self.acct1)
        home = self.client.get(reverse("finance:home"))
        self.assertEqual(home.status_code, 200)
        url = reverse("finance:approved_purchase_detail", kwargs={"code": pr.code})
        self.assertContains(home, url)
        page = self.client.get(reverse("finance:notifications"))
        self.assertContains(page, url)
        self.assertContains(page, pr.code)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_supply_notification_still_created(self):
        pr, req = self._approved_purchase()
        self.assertTrue(Notification.objects.filter(user=self.supply).exists())

    def test_notified_set_equals_existing_finance_access_rule(self):
        pr, req = self._approved_purchase()
        users = set(
            Notification.objects.filter(event_key__startswith=NOTE_PREFIX).values_list(
                "user__username", flat=True
            )
        )
        from apps.finance.approved_purchases import eligible_accountants
        from apps.rbac.services import user_has_permission

        expected = {
            u.username
            for u in User.objects.filter(is_active=True)
            if u.can_access_finance_portal() and user_has_permission(u, "finance.view")
        }
        self.assertEqual(users, expected)
        self.assertEqual(users, {u.username for u in eligible_accountants()})
        self.assertNotIn("apq-acct-off", users)

    def test_replay_and_retry_do_not_duplicate(self):
        pr, req = self._approved_purchase()
        self.assertEqual(
            Notification.objects.filter(event_key__startswith=NOTE_PREFIX).count(), 2
        )
        # same event key replay (bus) and a *new* key (DB-level unique) both stay at 2
        payload = {
            "approval_id": req.pk,
            "workflow_code": req.workflow_code,
            "status": "approved",
        }
        bus.emit(
            bus.APPROVAL_DECIDED,
            payload=payload,
            event_key=f"approval.decided.{req.pk}.approved.replay-1",
        )
        bus.emit(
            bus.APPROVAL_DECIDED,
            payload=payload,
            event_key=f"approval.decided.{req.pk}.approved.replay-2",
        )
        notify_accountants_of_approved_commitment(req.pk)
        self.assertEqual(
            Notification.objects.filter(event_key__startswith=NOTE_PREFIX).count(), 2
        )
        self.assertEqual(len(build_purchases()), 1)

    def test_rollback_leaves_no_queue_item_or_notification(self):
        pr = self._pr_with_awards()
        req = self._pending(pr)

        class _Boom(Exception):
            pass

        try:
            with transaction.atomic():
                ApprovalService.decide(req, approved=True, decided_by=self.mgmt, comment="x")
                self.assertEqual(
                    Notification.objects.filter(event_key__startswith=NOTE_PREFIX).count(), 2
                )
                raise _Boom()
        except _Boom:
            pass
        req.refresh_from_db()
        self.assertEqual(req.status, ApprovalStatus.PENDING)
        self.assertEqual(
            Notification.objects.filter(event_key__startswith=NOTE_PREFIX).count(), 0
        )
        self.assertEqual(build_purchases(), [])
        self.assertEqual(open_purchase_count(), 0)

    def test_pending_rejected_and_process_only_are_excluded(self):
        pr = self._pr_with_awards()  # pending commitment
        self.assertEqual(build_purchases(), [])
        req = self._pending(pr)
        ApprovalService.decide(req, approved=False, decided_by=self.mgmt, comment="no")
        self.assertEqual(build_purchases(), [])
        self.assertEqual(
            Notification.objects.filter(event_key__startswith=NOTE_PREFIX).count(), 0
        )
        # An approved *process-only* decision never enters the queue.
        pr2 = ProcurementService.create_manual_pr(
            actor=self.supply,
            title="process only",
            lines=[{"sku_id": self.sku_a.pk, "description": "Mal A", "qty": "1", "unit": "pcs"}],
        )
        proc = ApprovalService.request(
            workflow_code="procurement.pr",
            requested_by=self.supply,
            entity=pr2,
            payload={"pr_id": pr2.pk, "code": pr2.code, "decision_scope": "process_only"},
        )
        ApprovalService.decide(proc, approved=True, decided_by=self.mgmt, comment="ok")
        # A commitment approved without a verified monetary basis is also excluded.
        commit = ApprovalService.request(
            workflow_code=WF_PROCUREMENT_COMMITMENT,
            requested_by=self.supply,
            entity=pr2,
            payload={"pr_id": pr2.pk, "code": pr2.code, "amount": "50.00", "decision_scope": "process_only"},
        )
        ApprovalService.decide(commit, approved=True, decided_by=self.mgmt, comment="ok")
        self.assertEqual(build_purchases(), [])
        self.assertEqual(
            Notification.objects.filter(event_key__startswith=NOTE_PREFIX).count(), 0
        )

    def test_mark_read_keeps_purchase_findable(self):
        pr, req = self._approved_purchase()
        self.client.force_login(self.acct1)
        note = Notification.objects.get(user=self.acct1, event_key__startswith=NOTE_PREFIX)
        self.client.post(
            reverse("finance:notifications"), {"action": "mark_read", "id": note.pk}
        )
        note.refresh_from_db()
        self.assertTrue(note.is_read)
        # A different user's notification cannot be marked via this id.
        other = Notification.objects.get(user=self.acct2, event_key__startswith=NOTE_PREFIX)
        self.client.post(
            reverse("finance:notifications"), {"action": "mark_read", "id": other.pk}
        )
        other.refresh_from_db()
        self.assertFalse(other.is_read)
        # Deleting the notification entirely still leaves the purchase listed + findable.
        Notification.objects.filter(event_key__startswith=NOTE_PREFIX).delete()
        page = self.client.get(reverse("finance:approved_purchases"), {"q": pr.code})
        self.assertContains(page, pr.code)
        self.assertEqual(len(page.context["purchases"]), 1)


class LifecycleScenarioTests(ApprovedPurchasesBase):
    def test_full_150_azn_scenario(self):
        pr, req = self._approved_purchase()
        po_a, po_b = self._issue_pos(pr)
        # Historical-style: remove notifications; listing must not recreate them.
        Notification.objects.filter(event_key__startswith=NOTE_PREFIX).delete()
        p = get_purchase(pr.code)
        self.assertEqual(
            Notification.objects.filter(event_key__startswith=NOTE_PREFIX).count(), 0
        )
        a = self._alloc(p, self.sup_a)
        self.assertEqual([x.key for x in a.actions], ["await_receipt"])
        self.assertEqual(a.outstanding_qty, Decimal("10"))

        # Receive 6 of A's 10.
        self._receive(po_a, 6)
        p = get_purchase(pr.code)
        a = self._alloc(p, self.sup_a)
        self.assertEqual((a.ordered_qty, a.received_qty, a.outstanding_qty), (Decimal("10"), Decimal("6"), Decimal("4")))
        self.assertIn("enter_invoice", [x.key for x in a.actions])
        enter = next(x for x in a.actions if x.key == "enter_invoice")
        self.assertIn(f"supplier_party={self.sup_a.pk}", enter.url)
        self.assertIn(po_a.code, enter.url)

        # Invoice for 10 units → HOLD with a reason, no settlement.
        before_pay = SupplierPayment.objects.count()
        over = self._draft(po_a, "A-OVER-10", 10)
        held = SupplierInvoiceService.validate_and_match_or_hold(over, actor=self.acct1)
        self.assertEqual(held.status, SupplierInvoiceStatus.HOLD)
        self.assertTrue(held.hold_reason)
        with self.assertRaises(DomainError):
            SupplierInvoiceService.settle_under_commitment(
                held, amount=Decimal("10.00"), actor=self.acct1, reference="BANK-HOLD"
            )
        self.assertEqual(SupplierPayment.objects.count(), before_pay)
        a = self._alloc(get_purchase(pr.code), self.sup_a)
        self.assertEqual(a.recognized, Decimal("0"))
        self.assertIn("check_hold", [x.key for x in a.actions])
        self.assertNotIn("enter_invoice", [x.key for x in a.actions])

        # Resolve through the supported workflow: void, then a valid 6-unit invoice.
        SupplierInvoiceService.void_supplier_invoice(held, actor=self.acct1)
        good = self._draft(po_a, "A-OK-6", 6)
        matched = SupplierInvoiceService.validate_and_match_or_hold(good, actor=self.acct1)
        self.assertEqual(matched.status, SupplierInvoiceStatus.MATCHED)
        recognized = SupplierInvoiceService.recognize_payable(matched, actor=self.acct1)
        self.assertEqual(recognized.status, SupplierInvoiceStatus.RECOGNIZED)

        pay = SupplierInvoiceService.settle_under_commitment(
            recognized, amount=Decimal("40.00"), actor=self.acct1, reference="BANK-40"
        )
        self.assertEqual(pay.amount, Decimal("40.00"))

        # Retry of the same payment is rejected → still one payment.
        with self.assertRaises(DomainError):
            SupplierInvoiceService.settle_under_commitment(
                SupplierInvoice.objects.get(pk=recognized.pk),
                amount=Decimal("40.00"),
                actor=self.acct1,
                reference="BANK-40",
            )
        self.assertEqual(SupplierPayment.objects.filter(supplier_invoice=recognized).count(), 1)

        # Reconcile the three distinct amounts.
        p = get_purchase(pr.code)
        a, b = self._alloc(p, self.sup_a), self._alloc(p, self.sup_b)
        self.assertEqual(a.authorized, Decimal("100.00"))
        self.assertEqual(a.recognized, Decimal("60.00"))
        self.assertEqual(a.paid, Decimal("40.00"))
        self.assertEqual(a.open_payable, Decimal("20.00"))
        self.assertEqual(a.authority_available, Decimal("60.00"))
        self.assertEqual(a.outstanding_qty, Decimal("4"))
        self.assertEqual(b.authorized, Decimal("50.00"))
        self.assertEqual(b.recognized, Decimal("0"))
        self.assertEqual(b.open_payable, Decimal("0"))
        self.assertEqual(b.authority_available, Decimal("50.00"))
        self.assertEqual(b.outstanding_qty, Decimal("5"))
        self.assertIn("await_receipt", [x.key for x in b.actions])
        self.assertTrue(p.is_open)
        self.assertEqual(p.approved_total, Decimal("150.00"))
        self.assertEqual(p.recognized_total, Decimal("60.00"))
        self.assertEqual(p.open_payable_total, Decimal("20.00"))
        self.assertIn("pay", [x.key for x in a.actions])
        # Supply-owned actions show their owner.
        self.assertTrue(all(not x.is_finance for x in b.actions))

        # B's unused authority can never cover A's invoice (per-supplier ceilings).
        req.refresh_from_db()
        self.assertEqual(
            ProcurementService.remaining_payment_authority(
                req.payload, supplier_id=self.sup_a.pk
            ),
            Decimal("60.00"),
        )
        self.assertEqual(
            ProcurementService.remaining_payment_authority(
                req.payload, supplier_id=self.sup_b.pk
            ),
            Decimal("50.00"),
        )
        extra = self._draft(po_a, "A-EXTRA", 4)
        # 4 units not received yet → cannot be matched/recognized, so no settlement path.
        held2 = SupplierInvoiceService.validate_and_match_or_hold(extra, actor=self.acct1)
        self.assertEqual(held2.status, SupplierInvoiceStatus.HOLD)
        SupplierInvoiceService.void_supplier_invoice(held2, actor=self.acct1)

        # Dashboard count == filtered queue count; refresh does not change it.
        card = next(c for c in build_dashboard()["queue"] if c["key"] == "approved_purchases")
        self.assertEqual(card["count"], 1)
        self.assertEqual(
            card["count"], len(filter_purchases(build_purchases(), status=STATUS_OPEN))
        )

        # Pages (real Accountant session).
        self.client.force_login(self.acct1)
        listing = self.client.get(reverse("finance:approved_purchases"))
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.context["purchases"]), card["count"])
        detail = self.client.get(
            reverse("finance:approved_purchase_detail", kwargs={"code": pr.code})
        )
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Mal qəbulu gözlənilir")
        self.assertContains(detail, "Təchizat")
        # Same page twice (refresh) → identical result, still one payment.
        self.client.get(reverse("finance:approved_purchase_detail", kwargs={"code": pr.code}))
        self.assertEqual(SupplierPayment.objects.count(), 1)

        # Completed purchases are searchable under Tamamlanıb/Hamısı; open ≠ done here.
        self.assertEqual(queue_counts()[STATUS_OPEN], 1)
        self.assertEqual(queue_counts()[STATUS_DONE], 0)
        self.assertEqual(queue_counts()[STATUS_ALL], 1)

    def test_home_focus_filters_receipt_vs_invoice_ready(self):
        """Isolated: await receipt → eligible receipt → focus cards match lists."""
        pr, req = self._approved_purchase()
        po_a, po_b = self._issue_pos(pr)
        purchases = build_purchases()
        self.assertEqual(receipt_wait_purchase_count(purchases), 1)
        self.assertEqual(invoice_ready_purchase_count(purchases), 0)
        self.assertEqual(
            len(filter_purchases(purchases, status=STATUS_OPEN, focus=FOCUS_RECEIPT)),
            1,
        )

        self.client.force_login(self.acct1)
        wait_page = self.client.get(
            reverse("finance:approved_purchases"),
            {"status": "open", "focus": FOCUS_RECEIPT},
        )
        self.assertEqual(wait_page.status_code, 200)
        self.assertEqual(len(wait_page.context["purchases"]), 1)
        self.assertContains(wait_page, "Mal qəbulu gözlənilir")
        self.assertContains(wait_page, pr.code)
        home_wait = self.client.get(reverse("finance:home"))
        self.assertContains(home_wait, "Mal qəbulu gözlənilir")
        self.assertContains(home_wait, "Alışa bax")
        self.assertContains(
            home_wait,
            reverse("finance:approved_purchase_detail", kwargs={"code": pr.code}),
        )

        self._receive(po_a, 6)
        purchases = build_purchases()
        self.assertEqual(invoice_ready_purchase_count(purchases), 1)
        # Partial receive still has enter_invoice → not pure receipt-wait.
        self.assertEqual(receipt_wait_purchase_count(purchases), 0)

        dash = build_dashboard()
        mine = {c["key"]: c for c in dash["mine_queues"]}
        waiting = {c["key"]: c for c in dash["waiting_queues"]}
        self.assertEqual(mine["invoice_ready"]["count"], 1)
        self.assertEqual(waiting["receipt_wait"]["count"], 0)

        inv_page = self.client.get(
            reverse("finance:approved_purchases"),
            {"status": "open", "focus": FOCUS_INVOICE},
        )
        self.assertEqual(inv_page.status_code, 200)
        self.assertEqual(len(inv_page.context["purchases"]), 1)
        self.assertContains(inv_page, "Fakturanı daxil et")
        self.assertContains(inv_page, pr.code)

        home = self.client.get(reverse("finance:home"))
        self.assertContains(home, "Fakturanı daxil et")
        self.assertContains(home, pr.code)

        receipt_page = self.client.get(
            reverse("finance:approved_purchases"),
            {"status": "open", "focus": FOCUS_RECEIPT},
        )
        self.assertEqual(receipt_page.status_code, 200)
        self.assertEqual(len(receipt_page.context["purchases"]), 0)

    def test_purchase_detail_geri_preserves_invoice_focus_queue(self):
        """List → detail carries ``from`` so Geri returns to the filtered queue."""
        pr, _req = self._approved_purchase()
        po_a, _po_b = self._issue_pos(pr)
        self._receive(po_a, 6)
        self.client.force_login(self.acct1)
        listing = self.client.get(
            reverse("finance:approved_purchases"),
            {"status": "open", "focus": FOCUS_INVOICE},
        )
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.context["purchases"]), 1)
        detail_path = reverse(
            "finance:approved_purchase_detail", kwargs={"code": pr.code}
        )
        self.assertContains(listing, "from=")
        self.assertContains(listing, detail_path)
        origin = "/finance/approved-purchases/?status=open&focus=invoice"
        detail = self.client.get(detail_path, {"from": origin})
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.context["portal_back_fallback"], origin)
        # Direct detail link (no from) keeps the existing finance-home fallback.
        bare = self.client.get(detail_path)
        self.assertEqual(bare.status_code, 200)
        self.assertEqual(bare.context["portal_back_fallback"], reverse("finance:home"))

    def test_completed_purchase_is_searchable_not_in_open(self):
        pr, req = self._approved_purchase()
        po_a, po_b = self._issue_pos(pr)
        self._receive(po_a, 10)
        self._receive(po_b, 5)
        for po, no, qty in ((po_a, "A-FULL", 10), (po_b, "B-FULL", 5)):
            inv = self._draft(po, no, qty)
            inv = SupplierInvoiceService.validate_and_match_or_hold(inv, actor=self.acct1)
            inv = SupplierInvoiceService.recognize_payable(inv, actor=self.acct1)
            SupplierInvoiceService.settle_under_commitment(
                inv,
                amount=inv.gross_total if hasattr(inv, "gross_total") else Decimal(qty) * 10,
                actor=self.acct1,
                reference=f"BANK-{no}",
            )
        p = get_purchase(pr.code)
        self.assertFalse(p.is_open, [(a.supplier_name, [x.key for x in a.actions]) for a in p.allocations])
        self.assertEqual(open_purchase_count(), 0)
        self.assertEqual(len(filter_purchases(build_purchases(), status=STATUS_DONE)), 1)
        self.assertEqual(len(filter_purchases(build_purchases(), status=STATUS_OPEN)), 0)
        self.assertEqual(
            len(filter_purchases(build_purchases(), status=STATUS_ALL, q=po_a.code)), 1
        )
        self.client.force_login(self.acct1)
        res = self.client.get(
            reverse("finance:approved_purchases"), {"status": "done", "q": "APQ Təchizatçı A"}
        )
        self.assertContains(res, pr.code)

    def test_historical_issued_po_is_listed_without_notification_or_payment_change(self):
        pr, req = self._approved_purchase()
        po_a, po_b = self._issue_pos(pr)
        # Simulate a pre-feature commitment: no payment-authority flags, no notifications.
        payload = dict(req.payload)
        for key in ("grants_payment_authority", "payment_consumed", "consumed_po_id", "rule_version"):
            payload.pop(key, None)
        for sl in payload.get("suppliers") or []:
            sl.pop("payment_consumed", None)
            sl.pop("consumed_po_id", None)
        ApprovalRequest.objects.filter(pk=req.pk).update(payload=payload)
        Notification.objects.filter(event_key__startswith=NOTE_PREFIX).delete()
        before = self._counts()
        p = get_purchase(pr.code)
        self.assertIsNotNone(p)
        self.assertEqual(len(p.allocations), 2)
        for alloc in p.allocations:
            self.assertFalse(alloc.grants_payment_authority)
            self.assertTrue(alloc.has_po)
        self.assertEqual(before, self._counts())
        self.assertEqual(
            Notification.objects.filter(event_key__startswith=NOTE_PREFIX).count(), 0
        )


class PermissionTests(ApprovedPurchasesBase):
    def test_access_control(self):
        pr, req = self._approved_purchase()
        urls = [
            reverse("finance:approved_purchases"),
            reverse("finance:approved_purchase_detail", kwargs={"code": pr.code}),
            reverse("finance:notifications"),
        ]
        anon = Client()
        for url in urls:
            res = anon.get(url)
            self.assertEqual(res.status_code, 302, url)
            self.assertIn("login", res["Location"])
        for name, role in (
            ("apq-sales", Role.SALES),
            ("apq-resident", Role.RESIDENT_USER),
            ("apq-admin", Role.ADMIN),
        ):
            user = _mk_user(name, role)
            c = Client()
            c.force_login(user)
            for url in urls:
                res = c.get(url)
                self.assertIn(res.status_code, (302, 403), (name, url))
                self.assertNotContains(res, pr.code, status_code=res.status_code)
        for user in (self.supply, self.mgmt):
            c = Client()
            c.force_login(user)
            for url in urls:
                res = c.get(url)
                self.assertIn(res.status_code, (302, 403), (user.username, url))
        # Accountant sees everything; unknown / non-eligible PR is a 404, not a leak.
        self.client.force_login(self.acct1)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        pr2 = ProcurementService.create_manual_pr(
            actor=self.supply,
            title="not approved",
            lines=[{"sku_id": self.sku_a.pk, "description": "Mal A", "qty": "1", "unit": "pcs"}],
        )
        self.assertEqual(
            self.client.get(
                reverse("finance:approved_purchase_detail", kwargs={"code": pr2.code})
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                reverse("finance:approved_purchase_detail", kwargs={"code": "PR-NOPE"})
            ).status_code,
            404,
        )

    def test_notification_link_not_exposed_to_other_roles(self):
        from apps.comms.links import notification_target_url

        pr, req = self._approved_purchase()
        note = Notification.objects.get(user=self.acct1, event_key__startswith=NOTE_PREFIX)
        self.assertEqual(
            notification_target_url(note, None, self.acct1, "finance"),
            reverse("finance:approved_purchase_detail", kwargs={"code": pr.code}),
        )
        self.assertEqual(notification_target_url(note, None, self.supply, "erp"), "")
        self.assertEqual(notification_target_url(note, None, self.acct1, "erp"), "")


class FinanceTemplateUrlNamesTests(TestCase):
    """Regression: a finance template must never reference a URL name the URLconf lacks.

    A missing name makes every Finance page a 500 (NoReverseMatch), which is how a
    stale runtime URLconf plus newer templates locked the Accountant out of /finance/.
    """

    def test_every_finance_url_name_in_templates_reverses(self):
        import re
        from pathlib import Path

        from django.conf import settings
        from django.urls import get_resolver

        finance_resolver = get_resolver().namespace_dict["finance"][1]
        known = {
            name for name in finance_resolver.reverse_dict.keys() if isinstance(name, str)
        }
        pattern = re.compile(r"""\{%\s*url\s+['"](finance:[\w]+)['"]""")
        missing = []
        for path in Path(settings.BASE_DIR, "templates", "finance").rglob("*.html"):
            for name in pattern.findall(path.read_text(encoding="utf-8")):
                if name.split(":", 1)[1] not in known:
                    missing.append(f"{path.name}: {name}")
        self.assertEqual(missing, [])

    def test_accountant_dashboard_and_nav_pages_render(self):
        acct = _mk_user("apq-render", Role.ACCOUNTANT)
        self.client.force_login(acct)
        for name in ("finance:home", "finance:approved_purchases", "finance:notifications"):
            res = self.client.get(reverse(name))
            self.assertEqual(res.status_code, 200, name)
            self.assertContains(res, reverse("finance:approved_purchases"))

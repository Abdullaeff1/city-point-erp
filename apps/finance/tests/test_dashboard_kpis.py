from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.models import Role
from apps.billing.models import Invoice, InvoiceStatus
from apps.finance.dashboard import (
    build_dashboard,
    draft_invoices_qs,
    pending_payment_approvals_qs,
)
from apps.parties.models import Party, PartyType

User = get_user_model()


class DashboardKpiReconcileTests(TestCase):
    def setUp(self):
        self.accountant = User.objects.create_user(
            username="dash-acct",
            email="dash-acct@test.az",
            password="x",
            role=Role.ACCOUNTANT,
            is_staff=True,
        )
        self.party = Party.objects.create(
            legal_name="Dash Co", party_type=PartyType.ORGANIZATION
        )
        self.client = Client()

    def test_draft_card_matches_invoice_filter(self):
        Invoice.objects.create(
            code="INV-DASH-1", party=self.party, status=InvoiceStatus.DRAFT, total=10
        )
        Invoice.objects.create(
            code="INV-DASH-2", party=self.party, status=InvoiceStatus.ISSUED, total=20
        )
        dash = build_dashboard()
        draft_card = next(c for c in dash["queue"] if c["key"] == "draft")
        self.assertEqual(draft_card["count"], draft_invoices_qs().count())
        self.assertEqual(draft_card["count"], 1)
        self.client.force_login(self.accountant)
        home = self.client.get(reverse("finance:home"))
        self.assertEqual(home.status_code, 200)
        filtered = self.client.get(reverse("finance:invoices"), {"status": "draft"})
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.context["invoices"].count(), draft_card["count"])

    def test_pending_approvals_inspect_without_approve_for_accountant(self):
        self.assertEqual(pending_payment_approvals_qs().count(), 0)
        self.client.force_login(self.accountant)
        page = self.client.get(reverse("finance:payments"), {"pending": "1"})
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["pending_only"])
        self.assertFalse(page.context["can_approve"])
        self.assertContains(page, "təsdiq yalnız rəhbərlikdədir", status_code=200)

    def test_home_desk_labels_and_empty_work_list(self):
        self.client.force_login(self.accountant)
        home = self.client.get(reverse("finance:home"))
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "İndi mənim işim")
        self.assertContains(home, "Başqasının işi")
        self.assertContains(home, "Faktura gözlənilir")
        self.assertContains(home, "Mal qəbulu gözlənilir")
        self.assertContains(home, "Ödənişi qeyd et")
        self.assertContains(home, "Baş kitaba yaz")
        self.assertContains(home, "Rezident debitorları")
        self.assertContains(home, "Podratçı kreditorları")
        self.assertContains(home, "Faktura yarat")
        self.assertContains(home, reverse("finance:approved_purchases"))
        # No open purchase / hold / settle work → empty state.
        self.assertContains(home, "İndi diqqət tələb edən iş yoxdur.")
        dash = build_dashboard()
        mine = {c["key"]: c for c in dash["mine_queues"]}
        self.assertEqual(mine["invoice_ready"]["count"], 0)
        self.assertIn(f"focus=invoice", mine["invoice_ready"]["url"])
        waiting = {c["key"]: c for c in dash["waiting_queues"]}
        self.assertEqual(waiting["receipt_wait"]["count"], 0)
        self.assertIn("focus=receipt", waiting["receipt_wait"]["url"])

    def test_hold_queue_destination_matches_card(self):
        from apps.billing.models import SupplierInvoice, SupplierInvoiceStatus

        SupplierInvoice.objects.create(
            code="SIN-HOLD-1",
            supplier_party=self.party,
            supplier_invoice_no="H-1",
            status=SupplierInvoiceStatus.HOLD,
            hold_reason="qty",
        )
        dash = build_dashboard()
        hold_card = next(c for c in dash["mine_queues"] if c["key"] == "ap_hold")
        self.assertEqual(hold_card["count"], 1)
        self.assertEqual(hold_card["label"], "Gözləmədəki fakturalar")
        self.client.force_login(self.accountant)
        page = self.client.get(reverse("finance:payables"), {"status": "hold"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "SIN-HOLD-1")
        home = self.client.get(reverse("finance:home"))
        self.assertContains(home, "Uyğunsuzluğu yoxla")
        self.assertContains(home, reverse("finance:payable_detail", kwargs={"code": "SIN-HOLD-1"}))

    def test_home_opens_with_zero_wo_unbilled(self):
        """Accountant /finance/ must render when no unbilled WO charges exist."""
        from apps.billing.models import Charge, ChargeSource

        self.assertEqual(
            Charge.objects.filter(
                source=ChargeSource.WORK_ORDER, invoice__isnull=True
            ).count(),
            0,
        )
        self.client.force_login(self.accountant)
        home = self.client.get(reverse("finance:home"))
        self.assertEqual(home.status_code, 200)
        dash = build_dashboard()
        card = next(c for c in dash["mine_queues"] if c["key"] == "wo_unbilled")
        self.assertEqual(card["count"], 0)
        self.assertEqual(card["unit"], "qeyd")
        self.assertIn("focus=wo_unbilled", card["url"])
        self.assertContains(home, "Faktura gözləyən təmir haqları")

    def test_wo_unbilled_card_shows_one_and_filters_out_invoiced(self):
        """One unbilled WO charge → card count 1; focus list excludes invoiced."""
        from decimal import Decimal

        from apps.billing.models import Charge, ChargeSource

        unbilled = Charge.objects.create(
            party=self.party,
            source=ChargeSource.WORK_ORDER,
            description="WO unbilled dash",
            amount=Decimal("50.00"),
        )
        inv = Invoice.objects.create(
            code="INV-WO-BILL-1",
            party=self.party,
            status=InvoiceStatus.ISSUED,
            total=Decimal("75.00"),
        )
        invoiced = Charge.objects.create(
            party=self.party,
            source=ChargeSource.WORK_ORDER,
            description="WO already invoiced",
            amount=Decimal("75.00"),
            invoice=inv,
        )
        Charge.objects.create(
            party=self.party,
            source=ChargeSource.RENT,
            description="Rent not WO",
            amount=Decimal("10.00"),
        )

        dash = build_dashboard()
        card = next(c for c in dash["mine_queues"] if c["key"] == "wo_unbilled")
        self.assertEqual(card["count"], 1)
        self.assertEqual(card["unit"], "qeyd")
        self.assertIn("focus=wo_unbilled", card["url"])

        self.client.force_login(self.accountant)
        home = self.client.get(reverse("finance:home"))
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "Faktura gözləyən təmir haqları")

        focused = self.client.get(reverse("finance:charges"), {"focus": "wo_unbilled"})
        self.assertEqual(focused.status_code, 200)
        ids = {c.pk for c in focused.context["charges"]}
        self.assertIn(unbilled.pk, ids)
        self.assertNotIn(invoiced.pk, ids)
        self.assertEqual(len(ids), 1)

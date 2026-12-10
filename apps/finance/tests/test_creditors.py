from datetime import date, datetime
from decimal import Decimal
from threading import Barrier, Thread

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.accounting.services import seed_minimal_coa
from apps.audit.models import AuditLog
from apps.billing.models import (
    SupplierContract,
    SupplierInvoice,
    SupplierInvoiceStatus,
    SupplierPayment,
)
from apps.finance.ap_services import SupplierInvoiceService, supplier_invoice_gross
from apps.finance.creditors import (
    build_creditor_detail,
    build_creditor_register,
    confirm_official,
    source_amount_display,
)
from apps.parties.models import Party, PartyType
from apps.procurement.models import POLine, PurchaseOrder, POStatus

User = get_user_model()


def _mk_accountant(suffix="cred"):
    return User.objects.create_user(
        username=f"cred-acct-{suffix}",
        email=f"cred-acct-{suffix}@test.az",
        password="Pass12345!",
        role=Role.ACCOUNTANT,
        is_staff=True,
    )


class CreditorsRegisterTests(TestCase):
    def setUp(self):
        seed_minimal_coa()
        self.accountant = _mk_accountant("main")
        self.manager = User.objects.create_user(
            username="cred-mgr",
            email="cred-mgr@test.az",
            password="Pass12345!",
            role=Role.MANAGEMENT,
            is_staff=True,
        )
        self.supplier = Party.objects.create(
            legal_name="Kreditor Test MMC",
            party_type=PartyType.ORGANIZATION,
            tax_id="1234567891",
        )
        self.contract = SupplierContract.objects.create(
            supplier_party=self.supplier,
            code="MQ-1",
            title="Xidmət müqaviləsi",
            value=Decimal("5000.00"),
            work_label="Təmizlik",
            work_category="Xidmət",
        )
        self.po = PurchaseOrder.objects.create(
            code="PO-CRED-1",
            supplier_party=self.supplier,
            status=POStatus.SENT,
        )
        self.line = POLine.objects.create(
            po=self.po,
            description="Xidmət",
            qty=Decimal("100"),
            unit_price=Decimal("10.00"),
            received_qty=Decimal("100"),
        )
        self.period = "2026-03"
        self.period_day = date(2026, 3, 10)
        self.client = Client()

        self.inv100 = self._make_recognized(
            "INV-100", Decimal("100.00"), self.period_day
        )
        self.inv200 = self._make_recognized(
            "INV-200", Decimal("200.00"), self.period_day
        )
        # Two distinct payments (not one split transfer)
        SupplierPayment.objects.create(
            supplier_invoice=self.inv100,
            amount=Decimal("30.00"),
            currency="AZN",
            paid_at=self.period_day,
            method="bank",
            reference="TRX-CRED-30",
        )
        SupplierPayment.objects.create(
            supplier_invoice=self.inv200,
            amount=Decimal("60.00"),
            currency="AZN",
            paid_at=self.period_day,
            method="bank",
            reference="TRX-CRED-60",
        )
        confirm_official(self.inv100, actor=self.accountant)
        self.inv100.refresh_from_db()

    def _make_recognized(self, number: str, gross: Decimal, on: date):
        inv = SupplierInvoiceService.create_draft(
            supplier_party=self.supplier,
            supplier_invoice_no=number,
            invoice_date=on,
            lines=[
                {
                    "po_line": self.line,
                    "qty_invoiced": Decimal("1"),
                    "unit_price": gross,
                    "tax_rate": Decimal("0"),
                }
            ],
            actor=self.accountant,
            contract=self.contract,
            qaima_fields={
                "qaima_series": "AA",
                "qaima_number": number,
                "work_label": "Təmizlik" if number == "INV-100" else "Təmir",
                "work_category": "Xidmət",
                "source_gross": gross,
            },
        )
        matched = SupplierInvoiceService.validate_and_match_or_hold(
            inv, actor=self.accountant
        )
        return SupplierInvoiceService.recognize_payable(matched, actor=self.accountant)

    def test_faktiki_balances_two_payments(self):
        data = build_creditor_register(period=self.period, view="faktiki")
        self.assertEqual(data["row_count"], 1)
        row = data["rows"][0]
        self.assertEqual(row["opening"], Decimal("0.00"))
        self.assertEqual(row["period_charges"], Decimal("300.00"))
        self.assertEqual(row["period_payments"], Decimal("90.00"))
        self.assertEqual(row["closing"], Decimal("210.00"))
        self.assertEqual(row["official_count"], 1)
        self.assertEqual(row["total_count"], 2)
        self.assertEqual(row["official_label"], "1/2 rəsmi")
        self.assertEqual(row["contract_value_display"], "5000.00 AZN")
        self.assertEqual(row["work_display"], "Bir neçə")

    def test_resmi_only_confirmed_amounts(self):
        data = build_creditor_register(period=self.period, view="resmi")
        row = data["rows"][0]
        self.assertEqual(row["period_charges"], Decimal("100.00"))
        self.assertEqual(row["period_payments"], Decimal("30.00"))
        self.assertEqual(row["closing"], Decimal("70.00"))
        # Denominator stays total docs, not filter-scoped 1/1
        self.assertEqual(row["official_label"], "1/2 rəsmi")
        detail = build_creditor_detail(
            self.supplier, period=self.period, view="resmi"
        )
        self.assertEqual(len(detail["qaimeler"]), 1)
        self.assertTrue(detail["qaimeler"][0]["is_official"])

    def test_repeat_confirm_idempotent(self):
        pay_n = SupplierPayment.objects.count()
        from apps.accounting.models import JournalEntry

        je_n = JournalEntry.objects.count()
        audit_n = AuditLog.objects.filter(
            action="finance.supplier_invoice.official_confirmed"
        ).count()
        inv, created = confirm_official(self.inv100, actor=self.accountant)
        self.assertFalse(created)
        self.assertEqual(SupplierPayment.objects.count(), pay_n)
        self.assertEqual(JournalEntry.objects.count(), je_n)
        self.assertEqual(
            AuditLog.objects.filter(
                action="finance.supplier_invoice.official_confirmed"
            ).count(),
            audit_n,
        )
        data = build_creditor_register(period=self.period, view="faktiki")
        self.assertEqual(data["rows"][0]["closing"], Decimal("210.00"))

    def test_next_period_opening(self):
        nxt = build_creditor_register(period="2026-04", view="faktiki")
        self.assertEqual(nxt["rows"][0]["opening"], Decimal("210.00"))
        self.assertEqual(nxt["rows"][0]["period_charges"], Decimal("0.00"))
        self.assertEqual(nxt["rows"][0]["period_payments"], Decimal("0.00"))
        self.assertEqual(nxt["rows"][0]["closing"], Decimal("210.00"))
        nxt_r = build_creditor_register(period="2026-04", view="resmi")
        self.assertEqual(nxt_r["rows"][0]["opening"], Decimal("70.00"))

    def test_draft_visible_no_balance(self):
        draft = SupplierInvoiceService.create_draft(
            supplier_party=self.supplier,
            supplier_invoice_no="DRAFT-1",
            invoice_date=self.period_day,
            lines=[
                {
                    "po_line": self.line,
                    "qty_invoiced": Decimal("1"),
                    "unit_price": Decimal("50"),
                }
            ],
            actor=self.accountant,
        )
        data = build_creditor_register(period=self.period, view="faktiki")
        row = data["rows"][0]
        self.assertEqual(row["total_count"], 3)
        self.assertEqual(row["period_charges"], Decimal("300.00"))
        detail = build_creditor_detail(
            self.supplier, period=self.period, view="faktiki"
        )
        codes = {q["code"] for q in detail["qaimeler"]}
        self.assertIn(draft.code, codes)

    def test_prior_period_invoice_paid_this_month(self):
        old = self._make_recognized(
            "INV-OLD", Decimal("40.00"), date(2026, 2, 15)
        )
        SupplierPayment.objects.create(
            supplier_invoice=old,
            amount=Decimal("40.00"),
            currency="AZN",
            paid_at=self.period_day,
            method="bank",
            reference="TRX-PRIOR-40",
        )
        data = build_creditor_register(period=self.period, view="faktiki")
        row = data["rows"][0]
        self.assertEqual(row["opening"], Decimal("40.00"))
        self.assertEqual(row["period_charges"], Decimal("300.00"))
        self.assertEqual(row["period_payments"], Decimal("130.00"))
        self.assertEqual(row["closing"], Decimal("210.00"))
        prior = [
            p
            for p in row["period_payment_details"]
            if p["invoice_code"] == old.code
        ]
        self.assertEqual(len(prior), 1)
        self.assertTrue(prior[0]["prior_period_invoice"])

    def test_source_precision_and_missing_vs_zero(self):
        inv = SupplierInvoiceService.create_draft(
            supplier_party=self.supplier,
            supplier_invoice_no="PREC-1",
            lines=[
                {
                    "po_line": self.line,
                    "qty_invoiced": Decimal("1"),
                    "unit_price": Decimal("3"),
                }
            ],
            actor=self.accountant,
            qaima_fields={
                "source_net": Decimal("2.5424"),
                "source_vat": Decimal("0.4576"),
                "source_gross": Decimal("3.0000"),
                "qaima_number": "00042",
                "advance_series": "",
                "advance_number": "",
            },
        )
        inv.refresh_from_db()
        self.assertEqual(inv.source_net, Decimal("2.5424"))
        self.assertEqual(inv.source_vat, Decimal("0.4576"))
        self.assertEqual(inv.source_gross, Decimal("3.0000"))
        self.assertEqual(inv.source_net + inv.source_vat, inv.source_gross)
        self.assertEqual(inv.qaima_number, "00042")
        self.assertEqual(source_amount_display(None), "Göstərilməyib")
        self.assertEqual(source_amount_display(Decimal("0")), "0.0000")
        # Discrepancy vs AP line gross (3.00)
        matched = SupplierInvoiceService.validate_and_match_or_hold(
            inv, actor=self.accountant
        )
        recognized = SupplierInvoiceService.recognize_payable(
            matched, actor=self.accountant
        )
        # source_gross 3.0000 equals AP 3.00 — no discrepancy after quantize
        from apps.finance.creditors import source_vs_ap_discrepancy

        recognized.source_gross = Decimal("3.1000")
        recognized.save(update_fields=["source_gross"])
        disc = source_vs_ap_discrepancy(recognized)
        self.assertIsNotNone(disc)
        self.assertEqual(disc["ap_gross"], Decimal("3.00"))

    def test_void_after_period_keeps_prior_closing(self):
        # Closing March = 210. Void one unpaid remainder in April must not erase March.
        # inv200 still has 140 open; voiding recognized+paid is blocked — void a new March doc in April
        extra = self._make_recognized(
            "INV-VOID-LATER", Decimal("25.00"), self.period_day
        )
        mar = build_creditor_register(period=self.period, view="faktiki")
        closing_mar = mar["rows"][0]["closing"]
        self.assertEqual(closing_mar, Decimal("235.00"))
        SupplierInvoiceService.void_supplier_invoice(extra, actor=self.accountant)
        extra.voided_at = timezone.make_aware(datetime(2026, 4, 10, 12))
        extra.save(update_fields=["voided_at"])
        mar_after = build_creditor_register(period=self.period, view="faktiki")
        self.assertEqual(mar_after["rows"][0]["closing"], Decimal("235.00"))
        april = build_creditor_register(period="2026-04")["rows"][0]
        self.assertEqual(april["opening"], Decimal("235.00"))
        self.assertEqual(april["period_charges"], Decimal("-25.00"))
        self.assertEqual(april["closing"], Decimal("210.00"))

        # Move the two active invoices to another supplier, leaving only the historical one.
        other = Party.objects.create(legal_name="Other supplier")
        SupplierInvoice.objects.filter(pk__in=[self.inv100.pk, self.inv200.pk]).update(supplier_party=other)
        detail = build_creditor_detail(self.supplier, period="2026-03")
        self.assertEqual(detail["row"]["closing"], Decimal("25.00"))
        self.assertEqual([q["code"] for q in detail["qaimeler"]], [extra.code])
        self.assertTrue(detail["qaimeler"][0]["affects_balance"])
        self.assertTrue(any(row["party_id"] == self.supplier.pk for row in detail["rows"]))

    def test_source_status_tesdiqlendi_does_not_set_official(self):
        inv = SupplierInvoiceService.create_draft(
            supplier_party=self.supplier,
            supplier_invoice_no="SRC-ST",
            lines=[
                {
                    "po_line": self.line,
                    "qty_invoiced": Decimal("1"),
                    "unit_price": Decimal("1"),
                }
            ],
            actor=self.accountant,
            qaima_fields={"source_status": "Təsdiqləndi"},
        )
        self.assertEqual(inv.source_status, "Təsdiqləndi")
        self.assertFalse(inv.is_official)

    def test_manual_entry_roundtrip_http(self):
        self.client.force_login(self.accountant)
        # Create via service then save_qaima_source via detail POST
        inv = SupplierInvoiceService.create_draft(
            supplier_party=self.supplier,
            supplier_invoice_no="HTTP-1",
            lines=[
                {
                    "po_line": self.line,
                    "qty_invoiced": Decimal("1"),
                    "unit_price": Decimal("10"),
                }
            ],
            actor=self.accountant,
        )
        resp = self.client.post(
            reverse("finance:payable_detail", kwargs={"code": inv.code}),
            {
                "action": "save_qaima_source",
                "qaima_series": "BB",
                "qaima_number": "0007",
                "source_net": "2.5424",
                "source_vat": "0.4576",
                "source_gross": "3.0000",
                "source_status": "Təsdiqləndi",
                "work_label": "İş A",
                "work_category": "Kat A",
                "main_note": "əsas",
                "extra_note": "",
                "advance_series": "",
                "advance_number": "",
                "contract_id": str(self.contract.pk),
            },
        )
        self.assertEqual(resp.status_code, 302)
        inv.refresh_from_db()
        self.assertEqual(inv.qaima_number, "0007")
        self.assertEqual(inv.source_net, Decimal("2.5424"))
        self.assertEqual(inv.source_gross, Decimal("3.0000"))
        page = self.client.get(
            reverse("finance:payable_detail", kwargs={"code": inv.code})
        )
        self.assertContains(page, "0007")
        self.assertContains(page, "2.5424")

    def test_recognized_source_locked(self):
        self.client.force_login(self.accountant)
        resp = self.client.post(
            reverse("finance:payable_detail", kwargs={"code": self.inv100.code}),
            {
                "action": "save_qaima_source",
                "qaima_number": "HACK",
                "source_gross": "1",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.inv100.refresh_from_db()
        self.assertNotEqual(self.inv100.qaima_number, "HACK")

    def test_sidebar_and_acl(self):
        self.client.force_login(self.accountant)
        home = self.client.get(reverse("finance:home"))
        self.assertContains(home, reverse("finance:creditors"))
        self.assertContains(home, "Kreditorlar")
        page = self.client.get(
            reverse("finance:creditors"), {"period": self.period, "view": "faktiki"}
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Kreditor Test MMC")
        self.assertContains(page, "210")
        # Manager denied
        self.client.force_login(self.manager)
        denied = self.client.get(reverse("finance:creditors"))
        self.assertEqual(denied.status_code, 302)
        # Confirm requires mutate (manager cannot)
        post = self.client.post(
            reverse(
                "finance:creditor_official_confirm",
                kwargs={"code": self.inv200.code},
            )
        )
        self.assertEqual(post.status_code, 302)
        self.inv200.refresh_from_db()
        self.assertFalse(self.inv200.is_official)

    def test_confirm_post_accountant(self):
        self.client.force_login(self.accountant)
        resp = self.client.post(
            reverse(
                "finance:creditor_official_confirm",
                kwargs={"code": self.inv200.code},
            ),
            {
                "next": reverse(
                    "finance:creditor_detail", kwargs={"party_id": self.supplier.pk}
                )
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.inv200.refresh_from_db()
        self.assertTrue(self.inv200.is_official)


class CreditorsConcurrentConfirmTests(TransactionTestCase):
    def setUp(self):
        seed_minimal_coa()
        self.accountant = _mk_accountant("conc")
        self.supplier = Party.objects.create(
            legal_name="Concurrent Creditor",
            party_type=PartyType.ORGANIZATION,
        )
        self.po = PurchaseOrder.objects.create(
            code="PO-CONC-1",
            supplier_party=self.supplier,
            status=POStatus.SENT,
        )
        self.line = POLine.objects.create(
            po=self.po,
            description="Item",
            qty=Decimal("10"),
            unit_price=Decimal("1"),
            received_qty=Decimal("10"),
        )
        inv = SupplierInvoiceService.create_draft(
            supplier_party=self.supplier,
            supplier_invoice_no="CONC-1",
            lines=[
                {
                    "po_line": self.line,
                    "qty_invoiced": Decimal("1"),
                    "unit_price": Decimal("10"),
                }
            ],
            actor=self.accountant,
        )
        matched = SupplierInvoiceService.validate_and_match_or_hold(
            inv, actor=self.accountant
        )
        self.inv = SupplierInvoiceService.recognize_payable(
            matched, actor=self.accountant
        )

    def test_concurrent_confirm_one_audit(self):
        barrier = Barrier(2)
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                confirm_official(self.inv, actor=self.accountant)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t1 = Thread(target=worker)
        t2 = Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        self.assertEqual(errors, [])
        self.inv.refresh_from_db()
        self.assertTrue(self.inv.is_official)
        self.assertEqual(
            AuditLog.objects.filter(
                action="finance.supplier_invoice.official_confirmed",
                entity_id=self.inv.pk,
            ).count(),
            1,
        )

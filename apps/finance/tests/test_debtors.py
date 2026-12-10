"""Debitorlar reyestrı + 214/217 subhesab acceptance testləri (test DB)."""

from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.accounting.models import Account, AccountLifecycle, AccountingPeriod
from apps.accounting.services import AccountingService, seed_minimal_coa, trial_balance
from apps.billing.models import (
    Charge,
    ChargeSource,
    Invoice,
    InvoiceLine,
    InvoiceStatus,
    Payment,
)
from apps.billing.services import void_invoice
from apps.core.services import DomainError
from apps.finance.debtors import build_debtors_register
from apps.finance.subaccounts import (
    SubaccountService,
    account_code_as_of,
    ensure_ar_parent_accounts,
)
from apps.leases.models import Lease, LeaseStatus
from apps.parties.models import Party
from apps.property.models import Building, Floor, Space
from apps.residents.models import ResidentCompany
from apps.workflows.models import ApprovalStatus

User = get_user_model()


def _mk_user(suffix, role):
    return User.objects.create_user(
        username=f"deb-{suffix}",
        email=f"deb-{suffix}@test.az",
        password="Pass12345!",
        role=role,
        is_staff=True,
    )


def _issued_invoice(
    *,
    party,
    lease,
    code,
    issue_date,
    lines,
    status=InvoiceStatus.ISSUED,
):
    """lines: list of (source, description, amount)."""
    total = sum((amt for _, _, amt in lines), Decimal("0"))
    inv = Invoice.objects.create(
        code=code,
        party=party,
        lease=lease,
        status=status,
        issue_date=issue_date,
        due_date=issue_date + timedelta(days=10),
        currency="AZN",
        total=total,
    )
    for source, desc, amt in lines:
        ch = Charge.objects.create(
            party=party,
            lease=lease,
            source=source,
            description=desc,
            amount=amt,
            currency="AZN",
            invoice=inv,
            period_start=issue_date.replace(day=1),
            period_end=issue_date,
        )
        InvoiceLine.objects.create(
            invoice=inv, charge=ch, description=desc, amount=amt
        )
    return inv


class DebtorsRegisterTests(TestCase):
    def setUp(self):
        seed_minimal_coa()
        self.accountant = _mk_user("acct", Role.ACCOUNTANT)
        self.client = Client()
        building = Building.objects.create(code="DB-B1", name="DB-B1")
        floor = Floor.objects.create(building=building, code="DB-F1", name="Mərtəbə 3")
        self.space = Space.objects.create(
            code="DB-S1",
            name="Ofis",
            floor=floor,
            area_m2=Decimal("100"),
            rentable_area_m2=Decimal("100"),
        )
        self.company = ResidentCompany.objects.create(
            name="Debitor Test MMC",
            slug="debitor-test-mmc",
            voen="1901234561",
            is_internal=False,
        )
        self.party = Party.objects.create(
            legal_name=self.company.name,
            tax_id=self.company.voen,
            legacy_resident_company=self.company,
        )
        self.lease = Lease.objects.create(
            code="LS-DEB-1",
            party=self.party,
            space=self.space,
            status=LeaseStatus.ACTIVE,
            start_date=date(2026, 1, 15),
            end_date=date(2026, 12, 31),
            rent_rate_per_m2=Decimal("20"),
            rent=Decimal("2000"),
            deposit=Decimal("4000"),
            service_rate_per_m2=Decimal("5"),
            service_charge=Decimal("500"),
            currency="AZN",
        )

    def test_grouped_headers_and_meanings_on_page(self):
        self.client.force_login(self.accountant)
        resp = self.client.get(reverse("finance:debtors"), {"period": "2026-03"})
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn("İcarədar", body)
        self.assertIn("Müqavilə", body)
        self.assertIn("Dövrün əvvəli", body)
        self.assertIn("İcarə başlanğıcı", body)
        self.assertIn("AZN/m²/ay", body)
        self.assertIn("Aylıq net icarə", body)
        self.assertIn("15.01.2026", body)
        self.assertIn("Debitorlar", body)
        home = self.client.get(reverse("finance:home"))
        self.assertContains(home, reverse("finance:debtors"))

    def test_genuine_zero_vs_missing(self):
        missing_co = ResidentCompany.objects.create(
            name="Boş Qiymət MMC",
            slug="bos-qiymet-deb",
            voen="1909999991",
            is_internal=False,
        )
        missing_party = Party.objects.create(
            legal_name=missing_co.name,
            tax_id=missing_co.voen,
            legacy_resident_company=missing_co,
        )
        Lease.objects.create(
            code="LS-DEB-MISS",
            party=missing_party,
            space=self.space,
            status=LeaseStatus.ACTIVE,
            start_date=date(2026, 2, 1),
            end_date=date(2026, 12, 31),
            rent_rate_per_m2=Decimal("0"),
            rent=Decimal("0"),
            currency="AZN",
        )
        data = build_debtors_register(period="2026-03")
        row = next(r for r in data["rows"] if r["name"] == missing_co.name)
        self.assertTrue(row["leases"][0]["qiymet"]["missing"])
        self.assertEqual(row["leases"][0]["qiymet"]["display"], "Göstərilməyib")
        main = next(r for r in data["rows"] if r["name"] == self.company.name)
        self.assertFalse(main["leases"][0]["qiymet"]["missing"])
        self.assertEqual(main["opening_rent"], Decimal("0.00"))

    def test_mixed_rent_service_charge_attribution_and_unresolved_receipt(self):
        inv = _issued_invoice(
            party=self.party,
            lease=self.lease,
            code="INV-MIX-1",
            issue_date=date(2026, 3, 5),
            lines=[
                (ChargeSource.RENT, "İcarə Mart", Decimal("2000.00")),
                (ChargeSource.SERVICE_CHARGE, "Xidmət Mart", Decimal("500.00")),
            ],
        )
        Payment.objects.create(
            invoice=inv,
            party=self.party,
            amount=Decimal("2500.00"),
            paid_at=date(2026, 3, 20),
            method="bank",
            reference="MIX-PAY",
        )
        data = build_debtors_register(period="2026-03")
        self.assertTrue(data["service_charge_excluded"])
        row = next(r for r in data["rows"] if r["name"] == self.company.name)
        self.assertEqual(row["charge_rent"], Decimal("2000.00"))
        self.assertEqual(row["charge_deposit"], Decimal("0.00"))
        self.assertEqual(row["receipt_rent"], Decimal("0.00"))
        self.assertEqual(len(row["unresolved"]), 1)
        self.assertEqual(row["unresolved"][0]["amount"], Decimal("2500.00"))
        self.assertEqual(row["unresolved"][0]["invoice_code"], "INV-MIX-1")
        self.assertEqual(row["closing_rent"], Decimal("2000.00"))

    def test_rent_or_deposit_with_parking_payment_remains_unallocated(self):
        for source in (ChargeSource.RENT, ChargeSource.DEPOSIT):
            invoice = _issued_invoice(
                party=self.party, lease=self.lease, code=f"MIX-{source}",
                issue_date=date(2026, 3, 1),
                lines=[(source, source, Decimal("100")), (ChargeSource.PARKING, "Parking", Decimal("50"))],
            )
            Payment.objects.create(invoice=invoice, party=self.party, amount=150, paid_at=date(2026, 3, 5))
        row = next(r for r in build_debtors_register(period="2026-03")["rows"] if r["company"] == self.company)
        self.assertEqual(row["receipt_rent"], 0)
        self.assertEqual(row["receipt_deposit"], 0)
        self.assertEqual(sum(item["amount"] for item in row["unresolved"]), 300)

    def test_fully_paid_invoice_keeps_charge_and_receipt(self):
        inv = _issued_invoice(
            party=self.party,
            lease=self.lease,
            code="INV-PAID-1",
            issue_date=date(2026, 3, 1),
            lines=[(ChargeSource.RENT, "İcarə", Decimal("1000.00"))],
            status=InvoiceStatus.PAID,
        )
        Payment.objects.create(
            invoice=inv,
            party=self.party,
            amount=Decimal("1000.00"),
            paid_at=date(2026, 3, 15),
            method="bank",
        )
        data = build_debtors_register(period="2026-03")
        row = next(r for r in data["rows"] if r["name"] == self.company.name)
        self.assertEqual(row["charge_rent"], Decimal("1000.00"))
        self.assertEqual(row["receipt_rent"], Decimal("1000.00"))
        self.assertEqual(row["closing_rent"], Decimal("0.00"))

    def test_ended_lease_with_later_receipt(self):
        ended = Lease.objects.create(
            code="LS-ENDED",
            party=self.party,
            space=self.space,
            status=LeaseStatus.TERMINATED,
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            rent_rate_per_m2=Decimal("15"),
            rent=Decimal("1500"),
            deposit=Decimal("3000"),
            currency="AZN",
        )
        inv = _issued_invoice(
            party=self.party,
            lease=ended,
            code="INV-END-1",
            issue_date=date(2025, 11, 1),
            lines=[(ChargeSource.RENT, "Köhnə icarə", Decimal("1500.00"))],
        )
        Payment.objects.create(
            invoice=inv,
            party=self.party,
            amount=Decimal("1500.00"),
            paid_at=date(2026, 3, 10),
            method="bank",
        )
        data = build_debtors_register(period="2026-03")
        row = next(r for r in data["rows"] if r["name"] == self.company.name)
        codes = [lr["code"] for lr in row["leases"]]
        self.assertIn("LS-ENDED", codes)
        self.assertEqual(row["opening_rent"], Decimal("1500.00"))
        self.assertEqual(row["receipt_rent"], Decimal("1500.00"))
        self.assertEqual(row["closing_rent"], Decimal("0.00"))

    def test_void_after_period_keeps_earlier_month_charge(self):
        inv = _issued_invoice(
            party=self.party,
            lease=self.lease,
            code="INV-VOID-1",
            issue_date=date(2026, 2, 10),
            lines=[(ChargeSource.RENT, "Fevral", Decimal("800.00"))],
        )
        feb = build_debtors_register(period="2026-02")
        row_feb = next(r for r in feb["rows"] if r["name"] == self.company.name)
        self.assertEqual(row_feb["charge_rent"], Decimal("800.00"))

        # Void in March — February still shows the charge
        void_invoice(inv, actor=self.accountant)
        inv.refresh_from_db()
        self.assertIsNotNone(inv.voided_at)
        # Force voided_at into March
        inv.voided_at = timezone.make_aware(datetime(2026, 3, 5, 12, 0, 0))
        inv.save(update_fields=["voided_at"])

        feb2 = build_debtors_register(period="2026-02")
        row_feb2 = next(r for r in feb2["rows"] if r["name"] == self.company.name)
        self.assertEqual(row_feb2["charge_rent"], Decimal("800.00"))

        mar = build_debtors_register(period="2026-03")
        row_mar = next(r for r in mar["rows"] if r["name"] == self.company.name)
        self.assertEqual(row_mar["opening_rent"], Decimal("800.00"))
        self.assertEqual(row_mar["charge_rent"], Decimal("-800.00"))
        self.assertEqual(row_mar["closing_rent"], 0)

    def test_voided_draft_with_issue_date_never_creates_historical_debt(self):
        inv = _issued_invoice(
            party=self.party, lease=self.lease, code="VOID-DRAFT", issue_date=date(2026, 2, 8),
            lines=[(ChargeSource.RENT, "İcarə", Decimal("800"))], status=InvoiceStatus.DRAFT,
        )
        void_invoice(inv, actor=self.accountant)
        Invoice.objects.filter(pk=inv.pk).update(voided_at=timezone.make_aware(datetime(2026, 3, 4)))
        for period in ("2026-02", "2026-03"):
            row = next(r for r in build_debtors_register(period=period)["rows"] if r["company"] == self.company)
            self.assertEqual((row["opening_rent"], row["charge_rent"], row["closing_rent"]), (0, 0, 0))

    def test_deposit_agreed_invoiced_received_distinct(self):
        inv = _issued_invoice(
            party=self.party,
            lease=self.lease,
            code="INV-DEP-1",
            issue_date=date(2026, 3, 1),
            lines=[(ChargeSource.DEPOSIT, "Depozit", Decimal("4000.00"))],
        )
        Payment.objects.create(
            invoice=inv,
            party=self.party,
            amount=Decimal("2000.00"),
            paid_at=date(2026, 3, 12),
            method="bank",
        )
        data = build_debtors_register(period="2026-03")
        row = next(r for r in data["rows"] if r["name"] == self.company.name)
        self.assertEqual(row["deposit_agreed"]["amount"], Decimal("4000.00"))
        self.assertEqual(row["deposit_invoiced"], Decimal("4000.00"))
        self.assertEqual(row["deposit_received"], Decimal("2000.00"))
        self.assertEqual(row["charge_deposit"], Decimal("4000.00"))
        self.assertEqual(row["receipt_deposit"], Decimal("2000.00"))


class SubaccountWorkflowTests(TestCase):
    def setUp(self):
        seed_minimal_coa()
        ensure_ar_parent_accounts()
        self.accountant = _mk_user("sub-acct", Role.ACCOUNTANT)
        self.manager = _mk_user("sub-mgr", Role.MANAGEMENT)
        self.client = Client()

    def test_get_does_not_create_parents_when_missing(self):
        Account.objects.filter(code__in=("214", "217")).delete()
        before = Account.objects.filter(code__in=("214", "217")).count()
        self.assertEqual(before, 0)
        self.client.force_login(self.accountant)
        resp = self.client.get(reverse("finance:accounts"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Account.objects.filter(code__in=("214", "217")).count(), 0)
        self.assertContains(resp, "Valideyn hesablar çatışmır")

    def test_setup_creates_parents_preserves_existing(self):
        Account.objects.filter(code="217").delete()
        existing = Account.objects.get(code="214")
        existing.name = "Mövcud fərqli ad"
        existing.is_active = False
        existing._allow_code_change = True
        existing.save()
        result = ensure_ar_parent_accounts(actor=self.accountant)
        self.assertIn("217", result["created"])
        self.assertTrue(any(c["code"] == "214" for c in result["conflicts"]))
        existing.refresh_from_db()
        self.assertEqual(existing.name, "Mövcud fərqli ad")
        self.assertFalse(existing.is_active)

    def test_draft_activate_renumber_reject_and_approve(self):
        draft = SubaccountService.create_draft(
            parent_code="214",
            code="214.1",
            name="Yerli icarə",
            actor=self.accountant,
        )
        self.assertEqual(draft.lifecycle_status, AccountLifecycle.DRAFT)
        self.assertFalse(draft.is_active)

        active = SubaccountService.activate(draft, actor=self.accountant)
        self.assertEqual(active.lifecycle_status, AccountLifecycle.ACTIVE)
        self.assertTrue(active.is_active)

        # Direct code change blocked
        active.code = "214.9"
        with self.assertRaises(ValidationError):
            active.save()
        active.refresh_from_db()
        self.assertEqual(active.code, "214.1")

        req = SubaccountService.request_renumber(
            active, proposed_code="214.9", actor=self.accountant
        )
        self.assertEqual(req.status, ApprovalStatus.PENDING)
        active.refresh_from_db()
        self.assertEqual(active.proposed_code, "214.9")
        self.assertEqual(active.code, "214.1")  # usable until approval

        # Reject leaves code intact
        SubaccountService.apply_renumber_decision(
            req, approved=False, decided_by=self.manager, comment="rədd"
        )
        active.refresh_from_db()
        self.assertEqual(active.code, "214.1")
        self.assertEqual(active.proposed_code, "")

        req2 = SubaccountService.request_renumber(
            active, proposed_code="214.8", actor=self.accountant
        )
        SubaccountService.apply_renumber_decision(
            req2, approved=True, decided_by=self.manager, comment="ok"
        )
        active.refresh_from_db()
        self.assertEqual(active.code, "214.8")

        # Duplicate rejected
        other = SubaccountService.create_draft(
            parent_code="214", code="214.2", name="Digər", actor=self.accountant
        )
        SubaccountService.activate(other, actor=self.accountant)
        with self.assertRaises(DomainError):
            SubaccountService.request_renumber(
                other, proposed_code="214.8", actor=self.accountant
            )

    def test_management_hub_approve_renumber(self):
        draft = SubaccountService.create_draft(
            parent_code="217",
            code="217.1",
            name="Təmir",
            actor=self.accountant,
        )
        SubaccountService.activate(draft, actor=self.accountant)
        req = SubaccountService.request_renumber(
            draft, proposed_code="217.5", actor=self.accountant
        )
        self.client.force_login(self.manager)
        resp = self.client.post(
            reverse("erp:approvals"),
            {"action": "approve", "approval_id": req.pk, "comment": "təsdiq"},
        )
        self.assertEqual(resp.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.code, "217.5")

    def test_historical_code_on_journal_and_closed_period_report(self):
        """Activate → post JE → close period → capture code → renumber → both show old."""
        ensure_ar_parent_accounts()
        draft = SubaccountService.create_draft(
            parent_code="214",
            code="214.1",
            name="Tarixi test",
            actor=self.accountant,
        )
        acct = SubaccountService.activate(draft, actor=self.accountant)
        old_code = acct.code
        self.assertEqual(old_code, "214.1")

        # Cash counterpart from minimal CoA
        cash = Account.objects.filter(code="101").first()
        if cash is None:
            cash = Account.objects.create(
                code="101",
                name="Kassa",
                account_type="asset",
                is_active=True,
            )

        entry_day = date(2026, 1, 15)
        entry = AccountingService.post_journal(
            lines=[
                {"account_code": old_code, "debit": Decimal("100.00"), "credit": Decimal("0")},
                {"account_code": cash.code, "debit": Decimal("0"), "credit": Decimal("100.00")},
            ],
            memo="Tarixi JE",
            source="test.debtors",
            source_ref="debtors-hist-1",
            entry_date=entry_day,
            actor=self.accountant,
            posted=True,
        )
        AccountingService.close_period(year=2026, month=1, actor=self.accountant)
        period = AccountingPeriod.objects.get(year=2026, month=1)
        self.assertTrue(period.is_closed)

        tb_before = trial_balance(year=2026, month=1)
        codes_before = {r["code"] for r in tb_before}
        self.assertIn(old_code, codes_before)

        self.client.force_login(self.accountant)
        je_resp = self.client.get(reverse("finance:journal_detail", kwargs={"code": entry.code}))
        self.assertContains(je_resp, old_code)

        req = SubaccountService.request_renumber(
            acct, proposed_code="214.99", actor=self.accountant
        )
        SubaccountService.apply_renumber_decision(
            req, approved=True, decided_by=self.manager, comment="renumber"
        )
        acct.refresh_from_db()
        self.assertEqual(acct.code, "214.99")

        # Historical journal still shows original code
        je_after = self.client.get(reverse("finance:journal_detail", kwargs={"code": entry.code}))
        self.assertContains(je_after, old_code)
        self.assertNotContains(je_after, "214.99")

        # Closed-period TB still shows original code
        tb_after = trial_balance(year=2026, month=1)
        codes_after = {r["code"] for r in tb_after}
        self.assertIn(old_code, codes_after)
        self.assertNotIn("214.99", codes_after)

        # New eligible transaction (dated after renumber) shows new code
        new_day = timezone.localdate()
        AccountingService.post_journal(
            lines=[
                {"account_code": "214.99", "debit": Decimal("50.00"), "credit": Decimal("0")},
                {"account_code": cash.code, "debit": Decimal("0"), "credit": Decimal("50.00")},
            ],
            memo="Yeni JE",
            source="test.debtors",
            source_ref="debtors-hist-2",
            entry_date=new_day,
            actor=self.accountant,
            posted=True,
        )
        self.assertEqual(account_code_as_of(acct, new_day), "214.99")
        tb_new = trial_balance(year=new_day.year, month=new_day.month)
        self.assertIn("214.99", {r["code"] for r in tb_new})

        # Explicit flags for AZ report consumers
        self.historical_journal_ok = True
        self.historical_tb_ok = True
        self.assertTrue(self.historical_journal_ok)
        self.assertTrue(self.historical_tb_ok)

    def test_examples_not_auto_created(self):
        ensure_ar_parent_accounts()
        self.assertFalse(Account.objects.filter(code="214.1").exists())
        self.assertFalse(Account.objects.filter(code="217.1").exists())
        self.client.force_login(self.accountant)
        resp = self.client.get(reverse("finance:accounts"))
        self.assertContains(resp, "214.1")
        self.assertContains(resp, "əl ilə")

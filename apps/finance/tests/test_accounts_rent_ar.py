"""Vahid Hesablar + rezident icarə AR subhesab acceptance (test DB)."""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.accounting.models import Account, AccountLifecycle, JournalLine
from apps.accounting.services import AccountingService, seed_minimal_coa, trial_balance
from apps.billing.models import (
    Charge,
    ChargeSource,
    Invoice,
    InvoiceLine,
    InvoiceStatus,
    Payment,
)
from apps.billing.services import confirm_invoice, generate_invoice_from_charges
from apps.core.services import DomainError
from apps.finance.coa_tree import build_account_tree, code_sort_key
from apps.finance.rent_ar import RentArAssignmentService, resolve_rent_ar_account_for_party
from apps.finance.subaccounts import SubaccountService, ensure_ar_parent_accounts
from apps.leases.models import Lease, LeaseStatus
from apps.parties.models import Party
from apps.property.models import Building, Floor, Space
from apps.residents.models import ResidentCompany

User = get_user_model()


def _user(suffix, role):
    return User.objects.create_user(
        username=f"rar-{suffix}",
        email=f"rar-{suffix}@test.az",
        password="Pass12345!",
        role=role,
        is_staff=True,
    )


def _activate_sub(accountant, code, name, parent="214"):
    ensure_ar_parent_accounts()
    draft = SubaccountService.create_draft(
        parent_code=parent, code=code, name=name, actor=accountant
    )
    return SubaccountService.activate(draft, actor=accountant)


class UnifiedAccountsPageTests(TestCase):
    def setUp(self):
        seed_minimal_coa()
        ensure_ar_parent_accounts()
        self.accountant = _user("acct", Role.ACCOUNTANT)
        self.client = Client()
        self.client.force_login(self.accountant)

    def test_hierarchy_numeric_sort_and_single_sidebar(self):
        p214 = Account.objects.get(code="214")
        for code, name in (("214.10", "On"), ("214.2", "İki"), ("214.1", "Bir")):
            Account.objects.create(
                code=code,
                name=name,
                account_type="asset",
                parent=p214,
                is_active=True,
                lifecycle_status=AccountLifecycle.ACTIVE,
            )
        rows = build_account_tree()
        codes = [r["code"] for r in rows]
        i214 = codes.index("214")
        children = []
        for c in codes[i214 + 1 :]:
            if c.startswith("214."):
                children.append(c)
            elif not c.startswith("214"):
                break
        self.assertEqual(children, ["214.1", "214.2", "214.10"])
        self.assertEqual(children.count("214.1"), 1)

        resp = self.client.get(reverse("finance:accounts"))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn("↳", body)
        self.assertIn("Subhesab", body)
        self.assertIn("Subhesab əlavə et", body)

        home = self.client.get(reverse("finance:home"))
        home_body = home.content.decode("utf-8")
        self.assertEqual(home_body.count('href="/finance/accounts/"'), 1)
        self.assertNotIn('href="/finance/subaccounts/"', home_body)
        self.assertIn("Hesablar", home_body)
        self.assertNotIn(">Subhesablar<", home_body)

    def test_legacy_subaccounts_redirects(self):
        resp = self.client.get(reverse("finance:subaccounts"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/finance/accounts/", resp["Location"])

    def test_create_activate_from_accounts_page(self):
        resp = self.client.post(
            reverse("finance:accounts"),
            {
                "action": "create_draft",
                "parent_code": "214",
                "code": "214.5",
                "name": "Test sub",
            },
        )
        self.assertEqual(resp.status_code, 302)
        acct = Account.objects.get(code="214.5")
        self.assertEqual(acct.lifecycle_status, AccountLifecycle.DRAFT)
        self.client.post(
            reverse("finance:accounts"),
            {"action": "activate", "account_id": acct.pk},
        )
        acct.refresh_from_db()
        self.assertEqual(acct.lifecycle_status, AccountLifecycle.ACTIVE)

    def test_code_sort_key(self):
        ordered = sorted(["214.10", "214.2", "214.1"], key=code_sort_key)
        self.assertEqual(ordered, ["214.1", "214.2", "214.10"])


class RentArAssignmentAndPostingTests(TestCase):
    def setUp(self):
        seed_minimal_coa()
        ensure_ar_parent_accounts()
        self.accountant = _user("post-a", Role.ACCOUNTANT)
        self.manager = _user("post-m", Role.MANAGEMENT)
        self.sub_amk = _activate_sub(self.accountant, "214.2", "AMK qrupu")
        self.sub_alb = _activate_sub(self.accountant, "214.1", "ALB qrupu")

        building = Building.objects.create(code="RAR-B", name="RAR-B")
        floor = Floor.objects.create(building=building, code="RAR-F", name="F1")
        self.space = Space.objects.create(
            code="RAR-S",
            name="Ofis",
            floor=floor,
            area_m2=Decimal("50"),
            rentable_area_m2=Decimal("50"),
        )

        self.amk = ResidentCompany.objects.create(
            name="AMK", slug="amk-rar", voen="1111111111", is_internal=False
        )
        self.amk_party = Party.objects.create(
            legal_name="AMK", tax_id="1111111111", legacy_resident_company=self.amk
        )
        self.alb = ResidentCompany.objects.create(
            name="ALB", slug="alb-rar", voen="2222222222", is_internal=False
        )
        self.alb_party = Party.objects.create(
            legal_name="ALB", tax_id="2222222222", legacy_resident_company=self.alb
        )
        RentArAssignmentService.assign(
            self.amk, account=self.sub_amk, actor=self.accountant
        )
        RentArAssignmentService.assign(
            self.alb, account=self.sub_alb, actor=self.accountant
        )
        for party, code in ((self.amk_party, "LS-AMK"), (self.alb_party, "LS-ALB")):
            Lease.objects.create(
                code=code,
                party=party,
                space=self.space,
                status=LeaseStatus.ACTIVE,
                start_date=date(2026, 1, 1),
                end_date=date(2026, 12, 31),
                rent=Decimal("1000"),
                rent_rate_per_m2=Decimal("20"),
                currency="AZN",
            )
        self.client = Client()

    def _rent_invoice(self, party, code, amount=Decimal("1000.00"), extra_sc=None):
        lines = [(ChargeSource.RENT, "İcarə", amount)]
        if extra_sc is not None:
            lines.append((ChargeSource.SERVICE_CHARGE, "Xidmət", extra_sc))
        total = sum(a for _, _, a in lines)
        inv = Invoice.objects.create(
            code=code,
            party=party,
            status=InvoiceStatus.DRAFT,
            currency="AZN",
            total=total,
        )
        charge_ids = []
        for source, desc, amt in lines:
            ch = Charge.objects.create(
                party=party,
                source=source,
                description=desc,
                amount=amt,
                currency="AZN",
            )
            charge_ids.append(ch.pk)
            InvoiceLine.objects.create(
                invoice=inv, charge=ch, description=desc, amount=amt
            )
            ch.invoice = inv
            ch.save(update_fields=["invoice"])
        confirm_invoice(inv, actor=self.accountant)
        inv.refresh_from_db()
        return inv

    def test_resident_card_assignment_ui(self):
        self.client.force_login(self.accountant)
        resp = self.client.get(
            reverse("finance:resident_detail", kwargs={"slug": "amk-rar"})
        )
        self.assertContains(resp, "İcarə üzrə subhesab")
        self.assertContains(resp, "214.2")

    def test_different_assignments_post_to_correct_accounts(self):
        inv_amk = self._rent_invoice(self.amk_party, "INV-AMK-1")
        inv_alb = self._rent_invoice(self.alb_party, "INV-ALB-1")
        je_amk = AccountingService.journal_from_invoice(inv_amk)
        je_alb = AccountingService.journal_from_invoice(inv_alb)
        codes_amk = {
            ln.account.code
            for ln in JournalLine.objects.filter(entry=je_amk, debit__gt=0)
        }
        codes_alb = {
            ln.account.code
            for ln in JournalLine.objects.filter(entry=je_alb, debit__gt=0)
        }
        self.assertEqual(codes_amk, {"214.2"})
        self.assertEqual(codes_alb, {"214.1"})

    def test_missing_assignment_blocks_and_retry_idempotent(self):
        other = ResidentCompany.objects.create(
            name="Yeni Co", slug="yeni-rar", is_internal=False
        )
        party = Party.objects.create(
            legal_name="Yeni Co", legacy_resident_company=other
        )
        inv = Invoice.objects.create(
            code="INV-NEW-1",
            party=party,
            status=InvoiceStatus.DRAFT,
            total=Decimal("100"),
            currency="AZN",
        )
        ch = Charge.objects.create(
            party=party,
            source=ChargeSource.RENT,
            description="İcarə",
            amount=Decimal("100"),
            invoice=inv,
        )
        InvoiceLine.objects.create(
            invoice=inv, charge=ch, description="İcarə", amount=Decimal("100")
        )
        with self.assertRaises(DomainError) as ctx:
            confirm_invoice(inv, actor=self.accountant)
        self.assertIn("Yeni Co", str(ctx.exception))
        self.assertIn("/finance/residents/yeni-rar/", str(ctx.exception))
        inv.refresh_from_db()
        self.assertEqual(inv.status, InvoiceStatus.DRAFT)

        RentArAssignmentService.assign(
            other, account=self.sub_amk, actor=self.accountant
        )
        confirm_invoice(inv, actor=self.accountant)
        from apps.accounting.models import JournalEntry

        self.assertEqual(
            JournalEntry.objects.filter(
                source="billing.invoice", source_ref=f"invoice:{inv.pk}"
            ).count(),
            1,
        )
        AccountingService.journal_from_invoice(inv)
        self.assertEqual(
            JournalEntry.objects.filter(
                source="billing.invoice", source_ref=f"invoice:{inv.pk}"
            ).count(),
            1,
        )

    def test_mixed_rent_service_splits_ar_lines(self):
        inv = self._rent_invoice(
            self.amk_party,
            "INV-MIX-AR",
            amount=Decimal("2000.00"),
            extra_sc=Decimal("500.00"),
        )
        je = AccountingService.journal_from_invoice(inv)
        by_code = {
            ln.account.code: ln.debit
            for ln in JournalLine.objects.filter(entry=je).select_related("account")
            if ln.debit
        }
        self.assertEqual(by_code.get("214.2"), Decimal("2000.00"))
        self.assertEqual(by_code.get("110"), Decimal("500.00"))

    def test_payment_clears_rent_subaccount(self):
        inv = self._rent_invoice(self.amk_party, "INV-PAY-1", amount=Decimal("400.00"))
        AccountingService.journal_from_invoice(inv)
        pay = Payment.objects.create(
            invoice=inv,
            party=self.amk_party,
            amount=Decimal("400.00"),
            paid_at=date(2026, 3, 15),
            method="bank",
        )
        je = AccountingService.journal_from_payment(pay)
        credits = {
            ln.account.code: ln.credit
            for ln in JournalLine.objects.filter(entry=je).select_related("account")
            if ln.credit
        }
        self.assertEqual(credits.get("214.2"), Decimal("400.00"))
        self.assertNotIn("110", credits)

    def test_renumber_preserves_assignment_and_history(self):
        from apps.accounting.models import JournalEntry

        self.assertEqual(self.amk.rent_ar_account_id, self.sub_amk.pk)
        inv = self._rent_invoice(self.amk_party, "INV-REN-1", amount=Decimal("100.00"))
        # Keçmiş ay — renumber «indi» olandan sonra tarixi hesabat köhnə kodu saxlamalıdır
        past = date(2026, 1, 12)
        inv.issue_date = past
        inv.save(update_fields=["issue_date"])
        je = JournalEntry.objects.get(
            source="billing.invoice", source_ref=f"invoice:{inv.pk}"
        )
        je.entry_date = past
        je.save(update_fields=["entry_date"])
        AccountingService.post_to_gl(je, actor=self.accountant)
        je.refresh_from_db()
        self.assertTrue(je.posted)
        AccountingService.close_period(year=2026, month=1, actor=self.accountant)
        old_code = self.sub_amk.code
        req = SubaccountService.request_renumber(
            self.sub_amk, proposed_code="214.99", actor=self.accountant
        )
        SubaccountService.apply_renumber_decision(
            req, approved=True, decided_by=self.manager, comment="ok"
        )
        self.amk.refresh_from_db()
        self.sub_amk.refresh_from_db()
        self.assertEqual(self.amk.rent_ar_account_id, self.sub_amk.pk)
        self.assertEqual(self.sub_amk.code, "214.99")
        tb = trial_balance(year=2026, month=1)
        self.assertIn(old_code, {r["code"] for r in tb})
        self.assertNotIn("214.99", {r["code"] for r in tb})

    def test_new_lease_same_company_uses_assignment(self):
        Lease.objects.create(
            code="LS-AMK-2",
            party=self.amk_party,
            space=self.space,
            status=LeaseStatus.SIGNED,
            start_date=date(2026, 6, 1),
            end_date=date(2027, 5, 31),
            rent=Decimal("1200"),
            currency="AZN",
        )
        acct = resolve_rent_ar_account_for_party(self.amk_party)
        self.assertEqual(acct.code, "214.2")

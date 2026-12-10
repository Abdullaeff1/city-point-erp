"""AxTrax NG → cari rezident üzvlüyü (test DB; canlı AxTrax-a toxunmur)."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.accounting.services import seed_minimal_coa
from apps.billing.models import ChargeSource
from apps.finance.debtors import build_debtors_register
from apps.finance.tests.test_debtors import _issued_invoice
from apps.integrations import axtrax_membership as membership
from apps.integrations.axtrax_people_sync import (
    _sync_people_payload,
    sync_people_from_mssql,
    sync_people_from_payload,
)
from apps.integrations.models import SyncLog, SyncStatus
from apps.parties.models import Party
from apps.rbac.services import seed_rbac_catalog
from apps.residents.membership import current_resident_companies, former_resident_companies
from apps.residents.models import ResidentCompany, ResidentEmployee

User = get_user_model()


def _row(dept_id, dept_name, emp_id, *, enabled=True, card="", first=None):
    return {
        "department_id": dept_id,
        "department_name": dept_name,
        "employee_id": emp_id,
        "first_name": first or f"Emp{emp_id}",
        "middle_name": "",
        "last_name": "Test",
        "is_enabled": enabled,
        "card_code": card,
    }


def _live(rows, departments=None):
    """Canlı oxunuş formatı (tamlıq işarəli) — sync üzvlüyü yalnız belə payload-dan dəyişir."""
    payload = {
        "source": "AxTraxNG",
        "exported_at": timezone.now().isoformat(),
        "row_count": len(rows),
        "expected_employee_count": len({r["employee_id"] for r in rows}),
        "complete": True,
        "rows": rows,
    }
    if departments is not None:
        payload["departments"] = [
            {"id": did, "name": name, "parent_id": None} for did, name in departments
        ]
    return payload


def _sync(rows, departments=None):
    return _sync_people_payload(_live(rows, departments), apply_membership=True, live=True)


def _company(dept_id):
    from apps.integrations.axtrax_membership import company_dept_links

    for pk, depts in company_dept_links().items():
        if dept_id in depts:
            return ResidentCompany.objects.get(pk=pk)
    raise AssertionError(f"dept {dept_id} üçün şirkət yoxdur")


class ResidentMembershipSyncTests(TestCase):
    def test_one_employee_with_many_cards_counts_once(self):
        _sync(
            [
                _row(1, "Alfa MMC", 100, card="111"),
                _row(1, "Alfa MMC", 100, card="222"),
                _row(1, "Alfa MMC", 100, card="333"),
            ]
        )
        alfa = _company(1)
        self.assertEqual(alfa.membership_employee_count, 1)
        self.assertTrue(alfa.is_current_resident)

    def test_alias_twin_ids_count_as_one_person(self):
        _sync([_row(1, "Alfa MMC", 628, first="NƏRGİZ"), _row(1, "Alfa MMC", 1662, first="Nərgiz")])
        self.assertEqual(_company(1).membership_employee_count, 1)

    def test_zero_or_blocked_only_company_is_not_current_and_keeps_record(self):
        _sync(
            [_row(1, "Alfa MMC", 100), _row(2, "Beta MMC", 200)],
            departments=[(1, "Alfa MMC"), (2, "Beta MMC")],
        )
        beta = _company(2)
        self.assertTrue(beta.is_current_resident)
        beta_pk, beta_party = beta.pk, Party.objects.get(legacy_resident_company=beta).pk

        # Beta işçisi bloklanır (AxTrax-da hələ var, amma aktiv deyil)
        _sync(
            [_row(1, "Alfa MMC", 100), _row(2, "Beta MMC", 200, enabled=False)],
            departments=[(1, "Alfa MMC"), (2, "Beta MMC")],
        )
        beta.refresh_from_db()
        self.assertFalse(beta.is_current_resident)
        self.assertEqual(beta.membership_employee_count, 0)
        self.assertEqual((beta.pk, Party.objects.get(legacy_resident_company=beta).pk), (beta_pk, beta_party))

        # Departament işçisiz qalır (sətir yoxdur, siyahıda var)
        _sync([_row(1, "Alfa MMC", 100)], departments=[(1, "Alfa MMC"), (2, "Beta MMC")])
        beta.refresh_from_db()
        self.assertFalse(beta.is_current_resident)
        self.assertNotIn(beta, current_resident_companies())
        self.assertIn(beta, former_resident_companies())

    def test_company_absent_from_axtrax_is_not_current_after_validated_sync(self):
        manual = ResidentCompany.objects.create(name="Əl ilə MMC", slug="el-ile-mmc", voen="1234567890")
        self.assertTrue(manual.is_current_resident)  # hələ qiymətləndirilməyib
        _sync([_row(1, "Alfa MMC", 100)])
        manual.refresh_from_db()
        self.assertFalse(manual.is_current_resident)
        self.assertEqual(manual.voen, "1234567890")

    def test_reactivation_restores_same_record(self):
        _sync([_row(1, "Alfa MMC", 100), _row(2, "Beta MMC", 200)])
        beta = _company(2)
        beta.voen = "9876543210"
        beta.save(update_fields=["voen"])
        pk = beta.pk
        _sync([_row(1, "Alfa MMC", 100)])
        beta.refresh_from_db()
        self.assertFalse(beta.is_current_resident)

        _sync([_row(1, "Alfa MMC", 100), _row(2, "Beta MMC", 201)])
        beta.refresh_from_db()
        self.assertTrue(beta.is_current_resident)
        self.assertEqual((beta.pk, beta.voen), (pk, "9876543210"))
        self.assertEqual(ResidentCompany.objects.filter(name="Beta MMC").count(), 1)

    def test_repeated_sync_is_idempotent(self):
        rows = [_row(1, "Alfa MMC", 100), _row(2, "Beta MMC", 200, enabled=False)]
        first = _sync(rows)
        flags = dict(ResidentCompany.objects.values_list("pk", "is_current_resident"))
        changed = dict(ResidentCompany.objects.values_list("pk", "membership_changed_at"))
        second = _sync(rows)
        self.assertEqual(first["membership_became_current"], 1)
        self.assertEqual(first["membership_left_current"], 0)
        self.assertEqual(second["membership_became_current"], 0)
        self.assertEqual(second["membership_left_current"], 0)
        self.assertEqual(flags, dict(ResidentCompany.objects.values_list("pk", "is_current_resident")))
        self.assertEqual(changed, dict(ResidentCompany.objects.values_list("pk", "membership_changed_at")))
        self.assertEqual(ResidentCompany.objects.count(), 2)
        self.assertEqual(ResidentEmployee.objects.count(), 2)

    def test_source_rename_does_not_duplicate(self):
        _sync([_row(1, "Alfa MMC", 100)])
        pk = _company(1).pk
        _sync([_row(1, "Alfa Yeni MMC", 100)])
        company = _company(1)
        self.assertEqual((company.pk, company.name), (pk, "Alfa Yeni MMC"))
        self.assertEqual(ResidentCompany.objects.count(), 1)

    def test_interrupted_fetch_preserves_last_verified_list(self):
        _sync([_row(1, "Alfa MMC", 100), _row(2, "Beta MMC", 200)])
        before = dict(ResidentCompany.objects.values_list("pk", "is_current_resident"))
        with mock.patch(
            "apps.integrations.axtrax_mssql.fetch_people_payload",
            side_effect=RuntimeError("TDS server is unavailable"),
        ):
            with self.assertRaises(RuntimeError):
                sync_people_from_mssql()
        self.assertEqual(before, dict(ResidentCompany.objects.values_list("pk", "is_current_resident")))
        self.assertEqual(ResidentEmployee.objects.filter(is_active=True).count(), 2)

    def test_incomplete_read_is_rejected_and_changes_nothing(self):
        _sync([_row(1, "Alfa MMC", 100), _row(2, "Beta MMC", 200)])
        before = dict(ResidentCompany.objects.values_list("pk", "is_current_resident"))
        partial = _live([_row(1, "Alfa MMC", 100)])
        partial["expected_employee_count"] = 2  # mənbə 2 işçi deyir, 1 oxunub
        with self.assertRaises(membership.PeopleSyncValidationError):
            _sync_people_payload(partial, apply_membership=True, live=True)
        unmarked = _live([_row(1, "Alfa MMC", 100)])
        unmarked.pop("complete")
        with self.assertRaises(membership.PeopleSyncValidationError):
            _sync_people_payload(unmarked, apply_membership=True, live=True)
        self.assertEqual(before, dict(ResidentCompany.objects.values_list("pk", "is_current_resident")))
        self.assertEqual(ResidentEmployee.objects.filter(is_active=True).count(), 2)
        self.assertTrue(
            SyncLog.objects.filter(operation="resident_membership", status=SyncStatus.ERROR).exists()
        )

    def test_sharp_drop_in_employees_is_rejected(self):
        rows = [_row(d, f"Firma {d}", d * 100 + n) for d in range(1, 5) for n in range(3)]
        _sync(rows)
        self.assertEqual(current_resident_companies().count(), 4)
        with self.assertRaises(membership.PeopleSyncValidationError):
            _sync([_row(1, "Firma 1", 100)])
        self.assertEqual(current_resident_companies().count(), 4)
        self.assertEqual(ResidentEmployee.objects.filter(is_active=True).count(), 12)

    def test_plain_payload_sync_never_changes_membership(self):
        ghost = ResidentCompany.objects.create(name="Ghost MMC", slug="ghost-mmc")
        sync_people_from_payload({"rows": [_row(1, "Alfa MMC", 100)]})
        ghost.refresh_from_db()
        self.assertTrue(ghost.is_current_resident)

    def test_unverified_export_preserves_absent_employee_and_membership(self):
        _sync([_row(1, "Alfa", 100), _row(2, "Beta", 200)])
        truncated = {"rows": [_row(1, "Alfa", 100)]}
        sync_people_from_payload(truncated)
        self.assertTrue(ResidentEmployee.objects.filter(company=_company(2), is_active=True).exists())
        self.assertTrue(_company(2).is_current_resident)
        with self.assertRaises(membership.PeopleSyncValidationError):
            sync_people_from_payload(truncated, apply_membership=True)

    def test_stale_export_cannot_change_membership(self):
        payload = _live([_row(1, "Alfa MMC", 100)])
        payload["exported_at"] = (timezone.now() - timedelta(days=30)).isoformat()
        with self.assertRaises(membership.PeopleSyncValidationError):
            sync_people_from_payload(payload, apply_membership=True)

    def test_same_name_company_is_flagged_not_merged(self):
        manual = ResidentCompany.objects.create(name="Alfa MMC", slug="alfa-mmc")
        _sync([_row(1, "Alfa MMC", 100)])
        self.assertEqual(ResidentCompany.objects.filter(name="Alfa MMC").count(), 2)
        manual.refresh_from_db()
        linked = _company(1)
        self.assertNotEqual(manual.pk, linked.pk)
        self.assertIn("birləşdirilməyib", manual.membership_review)
        self.assertIn("birləşdirilməyib", linked.membership_review)
        self.assertFalse(manual.is_current_resident)
        self.assertTrue(linked.is_current_resident)

    def test_dry_run_command_writes_nothing(self):
        from django.core.management import call_command
        from io import StringIO

        _sync([_row(1, "Alfa MMC", 100)])
        ResidentCompany.objects.create(name="Ghost MMC", slug="ghost-mmc")
        before = list(ResidentCompany.objects.order_by("pk").values())
        logs = SyncLog.objects.count()
        out = StringIO()
        call_command("reconcile_resident_membership", stdout=out)
        self.assertIn("DRY-RUN", out.getvalue())
        self.assertIn("Ghost MMC", out.getvalue())
        self.assertEqual(before, list(ResidentCompany.objects.order_by("pk").values()))
        self.assertEqual(logs, SyncLog.objects.count())


class ResidentMembershipViewsTests(TestCase):
    def setUp(self):
        seed_minimal_coa()
        seed_rbac_catalog()
        _sync(
            [_row(1, "Alfa Cari MMC", 100), _row(2, "Beta Keçmiş MMC", 200)],
            departments=[(1, "Alfa Cari MMC"), (2, "Beta Keçmiş MMC")],
        )
        self.former = _company(2)
        self.party = Party.objects.get(legacy_resident_company=self.former)
        self.invoice = _issued_invoice(
            party=self.party,
            lease=None,
            code="FORMER-INV-1",
            issue_date=timezone.localdate(),
            lines=[(ChargeSource.RENT, "İcarə", Decimal("750.00"))],
        )
        # Beta AxTrax-da işçisiz qalır
        _sync([_row(1, "Alfa Cari MMC", 100)], departments=[(1, "Alfa Cari MMC"), (2, "Beta Keçmiş MMC")])
        self.former.refresh_from_db()
        self.assertFalse(self.former.is_current_resident)
        self.accountant = User.objects.create_user(
            username="mem-acct", email="mem-acct@test.az", password="Pass12345!",
            role=Role.ACCOUNTANT, is_staff=True,
        )
        self.reception = User.objects.create_user(
            username="mem-rec", email="mem-rec@test.az", password="pass12345", role=Role.RECEPTION
        )

    def test_finance_and_reception_show_same_eligible_companies(self):
        expected = set(current_resident_companies().values_list("pk", flat=True))
        self.assertEqual(len(expected), 1)

        fin = Client()
        fin.force_login(self.accountant)
        resp = fin.get(reverse("finance:residents"))
        self.assertEqual({r["company"].pk for r in resp.context["rows"]}, expected)
        self.assertNotContains(resp, "Beta Keçmiş MMC")

        rec = Client()
        rec.force_login(self.reception)
        resp = rec.get(reverse("erp:reception"))
        self.assertEqual({c.pk for c in resp.context["companies"]}, expected)

    def test_former_resident_history_and_balance_stay_accessible(self):
        fin = Client()
        fin.force_login(self.accountant)
        listing = fin.get(reverse("finance:residents"), {"scope": "former"})
        self.assertContains(listing, "Beta Keçmiş MMC")
        self.assertNotContains(listing, "Alfa Cari MMC")
        detail = fin.get(reverse("finance:resident_detail", kwargs={"slug": self.former.slug}))
        self.assertEqual(detail.status_code, 200)

        register = build_debtors_register()
        row = next(r for r in register["rows"] if r["company"].pk == self.former.pk)
        self.assertEqual(row["closing_rent"], Decimal("750.00"))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.party_id, self.party.pk)

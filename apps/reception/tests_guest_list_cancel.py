"""Bulk guest entry: cancel the draft before saving, or the pending guests after saving."""

import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.audit.models import AuditLog
from apps.rbac.services import seed_rbac_catalog, user_has_permission
from apps.reception.guest_list_import import PREVIEW_SESSION_KEY, commit_guest_list
from apps.reception.models import Guest, GuestListImport, GuestVisit, VisitStatus
from apps.reception.services import ReceptionService, pre_register_visit
from apps.residents.models import ResidentCompany

User = get_user_model()

PENDING = (VisitStatus.PRE_REGISTERED, VisitStatus.WAITING)


def _rows(company, names, day):
    return [
        {
            "first_name": first,
            "last_name": last,
            "phone": "",
            "note": "",
            "error": "",
            "company_id": company.pk,
            "company_name": company.name,
            "scheduled_for": day.isoformat(),
        }
        for first, last in names
    ]


FIVE = [("Aysel", "Bir"), ("Kamran", "İki"), ("Nigar", "Üç"), ("Orxan", "Dörd"), ("Leyla", "Beş")]


class _Base:
    def _make_user(self, role, name):
        return User.objects.create_user(
            username=name, email=f"{name}@test.az", password="pass12345", role=role
        )

    def _setup_common(self):
        seed_rbac_catalog()
        self.today = timezone.localdate()
        self.company = ResidentCompany.objects.create(name="Batch Co", slug="batch-co", status="active")
        self.user = self._make_user(Role.RECEPTION, "rec-cancel")
        self.client = Client()
        self.client.force_login(self.user)

    def _batch(self, names=FIVE, *, company=None, filename="qrup.xlsx"):
        company = company or self.company
        return commit_guest_list(
            _rows(company, names, self.today), filename=filename, actor=self.user
        )[0]

    def _cancel_url(self, batch):
        return reverse("erp:reception_guest_list_cancel_pending", args=[batch.pk])

    def _journal(self):
        return self.client.get(reverse("erp:reception") + f"?date={self.today.isoformat()}")

    def _journal_panel(self, response):
        return response.content.decode().split('id="journal-panel"', 1)[1]

    def _pending(self, batch):
        return GuestVisit.objects.filter(list_import=batch, status__in=PENDING).count()


class DraftCancelTests(_Base, TestCase):
    def setUp(self):
        self._setup_common()

    def _upload_preview(self):
        from io import BytesIO

        from openpyxl import Workbook

        book = Workbook()
        sheet = book.active
        sheet.append(["Ad", "Soyad", "Şirkət", "Tarix"])
        for first, last in FIVE:
            sheet.append([first, last, "Batch Co", self.today.strftime("%d.%m.%Y")])
        buffer = BytesIO()
        book.save(buffer)
        buffer.seek(0)
        buffer.name = "qonaqlar.xlsx"
        return self.client.post(
            reverse("erp:reception_guest_list_preview"),
            {"guest_list": buffer, "list_date": self.today.isoformat()},
        )

    def test_cancel_button_sits_right_beside_jurnala_yaz(self):
        page = self.client.get(self._upload_preview().url)
        html = page.content.decode()
        form = re.search(
            r'<form[^>]*reception_guest_list_confirm|<form[^>]*guest-list/confirm/[^>]*>(.*?)</form>',
            html,
            re.S,
        )
        self.assertIsNotNone(form)
        block = html[form.start() : html.index("</form>", form.start())]
        save_at, cancel_at = block.index("Jurnala yaz"), block.index("Ləğv et")
        self.assertLess(save_at, cancel_at)
        between = block[save_at:cancel_at]
        self.assertNotIn("<form", between)
        self.assertEqual(between.count("<button"), 1)  # only the Ləğv et button opens next

    def test_cancel_draft_leaves_no_journal_entries_and_clears_preview(self):
        # Pre-existing data that must survive: another batch + an individually entered guest.
        other = self._batch([("Köhnə", "Qrup")], filename="evvelki.xlsx")
        solo = pre_register_visit(
            company=self.company, first_name="Tək", last_name="Qonaq", scheduled_for=self.today
        )
        before = (GuestVisit.objects.count(), Guest.objects.count(), GuestListImport.objects.count())

        preview = self._upload_preview()
        self.assertEqual(preview.status_code, 302)
        self.assertIn(PREVIEW_SESSION_KEY, self.client.session)
        with_preview = self.client.get(preview.url)
        self.assertContains(with_preview, "Siyahı önizləməsi")

        resp = self.client.post(reverse("erp:reception_guest_list_confirm"), {"action": "discard"})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.url.startswith(reverse("erp:reception")))
        self.assertNotIn(PREVIEW_SESSION_KEY, self.client.session)

        after = (GuestVisit.objects.count(), Guest.objects.count(), GuestListImport.objects.count())
        self.assertEqual(before, after, "the cancelled draft must write nothing")

        journal = self.client.get(resp.url)
        self.assertEqual(journal.status_code, 200)
        self.assertNotContains(journal, "Siyahı önizləməsi")
        panel = self._journal_panel(journal)
        for first, _last in FIVE:
            self.assertNotIn(first, panel)
        other.refresh_from_db()
        self.assertEqual(self._pending(other), 1)
        solo.refresh_from_db()
        self.assertEqual(solo.status, VisitStatus.PRE_REGISTERED)
        self.assertIn("Tək", panel)

    def test_repeated_discard_is_safe(self):
        self._upload_preview()
        first = self.client.post(reverse("erp:reception_guest_list_confirm"), {"action": "discard"})
        second = self.client.post(reverse("erp:reception_guest_list_confirm"), {"action": "discard"})
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(GuestVisit.objects.count(), 0)

    def test_save_still_writes_the_journal(self):
        self._upload_preview()
        saved = self.client.post(reverse("erp:reception_guest_list_confirm"), {"action": "save"})
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(GuestVisit.objects.filter(list_import__isnull=False).count(), 5)
        self.assertEqual(GuestListImport.objects.count(), 1)


class SavedBatchCancelTests(_Base, TestCase):
    def setUp(self):
        self._setup_common()

    def test_cancel_removes_all_five_and_stays_removed_after_refresh(self):
        batch = self._batch()
        page = self._journal()
        panel = self._journal_panel(page)
        for first, _last in FIVE:
            self.assertIn(first, panel)

        resp = self.client.post(self._cancel_url(batch))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(f"date={self.today.isoformat()}", resp.url)

        for _ in range(2):  # fresh load, then refresh
            journal = self._journal()
            panel = self._journal_panel(journal)
            for first, _last in FIVE:
                self.assertNotIn(first, panel)
        self.assertNotContains(journal, "Hamısını giriş et")
        self.assertNotContains(journal, self._cancel_url(batch))
        self.assertEqual(self._pending(batch), 0)
        # History is kept through the standard cancellation (status + audit), not erased.
        rows = GuestVisit.objects.filter(list_import=batch)
        self.assertEqual(rows.count(), 5)
        self.assertTrue(all(v.status == VisitStatus.CANCELLED for v in rows))
        self.assertTrue(all(v.batch_cancelled_at for v in rows))
        self.assertEqual(AuditLog.objects.filter(action="visit.cancelled").count(), 5)
        self.assertEqual(
            AuditLog.objects.filter(action="reception.guest_list.pending_cancelled").count(), 1
        )

    def test_partially_checked_in_keeps_admitted_visits(self):
        batch = self._batch()
        visits = list(GuestVisit.objects.filter(list_import=batch).order_by("pk"))
        for visit in visits[:2]:
            r = self.client.post(
                reverse("erp:reception_status", args=[visit.pk]), {"action": "checkin"}
            )
            self.assertEqual(r.status_code, 302)
        inside_before = {
            v.pk: v.check_in_at for v in GuestVisit.objects.filter(status=VisitStatus.INSIDE)
        }
        self.assertEqual(len(inside_before), 2)
        # One admitted guest has already left: its history must also survive.
        ReceptionService.check_out_visit(visits[1], actor=self.user, id_returned=True)

        confirm = self._journal()
        self.assertContains(confirm, "Bu qrupda giriş edilməmiş 3 qonaq jurnaldan silinsin?")

        resp = self.client.post(self._cancel_url(batch))
        self.assertEqual(resp.status_code, 302)

        by_pk = {v.pk: v for v in GuestVisit.objects.filter(list_import=batch)}
        self.assertEqual(by_pk[visits[0].pk].status, VisitStatus.INSIDE)
        self.assertEqual(by_pk[visits[0].pk].check_in_at, inside_before[visits[0].pk])
        self.assertEqual(by_pk[visits[1].pk].status, VisitStatus.LEFT)
        self.assertTrue(all(by_pk[v.pk].batch_cancelled_at is None for v in visits[:2]))
        self.assertEqual(
            sorted(by_pk[v.pk].status for v in visits[2:]), [VisitStatus.CANCELLED] * 3
        )
        self.assertEqual(AuditLog.objects.filter(action="visit.cancelled").count(), 3)

        panel = self._journal_panel(self._journal())
        self.assertIn("Aysel", panel)  # admitted, still in the journal
        self.assertIn("Kamran", panel)  # checked out, still in the journal
        for first, _last in FIVE[2:]:
            self.assertNotIn(first, panel)
        # No pending guests remain → no batch action at all.
        self.assertNotContains(self._journal(), self._cancel_url(batch))

    def test_other_batch_same_company_same_day_is_untouched(self):
        mine = self._batch(FIVE, filename="a.xlsx")
        # Same company, same day, same names — only the stored batch id tells them apart.
        other = self._batch(FIVE, filename="b.xlsx")
        solo = pre_register_visit(
            company=self.company, first_name="Aysel", last_name="Bir", scheduled_for=self.today
        )
        self.assertNotEqual(mine.pk, other.pk)

        self.client.post(self._cancel_url(mine))

        self.assertEqual(self._pending(mine), 0)
        self.assertEqual(self._pending(other), 5)
        solo.refresh_from_db()
        self.assertEqual(solo.status, VisitStatus.PRE_REGISTERED)
        self.assertIsNone(solo.batch_cancelled_at)
        page = self._journal()
        self.assertContains(page, self._cancel_url(other))
        self.assertNotContains(page, self._cancel_url(mine))
        self.assertContains(page, "Hamısını giriş et")

    def test_confirmation_dialog_text_and_dismiss_do_nothing(self):
        batch = self._batch()
        html = self._journal().content.decode()
        self.assertIn("Bu qrupda giriş edilməmiş 5 qonaq jurnaldan silinsin?", html)
        self.assertIn("Jurnaldan sil", html)
        self.assertIn("Geri qayıt", html)
        # «Ləğv et» sits immediately beside «Hamısını giriş et» in the same action row.
        row = re.search(
            r'data-guest-list-actions="%d">(.*?)</div>' % batch.pk, html, re.S
        )
        self.assertIsNotNone(row)
        self.assertLess(row.group(1).index("Hamısını giriş et"), row.group(1).index("Ləğv et"))
        # The cancelling button only opens the dialog (type=button); it posts nothing itself.
        self.assertRegex(html, r'<button[^>]*type="button"[^>]*data-open-dialog="guest-list-cancel-%d"' % batch.pk)
        dismiss = re.search(r'<button[^>]*>\s*Geri qayıt\s*</button>', html)
        self.assertIsNotNone(dismiss)
        self.assertIn('type="button"', dismiss.group(0))
        # Dismissing = no request: the journal is unchanged; GET on the endpoint never mutates.
        self.assertEqual(self.client.get(self._cancel_url(batch)).status_code, 405)
        self.assertEqual(self._pending(batch), 5)

    def test_repeated_cancellation_is_safe(self):
        batch = self._batch()
        self.client.post(self._cancel_url(batch))
        again = self.client.post(self._cancel_url(batch))
        self.assertEqual(again.status_code, 302)
        self.assertEqual(AuditLog.objects.filter(action="visit.cancelled").count(), 5)
        self.assertEqual(
            AuditLog.objects.filter(action="reception.guest_list.pending_cancelled").count(), 1
        )
        self.assertEqual(
            GuestVisit.objects.filter(list_import=batch, status=VisitStatus.CANCELLED).count(), 5
        )

    def test_unknown_batch_is_404(self):
        self.assertEqual(
            self.client.post(reverse("erp:reception_guest_list_cancel_pending", args=[999999])).status_code,
            404,
        )

    def test_normal_bulk_check_in_still_works(self):
        batch = self._batch()
        resp = self.client.post(reverse("erp:reception_guest_list_check_in", args=[batch.pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            GuestVisit.objects.filter(list_import=batch, status=VisitStatus.INSIDE).count(), 5
        )
        # Nothing pending now → the cancel action is hidden and the endpoint is a no-op.
        self.assertNotContains(self._journal(), self._cancel_url(batch))
        self.client.post(self._cancel_url(batch))
        self.assertEqual(
            GuestVisit.objects.filter(list_import=batch, status=VisitStatus.INSIDE).count(), 5
        )

    def test_future_batch_can_still_be_cancelled_without_check_in_button(self):
        future = self.today + timezone.timedelta(days=3)
        batch = commit_guest_list(
            _rows(self.company, FIVE, future), filename="gelecek.xlsx", actor=self.user
        )[0]
        page = self.client.get(reverse("erp:reception") + f"?date={future.isoformat()}")
        self.assertContains(page, self._cancel_url(batch))
        self.assertNotContains(page, reverse("erp:reception_guest_list_check_in", args=[batch.pk]))
        self.client.post(self._cancel_url(batch))
        self.assertEqual(self._pending(batch), 0)


class SavedBatchCancelAccessTests(_Base, TestCase):
    def setUp(self):
        self._setup_common()
        self.batch = self._batch()

    def _assert_untouched(self):
        self.assertEqual(self._pending(self.batch), 5)
        self.assertFalse(GuestVisit.objects.filter(batch_cancelled_at__isnull=False).exists())

    def test_anonymous_is_sent_to_login(self):
        anon = Client()
        resp = anon.post(self._cancel_url(self.batch))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp.url)
        self._assert_untouched()

    def test_other_roles_cannot_cancel(self):
        for role in (
            Role.ACCOUNTANT,
            Role.SALES,
            Role.SECURITY,
            Role.SERVICE_DESK,
            Role.MANAGEMENT,
        ):
            client = Client()
            client.force_login(self._make_user(role, f"x-{role}"))
            resp = client.post(self._cancel_url(self.batch))
            self.assertNotEqual(resp.status_code, 200, role)
            self._assert_untouched()

    def test_reception_without_cancel_permission_is_refused(self):
        real = user_has_permission

        def without_cancel(user, code):
            return False if code == "reception.cancel_visit" else real(user, code)

        with mock.patch("apps.erp.views.user_has_permission", side_effect=without_cancel):
            resp = self.client.post(self._cancel_url(self.batch))
            page = self._journal()
        self.assertEqual(resp.status_code, 302)
        self._assert_untouched()
        self.assertNotContains(page, self._cancel_url(self.batch))
        self.assertContains(page, "Hamısını giriş et")  # check-in permission is separate

    def test_post_without_csrf_token_is_rejected(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        resp = strict.post(self._cancel_url(self.batch))
        self.assertEqual(resp.status_code, 403)
        self._assert_untouched()


class SavedBatchCancelConcurrencyTests(_Base, TransactionTestCase):
    """Real overlapping transactions: an admitted guest must never be cancelled."""

    def setUp(self):
        self._setup_common()
        self.batch = self._batch()

    def _run(self, fn, errors):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connection.close()

    def test_concurrent_preview_confirm_creates_one_group(self):
        preview_id = uuid.uuid4()
        rows = _rows(self.company, FIVE, self.today)
        start = threading.Barrier(2)

        def confirm():
            try:
                start.wait(timeout=10)
                batch, = commit_guest_list(rows, filename="qonaqlar.xlsx", actor=self.user, preview_id=preview_id)
                return batch.pk
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(confirm) for _ in range(2)]
            batch_ids = {future.result() for future in results}
        self.assertEqual(len(batch_ids), 1)
        self.assertEqual(GuestVisit.objects.filter(list_import_id__in=batch_ids).count(), len(FIVE))

    def test_check_in_in_flight_is_not_erased_by_cancel(self):
        visits = list(GuestVisit.objects.filter(list_import=self.batch).order_by("pk"))
        target = visits[0]
        locked, release = threading.Event(), threading.Event()
        errors = []
        result = {}

        def check_in():
            with transaction.atomic():
                GuestVisit.objects.select_for_update().get(pk=target.pk)
                locked.set()
                release.wait(15)
                ReceptionService.check_in_visit(target, actor=self.user, id_document_held=False)

        def cancel():
            result["n"] = ReceptionService.cancel_list_pending(self.batch, actor=self.user)

        t1 = threading.Thread(target=self._run, args=(check_in, errors))
        t1.start()
        self.assertTrue(locked.wait(10))
        t2 = threading.Thread(target=self._run, args=(cancel, errors))
        t2.start()
        t2.join(1.0)
        self.assertTrue(t2.is_alive(), "cancel must wait for the in-flight check-in")
        release.set()
        t1.join(20)
        t2.join(20)
        self.assertEqual(errors, [])
        target.refresh_from_db()
        self.assertEqual(target.status, VisitStatus.INSIDE)
        self.assertIsNone(target.batch_cancelled_at)
        self.assertEqual(result["n"], 4)
        self.assertEqual(
            GuestVisit.objects.filter(list_import=self.batch, status=VisitStatus.CANCELLED).count(), 4
        )

    def test_cancel_in_flight_blocks_bulk_check_in(self):
        started, release = threading.Event(), threading.Event()
        errors = []
        result = {}
        original = ReceptionService.cancel_visit.__func__

        def slow_cancel(cls, visit, *, actor=None):
            started.set()
            release.wait(15)
            return original(cls, visit, actor=actor)

        def cancel():
            result["cancelled"] = ReceptionService.cancel_list_pending(self.batch, actor=self.user)

        def check_in_all():
            result["entered"] = ReceptionService.check_in_list(self.batch, actor=self.user)

        with mock.patch.object(ReceptionService, "cancel_visit", classmethod(slow_cancel)):
            t1 = threading.Thread(target=self._run, args=(cancel, errors))
            t1.start()
            self.assertTrue(started.wait(10))
            t2 = threading.Thread(target=self._run, args=(check_in_all, errors))
            t2.start()
            t2.join(1.0)
            self.assertTrue(t2.is_alive(), "bulk check-in must wait for the cancellation")
            release.set()
            t1.join(20)
            t2.join(20)
        self.assertEqual(errors, [])
        self.assertEqual(result["cancelled"], 5)
        self.assertEqual(result["entered"], 0)
        self.assertFalse(GuestVisit.objects.filter(status=VisitStatus.INSIDE).exists())

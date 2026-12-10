"""Müqavilə müraciətləri — Finance-owned pages over the same LeaseApplication rows.

Covers the accountant journey Finance home → list → detail → back to the filtered
list, the CRM route/layout for sales, server-side refusal of CRM-only actions from
Finance, and the old CRM URLs landing in Finance for the accountant.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, quote, urlsplit

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.html import escape

from apps.accounts.models import Role
from apps.accounts.test_utils import assert_soft_denied
from apps.comms.links import notification_target_url, user_notifications
from apps.comms.models import Notification
from apps.crm.models import LeaseApplication, LeaseApplicationStatus
from apps.rbac.services import seed_rbac_catalog

User = get_user_model()

LIST = "finance:lease_applications"
DETAIL = "finance:lease_application_detail"


def _make_user(role: str, tag: str):
    return User.objects.create_user(
        username=f"la-{tag}",
        email=f"la-{tag}@test.az",
        password="x",
        role=role,
        is_staff=True,
    )


class LeaseApplicationFinancePortalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.client = Client()
        self.acct = _make_user(Role.ACCOUNTANT, "acct")
        self.sales = _make_user(Role.SALES, "sales")
        self.queued = LeaseApplication.objects.create(
            person_name="Queue Applicant",
            status=LeaseApplicationStatus.SUBMITTED_TO_ACCOUNTING,
        )
        self.draft = LeaseApplication.objects.create(
            person_name="Draft Applicant", status=LeaseApplicationStatus.DRAFT
        )

    # ---- Finance home → list → detail -------------------------------------------------

    def test_finance_home_links_to_finance_owned_list(self):
        self.client.force_login(self.acct)
        body = self.client.get(reverse("finance:home")).content.decode()
        self.assertIn(f'href="{reverse(LIST)}?queue=1"', body)
        self.assertNotIn(reverse("erp:crm_lease_applications"), body)

    def test_list_renders_inside_finance_shell(self):
        self.client.force_login(self.acct)
        resp = self.client.get(reverse(LIST), {"queue": "1"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.request["PATH_INFO"], "/finance/lease-applications/")
        body = resp.content.decode()
        self.assertContains(resp, "Queue Applicant")
        self.assertNotContains(resp, "Draft Applicant")  # queue=1 → accountant queue
        # Finance sidebar + header, active menu item, no ERP shell links.
        self.assertIn('id="erp-sidebar"', body)
        self.assertIn(reverse("finance:home"), body)
        self.assertRegex(
            body,
            r'<a class="is-active" href="/finance/lease-applications/\?queue=1">',
        )
        self.assertIn("CITY POINT · Maliyyə", body)
        self.assertNotIn("/erp/crm/", body)
        self.assertNotIn("<iframe", body)
        # Row opens the Finance-owned detail.
        self.assertIn(f"/finance/lease-applications/{self.queued.pk}/?from=", body)

    def test_detail_renders_inside_finance_shell_with_breadcrumb_and_active_menu(self):
        self.client.force_login(self.acct)
        url = reverse(DETAIL, kwargs={"pk": self.queued.pk})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()
        self.assertContains(resp, "Queue Applicant")
        self.assertIn('id="erp-sidebar"', body)
        self.assertIn("Maliyyə əsas səhifəsinə keç", body)  # breadcrumb root
        self.assertRegex(body, r'<a class="is-active" href="/finance/lease-applications/')
        self.assertIn(f"Müraciət #{self.queued.pk}", body)
        self.assertNotIn("/erp/crm/", body)
        # Accountant review panel present; sales form and cancel are not.
        self.assertContains(resp, "Mühasib baxışı")
        self.assertNotContains(resp, "Satış — müraciət formu")
        self.assertNotContains(resp, "Müraciəti ləğv et")

    # ---- Filters and pagination survive the round trip --------------------------------

    def test_filters_and_page_survive_list_detail_back(self):
        for i in range(60):
            LeaseApplication.objects.create(
                person_name=f"Bulk {i:02d}", status=LeaseApplicationStatus.DRAFT
            )
        self.client.force_login(self.acct)
        resp = self.client.get(reverse(LIST), {"status": "draft", "page": "2"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["page_obj"].number, 2)
        links = re.findall(
            r'href="(/finance/lease-applications/\d+/\?from=[^"]+)"', resp.content.decode()
        )
        self.assertTrue(links)
        detail_link = links[0].replace("&amp;", "&")
        origin = parse_qs(urlsplit(detail_link).query)["from"][0]
        self.assertEqual(
            parse_qs(urlsplit(origin).query), {"status": ["draft"], "page": ["2"]}
        )
        self.assertTrue(origin.startswith("/finance/lease-applications/?"))

        detail = self.client.get(detail_link)
        self.assertEqual(detail.status_code, 200)
        back = detail.context["list_url"]
        self.assertEqual(back, origin)
        self.assertContains(detail, f'href="{escape(back)}"')
        # The one-step "Geri" control also returns to the exact filtered page.
        self.assertEqual(detail.context["portal_back_fallback"], origin)

        again = self.client.get(back)
        self.assertEqual(again.context["page_obj"].number, 2)
        self.assertEqual(again.context["filters"].get("status"), "draft")

    def test_back_target_is_limited_to_the_finance_list(self):
        self.client.force_login(self.acct)
        url = reverse(DETAIL, kwargs={"pk": self.queued.pk})
        for evil in (
            "https://evil.example/x",
            "//evil.example/x",
            "/erp/crm/offers/",
            "/finance/invoices/",
        ):
            resp = self.client.get(url + "?from=" + quote(evil, safe=""))
            self.assertEqual(resp.context["list_url"], reverse(LIST), evil)

    # ---- Same records in CRM and Finance ---------------------------------------------

    def test_crm_user_uses_crm_route_and_layout_for_the_same_record(self):
        self.client.force_login(self.sales)
        crm_url = reverse("erp:crm_lease_application_detail", kwargs={"pk": self.draft.pk})
        resp = self.client.get(crm_url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.request["PATH_INFO"], f"/erp/crm/lease-applications/{self.draft.pk}/")
        self.assertEqual(resp.context["application"].pk, self.draft.pk)
        self.assertContains(resp, "Satış — müraciət formu")
        self.assertNotContains(resp, "CITY POINT · Maliyyə")

        listing = self.client.get(reverse("erp:crm_lease_applications"))
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "Draft Applicant")
        self.assertContains(listing, f"/erp/crm/lease-applications/{self.draft.pk}/?from=")

        # Sales has no Finance access at all.
        for name, kwargs in ((LIST, {}), (DETAIL, {"pk": self.draft.pk})):
            denied = self.client.get(reverse(name, kwargs=kwargs))
            self.assertEqual(denied.status_code, 302)
            self.assertNotIn("/finance/lease-applications", denied["Location"])

    def test_change_in_crm_is_visible_in_finance(self):
        self.client.force_login(self.sales)
        res = self.client.post(
            reverse("erp:crm_lease_application_detail", kwargs={"pk": self.draft.pk}),
            {
                "action": "update",
                "person_name": "Renamed In CRM",
                "is_legal_entity": "1",
            },
        )
        self.assertEqual(res.status_code, 302)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.person_name, "Renamed In CRM")
        self.assertEqual(LeaseApplication.objects.filter(pk=self.draft.pk).count(), 1)

        self.client.force_login(self.acct)
        page = self.client.get(reverse(DETAIL, kwargs={"pk": self.draft.pk}))
        self.assertContains(page, "Renamed In CRM")
        self.assertEqual(page.context["application"].pk, self.draft.pk)

    def test_accountant_old_crm_urls_land_in_finance(self):
        self.client.force_login(self.acct)
        old_list = self.client.get(reverse("erp:crm_lease_applications") + "?status=draft&page=2")
        self.assertRedirects(
            old_list,
            reverse(LIST) + "?status=draft&page=2",
            fetch_redirect_response=False,
        )
        old_detail = self.client.get(
            reverse("erp:crm_lease_application_detail", kwargs={"pk": self.queued.pk})
        )
        self.assertRedirects(
            old_detail,
            reverse(DETAIL, kwargs={"pk": self.queued.pk}),
            fetch_redirect_response=False,
        )
        # A stray POST to the CRM route cannot bypass the Finance allow-list either.
        post = self.client.post(
            reverse("erp:crm_lease_application_detail", kwargs={"pk": self.queued.pk}),
            {"action": "cancel", "reason": "x"},
        )
        self.assertEqual(post.status_code, 302)
        self.assertIn("/finance/lease-applications/", post["Location"])
        self.queued.refresh_from_db()
        self.assertEqual(self.queued.status, LeaseApplicationStatus.SUBMITTED_TO_ACCOUNTING)

    # ---- Actions ----------------------------------------------------------------------

    def test_review_action_returns_to_finance_detail_and_keeps_list_state(self):
        self.client.force_login(self.acct)
        origin = reverse(LIST) + "?queue=1&page=1"
        url = reverse(DETAIL, kwargs={"pk": self.queued.pk}) + "?from=" + quote(origin, safe="")
        res = self.client.post(url, {"action": "accept", "accountant_notes": "ok"})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(
            res["Location"].startswith(reverse(DETAIL, kwargs={"pk": self.queued.pk}))
        )
        self.assertNotIn("/erp/", res["Location"])
        self.assertEqual(
            parse_qs(urlsplit(res["Location"]).query)["from"][0],
            origin,
        )
        self.queued.refresh_from_db()
        self.assertEqual(self.queued.status, LeaseApplicationStatus.UNDER_REVIEW)
        self.assertEqual(self.queued.accountant_notes, "ok")
        self.assertEqual(self.queued.reviewed_by_id, self.acct.pk)

    def test_return_for_correction_action(self):
        self.client.force_login(self.acct)
        res = self.client.post(
            reverse(DETAIL, kwargs={"pk": self.queued.pk}),
            {"action": "return", "accountant_notes": "fix VOEN"},
        )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res["Location"], reverse(DETAIL, kwargs={"pk": self.queued.pk}))
        self.queued.refresh_from_db()
        self.assertEqual(self.queued.status, LeaseApplicationStatus.RETURNED_FOR_CORRECTION)

    def test_crm_only_actions_are_refused_from_finance_on_the_server(self):
        self.client.force_login(self.acct)
        url = reverse(DETAIL, kwargs={"pk": self.draft.pk})
        before = LeaseApplication.objects.get(pk=self.draft.pk)
        for payload in (
            {"action": "update", "person_name": "Hacked", "is_legal_entity": "1"},
            {"action": "submit"},
            {"action": "cancel", "reason": "nope"},
            {"action": "bogus"},
            {},
        ):
            res = self.client.post(url, payload)
            # Project soft-deny contract: PermissionDenied → 302 to the role home.
            assert_soft_denied(self, self.client, res, self.acct, follow=False)
        after = LeaseApplication.objects.get(pk=self.draft.pk)
        self.assertEqual(after.person_name, before.person_name)
        self.assertEqual(after.status, before.status)

    def test_non_accountant_cannot_post_review_actions_in_finance(self):
        self.client.force_login(self.sales)
        res = self.client.post(
            reverse(DETAIL, kwargs={"pk": self.queued.pk}),
            {"action": "accept", "accountant_notes": "x"},
        )
        self.assertEqual(res.status_code, 302)
        self.assertNotIn("/finance/lease-applications", res["Location"])
        self.queued.refresh_from_db()
        self.assertEqual(self.queued.status, LeaseApplicationStatus.SUBMITTED_TO_ACCOUNTING)

    def test_missing_application_is_404_in_finance(self):
        self.client.force_login(self.acct)
        self.assertEqual(self.client.get(reverse(DETAIL, kwargs={"pk": 999999})).status_code, 404)


class LeaseApplicationNotificationTests(TestCase):
    """Notifications that reach the accountant resolve in the Finance namespace."""

    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()

    def setUp(self):
        self.client = Client()
        self.acct = _make_user(Role.ACCOUNTANT, "n-acct")
        self.app = LeaseApplication.objects.create(
            person_name="Notify Applicant",
            status=LeaseApplicationStatus.SUBMITTED_TO_ACCOUNTING,
        )

    def _note(self, key: str, message: str = "msg") -> Notification:
        return Notification.objects.create(user=self.acct, message=message, event_key=key)

    def test_lease_application_notification_opens_finance_detail(self):
        note = self._note(f"crm.lease_app.submit.{self.app.pk}.{self.acct.pk}", "Yeni müraciət")
        url = notification_target_url(note, None, self.acct, "finance")
        self.assertEqual(url, reverse(DETAIL, kwargs={"pk": self.app.pk}))

        self.client.force_login(self.acct)
        page = self.client.get(reverse("finance:notifications"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, f'href="{url}"')
        self.assertNotContains(page, "/erp/")

        # The actual click lands on the Finance detail for the same record.
        click = self.client.get(url)
        self.assertEqual(click.status_code, 200)
        self.assertEqual(click.request["PATH_INFO"], url)
        self.assertEqual(click.context["application"].pk, self.app.pk)

        home = self.client.get(reverse("finance:home"))
        self.assertNotContains(home, "/erp/")

    def test_stale_lease_application_notification_falls_back_to_finance_queue(self):
        note = self._note(f"crm.lease_app.submit.999999.{self.acct.pk}")
        self.assertEqual(
            notification_target_url(note, None, self.acct, "finance"),
            reverse(LIST) + "?queue=1",
        )

    def test_ticket_notification_never_points_the_accountant_into_erp(self):
        from types import SimpleNamespace

        # Finance has no ticket page: the helper must answer "" before it ever
        # consults ERP ticket access, whatever ticket the note is attached to.
        ticket = SimpleNamespace(code="TK-9001", company_id=None)
        note = self._note("ticket.created.9001", "TK-9001")
        self.assertEqual(notification_target_url(note, ticket, self.acct, "finance"), "")

    def test_ticket_notification_row_on_the_finance_page_has_no_erp_link(self):
        """Real ticket + the actual Finance notifications page (not just the helper)."""
        from apps.tickets.models import Ticket, TicketCategory

        category = TicketCategory.objects.create(name="Ümumi", slug="umumi-fin-note")
        from apps.residents.models import ResidentCompany

        company = ResidentCompany.objects.create(name="Fin Note Co", slug="fin-note-co")
        ticket = Ticket.objects.create(code="TK-FIN-1", category=category, company=company)
        self._note(f"ticket.created.{ticket.pk}", f"Yeni sorğu {ticket.code}")
        self.client.force_login(self.acct)
        page = self.client.get(reverse("finance:notifications"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, ticket.code)
        self.assertNotContains(page, "/erp/")
        self.assertNotContains(page, f"/tickets/{ticket.code}")

    def test_unhandled_crm_key_is_unlinked_not_erp(self):
        note = self._note("crm.lead.new.1")
        self.assertEqual(notification_target_url(note, None, self.acct, "finance"), "")
        listed = user_notifications(self.acct, namespace="finance")
        self.assertEqual([n.target_url for n in listed], [""])

    def test_non_accountant_gets_no_finance_links(self):
        sales = _make_user(Role.SALES, "n-sales")
        note = Notification.objects.create(
            user=sales,
            message="m",
            event_key=f"crm.lease_app.submit.{self.app.pk}.{sales.pk}",
        )
        self.assertEqual(notification_target_url(note, None, sales, "finance"), "")

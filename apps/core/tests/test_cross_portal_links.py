"""Cross-portal navigation audit — an in-portal click must stay in the active portal.

For every role we sign in, start at the role's landing page and follow the links and
form actions the pages actually render (breadth-first, bounded). A link is a violation
when it

* points into another portal's URL namespace without being an intentional, authorised
  portal switch, or
* is rendered for the role but the server bounces it straight back to the role home
  (a dead link that crosses a portal or permission boundary).

Document downloads, language switching, logout and the shared back helper are not
portal links and are skipped.
"""

from __future__ import annotations

import re
from collections import deque
from html import unescape
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from apps.accounts.models import Role
from apps.accounts.routing import home_url_for
from apps.accounts.test_utils import ensure_portal_membership
from apps.crm.models import LeaseApplication, LeaseApplicationStatus
from apps.rbac.services import seed_rbac_catalog
from apps.residents.models import ResidentCompany
from apps.tickets.seed_taxonomy import seed_ticket_taxonomy

User = get_user_model()

PORTALS = ("/erp/", "/finance/", "/security/", "/portal/", "/management/")

# Which portal prefixes a role may legitimately link into from its own pages.
ROLE_PORTALS = {
    Role.ACCOUNTANT: ("/finance/",),
    Role.SECURITY: ("/security/",),
    Role.RESIDENT_USER: ("/portal/",),
    Role.SALES: ("/erp/",),
    Role.RECEPTION: ("/erp/",),
    Role.SERVICE_DESK: ("/erp/",),
    # Management / admin work in the ERP shell and may enter the security portal.
    Role.MANAGEMENT: ("/erp/", "/management/", "/security/"),
    Role.ADMIN: ("/erp/", "/management/", "/security/"),
}

SKIP_PREFIXES = (
    "/logout",
    "/login",
    "/static/",
    "/media/",
    "/i18n/",
    "/nav/",
    "/accounts/",
    "/admin/",
    "/go/",
)
SKIP_PARTS = ("download", ".xlsx", ".pdf", ".csv", ".docx", "export", "/plan-image")

HREF_RE = re.compile(r'<a\b[^>]*?\shref="([^"#][^"]*)"', re.I)
ACTION_RE = re.compile(r'<form\b[^>]*?\saction="([^"]+)"', re.I)

MAX_PAGES = 45


def _path(url: str) -> str:
    return urlsplit(url).path


def _internal(url: str) -> str | None:
    url = unescape(url.strip())
    if not url or url.startswith(("mailto:", "tel:", "javascript:", "#")):
        return None
    parts = urlsplit(url)
    if parts.scheme or parts.netloc:
        return None
    if not parts.path.startswith("/"):
        return None
    return parts.path + (f"?{parts.query}" if parts.query else "")


def _skippable(path: str) -> bool:
    return path.startswith(SKIP_PREFIXES) or any(p in path for p in SKIP_PARTS)


def crawl(client: Client, user, start: str):
    """Return (violations, visited). Each violation is (source, target, why)."""
    own = ROLE_PORTALS[user.role]
    seen_pages: set[str] = set()
    checked_targets: dict[str, str] = {}
    violations: list[tuple[str, str, str]] = []
    queue = deque([(start, 0)])
    while queue and len(seen_pages) < MAX_PAGES:
        url, depth = queue.popleft()
        if _path(url) in seen_pages:
            continue
        seen_pages.add(_path(url))
        resp = client.get(url)
        if resp.status_code != 200:
            continue
        body = resp.content.decode("utf-8", "ignore")
        targets = [("a", h) for h in HREF_RE.findall(body)] + [
            ("form", a) for a in ACTION_RE.findall(body)
        ]
        for kind, raw in targets:
            target = _internal(raw)
            if target is None:
                continue
            path = _path(target)
            if _skippable(path):
                continue
            portal = next((p for p in PORTALS if path.startswith(p)), None)
            if portal is None:
                continue
            if portal not in own:
                violations.append((url, target, f"{kind}: foreign portal {portal}"))
                continue
            if kind == "form":
                continue
            if target in checked_targets:
                continue
            probe = client.get(target)
            checked_targets[target] = str(probe.status_code)
            if probe.status_code == 302:
                loc = probe["Location"]
                loc_portal = next((p for p in PORTALS if _path(loc).startswith(p)), None)
                if loc_portal is not None and loc_portal not in own:
                    violations.append((url, target, f"redirects into {loc}"))
                elif (
                    _path(loc) == _path(home_url_for(user))
                    and path != _path(loc)
                    and path not in ("/erp/", "/finance/", "/security/", "/portal/")  # "home" links
                ):
                    violations.append((url, target, f"bounced to role home {loc}"))
            elif probe.status_code in (403, 404):
                violations.append((url, target, f"HTTP {probe.status_code}"))
            if probe.status_code == 200 and depth < 2:
                queue.append((target, depth + 1))
    return violations, seen_pages


class CrossPortalLinkAuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()
        seed_ticket_taxonomy()
        cls.company = ResidentCompany.objects.create(name="Audit Co", slug="audit-co")
        # HR/attendance pages 404 without the internal company (fixture, not a defect).
        ResidentCompany.objects.get_or_create(
            slug="city-point", defaults={"name": "City Point", "is_internal": True}
        )
        LeaseApplication.objects.create(
            person_name="Audit Applicant",
            status=LeaseApplicationStatus.SUBMITTED_TO_ACCOUNTING,
        )

    def _audit(self, role: str):
        user = User.objects.create_user(
            username=f"xp-{role}",
            email=f"xp-{role}@test.az",
            password="x",
            role=role,
            is_staff=role != Role.RESIDENT_USER,
        )
        if role == Role.RESIDENT_USER:
            ensure_portal_membership(user, self.company)
        client = Client()
        client.force_login(user)
        return crawl(client, user, home_url_for(user))

    def _assert_clean(self, role: str):
        violations, visited = self._audit(role)
        self.assertGreater(len(visited), 1, f"{role}: crawl never left the landing page")
        unique = sorted(set(violations))
        self.assertEqual(
            unique,
            [],
            f"{role}: in-portal links that cross a portal boundary:\n"
            + "\n".join(f"  {s} -> {t} ({w})" for s, t, w in unique),
        )

    NOTE_KEYS = (
        "crm.lead.new.{app}",
        "crm.lease_app.submit.{app}.{uid}",
        "crm.offer.rejected.{app}.{uid}",
        "lease.activated.{app}.{uid}",
        "lease.draft.{app}",
        "approval.requested.{app}.{uid}",
        "approval.decided.{app}.approved.1",
        "procurement.po.{app}",
        "po.received.notify.{app}.op.x",
        "purchase.approved.{app}",
        "finance.approved_purchase.{app}.{uid}",
        "payment.evidence.{app}",
        "warehouse.issue.confirm.{app}",
        "visitor.checked_in.{app}",
        "visitor.id_held_overdue.{app}",
        "space_drawing_access:{app}",
        "space_drawing_access_result:{app}",
        "document.shared.{app}",
        "wo.created.{app}",
        "ticket.created.{app}",
    )
    # Roles that really receive each notification family (event handlers / services).
    RECIPIENTS = {
        "crm.lead.new.": (Role.SALES, Role.MANAGEMENT),
        "crm.lease_app.submit.": (Role.ACCOUNTANT,),
        "crm.offer.rejected.": (Role.SALES,),
        "lease.activated.": (Role.ADMIN, Role.MANAGEMENT, Role.SALES, Role.ACCOUNTANT),
        "lease.draft.": (Role.SALES, Role.ACCOUNTANT),
        "approval.": (Role.MANAGEMENT, Role.ADMIN, Role.ACCOUNTANT, Role.SALES, Role.SERVICE_DESK),
        "procurement.po.": (Role.SERVICE_DESK,),
        "po.received.": (Role.SERVICE_DESK,),
        "purchase.approved.": (Role.SERVICE_DESK,),
        "finance.approved_purchase.": (Role.ACCOUNTANT,),
        "payment.evidence.": (Role.ACCOUNTANT,),
        "warehouse.issue.confirm.": (Role.SERVICE_DESK,),
        "visitor.": (Role.SECURITY, Role.RECEPTION, Role.RESIDENT_USER),
        "space_drawing_access:": (Role.MANAGEMENT, Role.ADMIN),
        "space_drawing_access_result:": (Role.RESIDENT_USER,),
        "document.shared.": (Role.RESIDENT_USER,),
        "wo.created.": (Role.SERVICE_DESK,),
        "ticket.created.": (Role.SERVICE_DESK, Role.SECURITY, Role.RESIDENT_USER),
    }
    NAMESPACE = {
        Role.ACCOUNTANT: "finance",
        Role.SECURITY: "security",
        Role.RESIDENT_USER: "portal",
    }

    def test_notification_targets_stay_in_the_recipients_portal(self):
        """A notification link resolves in the namespace of the portal that shows it."""
        from apps.comms.links import notification_target_url
        from apps.comms.models import Notification

        app = LeaseApplication.objects.first()
        bad = []
        for role, own in ROLE_PORTALS.items():
            user = User.objects.create_user(
                username=f"nt-{role}",
                email=f"nt-{role}@test.az",
                password="x",
                role=role,
                is_staff=role != Role.RESIDENT_USER,
            )
            if role == Role.RESIDENT_USER:
                ensure_portal_membership(user, self.company)
            namespace = self.NAMESPACE.get(role, "erp")
            client = Client()
            client.force_login(user)
            for pattern in self.NOTE_KEYS:
                key = pattern.format(app=app.pk, uid=user.pk)
                family = next((p for p in self.RECIPIENTS if key.startswith(p)), None)
                if family is None or role not in self.RECIPIENTS[family]:
                    continue  # this role never receives this notification
                note = Notification.objects.create(user=user, message="m", event_key=key)
                url = notification_target_url(note, None, user, namespace)
                if not url:
                    continue
                portal = next((p for p in PORTALS if url.startswith(p)), None)
                if portal not in own:
                    bad.append((role, key, url, "foreign portal"))
                    continue
                resp = client.get(url)
                loc = resp["Location"] if resp.status_code == 302 else ""
                if resp.status_code == 403 or (
                    loc
                    and _path(loc) == _path(home_url_for(user))
                    and _path(url) != _path(loc)
                    and _path(url) not in ("/erp/", "/finance/", "/security/", "/portal/")
                ):
                    bad.append((role, key, url, f"dead link ({resp.status_code} {loc})"))
        self.assertEqual(bad, [], "\n".join(map(str, bad)))

    def test_accountant(self):
        self._assert_clean(Role.ACCOUNTANT)

    def test_security(self):
        self._assert_clean(Role.SECURITY)

    def test_resident(self):
        self._assert_clean(Role.RESIDENT_USER)

    def test_sales(self):
        self._assert_clean(Role.SALES)

    def test_reception(self):
        self._assert_clean(Role.RECEPTION)

    def test_service_desk(self):
        self._assert_clean(Role.SERVICE_DESK)

    def test_management(self):
        self._assert_clean(Role.MANAGEMENT)

    def test_admin(self):
        self._assert_clean(Role.ADMIN)

class CrossPortalFixRegressionTests(TestCase):
    """Individual journeys that used to cross a portal boundary."""

    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()
        seed_ticket_taxonomy()
        cls.company = ResidentCompany.objects.create(
            name="Fix Co", slug="fix-co", portal_active=True, is_internal=False
        )

    def _user(self, role, tag):
        return User.objects.create_user(
            username=f"fx-{tag}",
            email=f"fx-{tag}@test.az",
            password="x",
            role=role,
            is_staff=True,
        )

    def test_back_helper_never_enters_a_portal_the_user_cannot_open(self):
        from django.urls import reverse

        acct = self._user(Role.ACCOUNTANT, "back-acct")
        client = Client()
        client.force_login(acct)
        for foreign in ("/erp/crm/offers/", "/security/", "/portal/"):
            resp = client.get(reverse("portal_back"), {"to": foreign, "fallback": foreign})
            self.assertEqual(resp.status_code, 302, foreign)
            self.assertEqual(resp["Location"], reverse("finance:home"), foreign)
        own = client.get(
            reverse("portal_back"), {"to": "/finance/lease-applications/?status=draft&page=2"}
        )
        self.assertEqual(own["Location"], "/finance/lease-applications/?status=draft&page=2")

        sales = self._user(Role.SALES, "back-sales")
        client.force_login(sales)
        resp = client.get(reverse("portal_back"), {"to": "/finance/payments/"})
        self.assertEqual(resp["Location"], home_url_for(sales))

    def test_foreign_from_param_is_ignored_on_finance_pages(self):
        from django.urls import reverse

        acct = self._user(Role.ACCOUNTANT, "from-acct")
        app = LeaseApplication.objects.create(
            person_name="From Applicant", status=LeaseApplicationStatus.SUBMITTED_TO_ACCOUNTING
        )
        client = Client()
        client.force_login(acct)
        resp = client.get(
            reverse("finance:lease_application_detail", kwargs={"pk": app.pk}),
            {"from": "/erp/crm/lease-applications/?queue=1"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["portal_back_fallback"], reverse("finance:lease_applications"))
        self.assertNotContains(resp, "/erp/crm/")

    def test_lease_detail_hides_finance_links_from_roles_without_finance_portal(self):
        from django.urls import reverse

        from apps.leases.models import Lease, LeaseStatus
        from apps.parties.services import PartyService
        from apps.property.models import Building, Floor, Space

        party = PartyService.upsert_from_resident_company(self.company, audit=False)
        building = Building.objects.create(name="XB", code="xb-1")
        floor = Floor.objects.create(building=building, code="1", name="1")
        space = Space.objects.create(floor=floor, code="XS-1")
        lease = Lease.objects.create(
            code="L-XP-1", party=party, space=space, status=LeaseStatus.SIGNED
        )
        url = reverse("erp:lease_detail", kwargs={"code": lease.code})

        # Exact journey: ERP lease detail · links «Fakturalar» (/finance/invoices/) and
        # «Maliyyə paneli» (/finance/). The only role the old template offered them to that
        # could use Finance (accountant) cannot open this ERP page at all — it is sent to
        # its own portal; every other role bounced on the link. The links are gone.
        acct = self._user(Role.ACCOUNTANT, "lease-acct")
        client = Client()
        client.force_login(acct)
        resp = client.get(url)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp["Location"].startswith("/finance/"), resp["Location"])

        saw_page = 0
        for role in (Role.MANAGEMENT, Role.ADMIN, Role.SALES, Role.SERVICE_DESK):
            user = self._user(role, f"lease-{role}")
            client = Client()
            client.force_login(user)
            resp = client.get(url)
            if resp.status_code != 200:
                continue  # role has no lease page — nothing to leak
            saw_page += 1
            self.assertNotContains(resp, "/finance/", msg_prefix=str(role))
            self.assertNotContains(resp, "Maliyyə paneli", msg_prefix=str(role))
        self.assertGreaterEqual(saw_page, 1, "no role could open the lease page")

    def test_management_hub_coa_renumber_has_no_finance_link(self):
        from django.urls import reverse

        from apps.finance.subaccounts import WF_COA_RENUMBER
        from apps.workflows.models import ApprovalRequest, ApprovalStatus

        ApprovalRequest.objects.create(
            workflow_code=WF_COA_RENUMBER,
            status=ApprovalStatus.PENDING,
            payload={"current_code": "214.1", "proposed_code": "214.9"},
        )
        mgmt = self._user(Role.MANAGEMENT, "hub-mgmt")
        client = Client()
        client.force_login(mgmt)
        resp = client.get(reverse("erp:approvals"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "214.1")
        self.assertNotContains(resp, "/finance/")

    def test_erp_pages_do_not_offer_links_the_role_cannot_open(self):
        from django.urls import reverse

        admin = self._user(Role.ADMIN, "adm")
        client = Client()
        client.force_login(admin)
        reports = client.get(reverse("erp:reports"))
        if reports.status_code == 200:
            self.assertNotContains(reports, f'href="{reverse("erp:crm_reports")}"')

        mgmt = self._user(Role.MANAGEMENT, "mg")
        client.force_login(mgmt)
        tickets = client.get(reverse("erp:tickets"))
        self.assertEqual(tickets.status_code, 200)
        self.assertNotContains(tickets, f'href="{reverse("erp:ticket_create")}')

        desk = self._user(Role.SERVICE_DESK, "dk")
        client.force_login(desk)
        sla = client.get(reverse("erp:sla_report"))
        if sla.status_code == 200:
            self.assertNotContains(sla, f'href="{reverse("erp:reports")}"')
        corr = client.get(reverse("erp:correspondence_list"))
        if corr.status_code == 200:
            self.assertNotContains(corr, f'href="{reverse("erp:documents")}"')

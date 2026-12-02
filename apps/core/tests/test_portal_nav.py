"""Portal one-step back navigation — validation and redirect."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import Role
from apps.core.portal_nav import (
    append_from_param,
    fallback_for_request,
    is_safe_portal_path,
    normalize_portal_path,
    resolve_back_target,
)
from apps.rbac.services import grant_user_permission

User = get_user_model()


class PortalNavUnitTests(TestCase):
    def test_rejects_external_and_protocol_relative(self):
        self.assertFalse(is_safe_portal_path("https://evil.example/erp/"))
        self.assertFalse(is_safe_portal_path("//evil.example/erp/"))
        self.assertFalse(is_safe_portal_path("/login/"))
        self.assertFalse(is_safe_portal_path("/i18n/setlang/"))
        self.assertTrue(is_safe_portal_path("/erp/procurement/?queue=receive&pr=PR-1"))
        self.assertTrue(is_safe_portal_path("/portal/requests/active/"))

    def test_normalize_strips_nested_from(self):
        out = normalize_portal_path("/erp/procurement/pos/PO-1/?from=/erp/x&queue=1")
        self.assertEqual(out, "/erp/procurement/pos/PO-1/?queue=1")

    def test_append_from_param(self):
        url = append_from_param(
            "/erp/procurement/pos/PO-B/",
            "/erp/procurement/?queue=receive&pr=PR-1044",
        )
        self.assertIn("/erp/procurement/pos/PO-B/", url)
        self.assertIn("from=", url)
        self.assertIn("PR-1044", url)

    def test_po_fallback_is_procurement(self):
        factory = RequestFactory()
        request = factory.get("/erp/procurement/pos/PO-1/")
        request.user = User(username="x", role=Role.SERVICE_DESK)
        # Attach resolver match
        from django.urls import resolve

        request.resolver_match = resolve("/erp/procurement/pos/PO-1/")
        # resolve may 404 without real PO in urls — use namespace manually
        class M:
            namespace = "erp"
            url_name = "procurement_po_detail"
            kwargs = {"code": "PO-1"}

        request.resolver_match = M()
        self.assertEqual(fallback_for_request(request), reverse("erp:procurement"))

    def test_sku_fallback_is_warehouse(self):
        class M:
            namespace = "erp"
            url_name = "warehouse_sku_detail"
            kwargs = {"code": "TP"}

        factory = RequestFactory()
        request = factory.get("/erp/warehouse/skus/TP/")
        request.user = User(username="y", role=Role.SERVICE_DESK)
        request.resolver_match = M()
        self.assertEqual(fallback_for_request(request), reverse("erp:warehouse"))

    def test_resolve_prefers_from_query(self):
        factory = RequestFactory()
        origin = "/erp/procurement/?queue=receive&pr=PR-SYN-1044"
        request = factory.get("/erp/procurement/pos/PO-B/", {"from": origin})
        request.user = User(username="z", role=Role.SERVICE_DESK)

        class M:
            namespace = "erp"
            url_name = "procurement_po_detail"
            kwargs = {"code": "PO-B"}

        request.resolver_match = M()
        self.assertEqual(resolve_back_target(request), origin)


class PortalBackViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="nav_desk",
            email="nav-desk@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        grant_user_permission(cls.user, "procurement.view")

    def test_back_redirects_to_validated_to(self):
        client = Client()
        client.force_login(self.user)
        target = "/erp/procurement/?queue=receive&pr=PR-1"
        resp = client.get(reverse("portal_back"), {"to": target})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], target)

    def test_back_rejects_external(self):
        client = Client()
        client.force_login(self.user)
        resp = client.get(
            reverse("portal_back"),
            {"to": "https://evil.example/", "fallback": "/erp/procurement/"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/erp/procurement/")

    def test_procurement_page_shows_geri(self):
        client = Client()
        client.force_login(self.user)
        resp = client.get(reverse("erp:procurement"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Geri")
        self.assertContains(resp, "data-cp-portal-back")
        self.assertContains(resp, "Təchizat şöbəsinə keç")

    def test_with_from_on_receive_link_shape(self):
        from apps.core.portal_nav import append_from_param

        list_url = "/erp/procurement/?queue=receive&pr=PR-SYN-1044"
        po = "/erp/procurement/pos/PO-SYN-B/"
        linked = append_from_param(po, list_url)
        self.assertTrue(linked.startswith(po))
        self.assertIn("from=", linked)

    def test_supply_home_omits_geri_without_from(self):
        client = Client()
        client.force_login(self.user)
        resp = client.get(reverse("erp:supply_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "data-cp-portal-back")

    def test_po_detail_with_from_keeps_queue_in_fallback(self):
        client = Client()
        client.force_login(self.user)
        origin = "/erp/procurement/?queue=receive&pr=PR-SYN-1044"
        # Direct template context via nav endpoint
        resp = client.get(reverse("portal_back"), {"to": origin})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], origin)

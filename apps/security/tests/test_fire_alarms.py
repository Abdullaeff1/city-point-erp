from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.security.models import FireAlarmEvent, FireAlarmFeed


@override_settings(FIRE_ALARM_INGEST_TOKEN="test-gateway-token")
class FireAlarmTests(TestCase):
    event = {
        "external_id": "fs720-1:42",
        "event_type": "alarm",
        "occurred_at": "2026-11-30T10:15:32+04:00",
        "panel": "Mühafizə otağı",
        "point_address": "L1/042",
        "floor": "7",
        "office": "704",
        "message": "Tüstü detektoru",
    }

    @classmethod
    def setUpTestData(cls):
        cls.security = get_user_model().objects.create_user(
            username="fire_security",
            email="fire_security@example.com",
            role=Role.SECURITY,
        )
        cls.resident = get_user_model().objects.create_user(
            username="fire_resident",
            email="fire_resident@example.com",
            role=Role.RESIDENT_USER,
        )

    def send(self, payload, token="test-gateway-token"):
        client = Client(enforce_csrf_checks=True)
        return client.post(
            reverse("security:fire_alarm_ingest"),
            payload,
            content_type="application/json",
            headers={"Authorization": f"Bearer {token}"},
        )

    def test_ingest_and_display_alarm(self):
        self.assertEqual(self.send(self.event).status_code, 201)
        self.assertEqual(self.send(self.event).status_code, 200)
        self.assertEqual(self.send({**self.event, "office": "705"}).status_code, 409)
        self.assertEqual(FireAlarmEvent.objects.count(), 1)
        self.assertFalse(FireAlarmFeed.objects.exists())

        self.client.force_login(self.security)
        for route in ("fire_alarms", "fire_alarm_feed"):
            response = self.client.get(reverse(f"security:{route}"))
            for text in ("30.11.2026 10:15:32", "L1/042", "704", "Tüstü detektoru"):
                self.assertContains(response, text)
            self.assertIn("no-store", response["Cache-Control"])

    def test_ingest_rejects_unauthorized_and_invalid_requests(self):
        self.assertEqual(self.send(self.event, token="incorrect").status_code, 401)
        with self.settings(FIRE_ALARM_INGEST_TOKEN=""):
            self.assertEqual(self.send(self.event).status_code, 503)
        for changes in (
            {"occurred_at": "2026-11-30T10:15:32"},
            {"occurred_at": "invalid"},
            {"point_address": ""},
            {"floor": 7},
            {"event_type": "unknown"},
            {"office": "\ud800"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.send({**self.event, **changes}).status_code, 400)
        self.assertEqual(self.send({**self.event, "message": "x" * 8192}).status_code, 413)
        self.assertFalse(FireAlarmEvent.objects.exists())

    def test_connection_status_expires(self):
        self.client.force_login(self.security)
        url = reverse("security:fire_alarm_feed")
        self.assertFalse(self.client.get(url).context["contact_is_current"])
        self.assertEqual(self.send({"type": "heartbeat"}).status_code, 200)
        self.assertTrue(self.client.get(url).context["contact_is_current"])
        FireAlarmFeed.objects.update(last_contact_at=timezone.now() - timedelta(seconds=91))
        self.assertFalse(self.client.get(url).context["contact_is_current"])

    def test_journal_is_restricted_to_security_portal_users(self):
        self.assertEqual(self.send(self.event).status_code, 201)
        for user in (None, self.resident):
            if user:
                self.client.force_login(user)
            for route in ("fire_alarms", "fire_alarm_feed"):
                response = self.client.get(reverse(f"security:{route}"))
                self.assertEqual(response.status_code, 302)
                self.assertNotIn(b"L1/042", response.content)

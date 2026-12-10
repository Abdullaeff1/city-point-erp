import json
import os
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from apps.accounts.models import Role
from apps.comms.links import notification_target_url
from apps.comms.models import Notification
from apps.crm.models import Lead


def _office_payload(site_id, *, team="size_6_15", area="area_70_150"):
    return {
        "schema_version": "1.0",
        "source_system": "citypoint_web",
        "lead_id": site_id,
        "intent": "office_inquiry",
        "contact": {
            "fullName": "Test Person",
            "phone": "+994501234567",
            "email": "",
            "preferredChannel": "whatsapp",
        },
        "requirement": {
            "companyName": "Synthetic",
            "industry": "IT",
            "teamSize": team,
            "areaRange": area,
            "moveInWindow": "in_1_3_months",
            "priorities": ["parking"],
            "otherRequirement": "Accessible entrance",
        },
        "viewing": None,
    }


class WebsiteLeadIntegrationTests(TestCase):
    def setUp(self):
        self.sales = get_user_model().objects.create_user(
            username="site-sales",
            email="site-sales@example.test",
            role=Role.SALES,
            is_staff=True,
        )
        self.token = "synthetic-test-key-" + "x" * 32
        # Real website producer format: lead_<uuid>
        self.site_id = f"lead_{uuid4()}"
        self.url = reverse("api:website_leads")
        self.payload = _office_payload(self.site_id)
        config = patch.dict(
            os.environ,
            {
                "CITYPOINT_ERP_LEADS_TOKEN": self.token,
                "CITYPOINT_ERP_LEADS_OWNER_EMAIL": self.sales.email,
            },
        )
        config.start()
        self.addCleanup(config.stop)

    def post(self, *, token=None, payload=None, site_id=None, idempotency=None):
        body = payload if payload is not None else self.payload
        key_id = site_id if site_id is not None else body.get("lead_id", self.site_id)
        return self.client.post(
            self.url,
            data=json.dumps(body),
            content_type="application/json",
            headers={
                "Authorization": "Bearer " + (token or self.token),
                "Idempotency-Key": idempotency
                if idempotency is not None
                else f"citypoint:v1:lead:{key_id}",
            },
        )

    def test_creates_new_assigned_lead_and_retry_keeps_sales_edits(self):
        first = self.post()
        self.assertEqual(first.status_code, 201, first.content)
        lead = Lead.objects.get(pk=first.json()["lead_id"])
        bare = self.site_id.removeprefix("lead_")
        self.assertEqual(lead.external_id, f"citypoint_web:{bare}")
        self.assertEqual(
            (lead.source, lead.status, lead.qualification),
            ("website", "new", "unreviewed"),
        )
        self.assertEqual(
            (lead.owner, lead.min_area_m2, lead.max_area_m2),
            (self.sales, 70, 150),
        )
        self.assertEqual(lead.employee_count_raw, "6–15")
        self.assertIsNone(lead.employee_count)
        self.assertIn("Accessible entrance", lead.message)
        self.assertEqual(lead.activities.count(), 1)
        note = Notification.objects.get(user=self.sales, event_key=f"crm.lead.new.{lead.pk}")
        self.assertEqual(
            notification_target_url(note, None, self.sales, "erp"),
            reverse("erp:crm_lead_detail", kwargs={"pk": lead.pk}),
        )
        lead.company_name = "Sales edited"
        lead.save(update_fields=["company_name"])
        retry = self.post()
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), {"lead_id": lead.pk, "created": False})
        self.assertEqual(
            Lead.objects.filter(external_id=f"citypoint_web:{bare}").count(),
            1,
        )
        lead.refresh_from_db()
        self.assertEqual(lead.company_name, "Sales edited")

    def test_bare_uuid_and_prefixed_id_resolve_to_same_lead(self):
        bare = str(uuid4())
        prefixed = f"lead_{bare}"
        first = self.post(payload=_office_payload(prefixed), site_id=prefixed)
        self.assertEqual(first.status_code, 201, first.content)
        lead_id = first.json()["lead_id"]
        second = self.post(payload=_office_payload(bare), site_id=bare)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json(), {"lead_id": lead_id, "created": False})
        self.assertEqual(Lead.objects.filter(external_id=f"citypoint_web:{bare}").count(), 1)

    def test_malformed_id_and_mismatched_idempotency_do_not_write(self):
        bad = self.post(
            payload={**self.payload, "lead_id": "not-a-uuid"},
            site_id="not-a-uuid",
        )
        self.assertEqual(bad.status_code, 422)
        mismatch = self.post(idempotency="citypoint:v1:lead:other-id")
        self.assertEqual(mismatch.status_code, 422)
        self.assertFalse(Lead.objects.filter(external_id__startswith="citypoint_web:").exists())

    def test_invalid_token_and_payload_do_not_write(self):
        self.assertEqual(self.post(token="wrong").status_code, 401)
        self.payload["requirement"]["areaRange"] = "invented"
        self.assertEqual(self.post().status_code, 422)
        bare = self.site_id.removeprefix("lead_")
        self.assertFalse(Lead.objects.filter(external_id=f"citypoint_web:{bare}").exists())

    def test_unconfigured_endpoint_is_disabled(self):
        with patch.dict(os.environ, {"CITYPOINT_ERP_LEADS_TOKEN": ""}):
            self.assertEqual(self.post().status_code, 503)

    def test_new_lead_notification_hides_link_without_crm_access(self):
        first = self.post()
        lead = Lead.objects.get(pk=first.json()["lead_id"])
        note = Notification.objects.get(event_key=f"crm.lead.new.{lead.pk}")
        outsider = get_user_model().objects.create_user(
            username="site-admin",
            email="site-admin@example.test",
            role=Role.ADMIN,
            is_staff=True,
        )
        self.assertEqual(notification_target_url(note, None, outsider, "erp"), "")


class WebsiteLeadConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.sales = get_user_model().objects.create_user(
            username="site-sales-c",
            email="site-sales-c@example.test",
            role=Role.SALES,
            is_staff=True,
        )
        self.token = "synthetic-test-key-" + "y" * 32
        self.url = reverse("api:website_leads")
        config = patch.dict(
            os.environ,
            {
                "CITYPOINT_ERP_LEADS_TOKEN": self.token,
                "CITYPOINT_ERP_LEADS_OWNER_EMAIL": self.sales.email,
            },
        )
        config.start()
        self.addCleanup(config.stop)

    def _post(self, site_id):
        # Fresh client per thread — Django test client is not thread-safe.
        from django.test import Client

        client = Client()
        response = client.post(
            self.url,
            data=json.dumps(_office_payload(site_id)),
            content_type="application/json",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Idempotency-Key": f"citypoint:v1:lead:{site_id}",
            },
        )
        connection.close()
        return response.status_code, response.json()

    def test_concurrent_first_delivery_keeps_one_lead(self):
        bare = str(uuid4())
        ids = (f"lead_{bare}", bare)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self._post, ids))
        statuses = sorted(code for code, _ in results)
        self.assertEqual(statuses, [200, 201])
        lead_ids = {body["lead_id"] for _, body in results}
        self.assertEqual(len(lead_ids), 1)
        self.assertEqual(Lead.objects.filter(external_id=f"citypoint_web:{bare}").count(), 1)
        self.assertEqual(
            Notification.objects.filter(event_key=f"crm.lead.new.{next(iter(lead_ids))}").count(),
            1,
        )

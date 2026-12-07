"""Company filter, mapping privacy, and BMS launch — isolated synthetic data."""

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import PortalCompanyMembership, Role
from apps.property.models import (
    Building,
    Floor,
    Occupancy,
    Space,
    VentilationDevice,
    VentilationFloorPlan,
)
from apps.property.ventilation import mapping_audit_for_floor
from apps.rbac.services import seed_rbac_catalog
from apps.residents.models import CompanyStatus, ResidentCompany

User = get_user_model()

TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    VENTILATION_BMS_ALLOWED_HOSTS=["bms.test.example"],
    VENTILATION_RESIDENT_BMS_LAUNCH_ENABLED=False,
)
class VentilationCompanyBmsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()
        cls.building = Building.objects.create(code="CP-VB", name="Vent B")
        cls.floor = Floor.objects.create(building=cls.building, code="F02", name="2-ci mərtəbə")
        cls.company_a = ResidentCompany.objects.create(
            name="Alpha Co",
            slug="alpha-co",
            status=CompanyStatus.ACTIVE,
            portal_active=True,
        )
        cls.company_b = ResidentCompany.objects.create(
            name="Beta Co",
            slug="beta-co",
            status=CompanyStatus.ACTIVE,
            portal_active=True,
        )
        cls.space_a1 = Space.objects.create(
            code="VB-A1",
            floor=cls.floor,
            resident=cls.company_a,
            area_m2=100,
            occupancy=Occupancy.ACTIVE_LEASE,
        )
        cls.space_a2 = Space.objects.create(
            code="VB-A2",
            floor=cls.floor,
            resident=cls.company_a,
            area_m2=80,
            occupancy=Occupancy.ACTIVE_LEASE,
        )
        cls.space_b1 = Space.objects.create(
            code="VB-B1",
            floor=cls.floor,
            resident=cls.company_b,
            area_m2=90,
            occupancy=Occupancy.ACTIVE_LEASE,
        )
        cls.plan = VentilationFloorPlan.objects.create(
            floor=cls.floor,
            title="Test",
            width=1760,
            height=1036,
            source_key="test",
            is_active=True,
        )
        cls.plan.base_image.save("t.png", ContentFile(TINY_PNG), save=True)

        def _dev(label, x, y, **kwargs):
            return VentilationDevice.objects.create(
                floor_plan=cls.plan,
                import_key=f"test:{label}",
                display_label=str(label),
                equipment_code=kwargs.pop("code", str(label)),
                section="left",
                x=x,
                y=y,
                is_active=True,
                **kwargs,
            )

        cls.d_a1 = _dev(
            101,
            10,
            10,
            service_kind=VentilationDevice.ServiceKind.TENANT,
            space=cls.space_a1,
            bms_control_url="https://bms.test.example/unit/101",
        )
        cls.d_a2 = _dev(
            102,
            20,
            20,
            service_kind=VentilationDevice.ServiceKind.TENANT,
            space=cls.space_a2,
            code="AS 102",
            bms_control_url="https://bms.test.example/unit/102",
        )
        cls.d_b1 = _dev(
            201,
            30,
            30,
            service_kind=VentilationDevice.ServiceKind.TENANT,
            space=cls.space_b1,
            bms_control_url="https://bms.test.example/unit/201",
        )
        cls.d_shared = _dev(
            301,
            40,
            40,
            service_kind=VentilationDevice.ServiceKind.SHARED,
        )
        cls.d_unmapped = _dev(401, 50, 50)

        cls.supply = User.objects.create_user(
            username="vent-bms-supply",
            email="vent-bms-supply@test.az",
            password="Pass12345!",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        cls.admin = User.objects.create_user(
            username="vent-bms-admin",
            email="vent-bms-admin@test.az",
            password="Pass12345!",
            role=Role.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        cls.resident_a = User.objects.create_user(
            username="vent-res-a",
            email="vent-res-a@test.az",
            password="Pass12345!",
            role=Role.RESIDENT_USER,
        )
        PortalCompanyMembership.objects.create(
            user=cls.resident_a, company=cls.company_a, is_active=True, is_primary=True
        )

    def setUp(self):
        self.client = Client()

    def test_mapping_audit_counts(self):
        audit = mapping_audit_for_floor(self.floor)
        self.assertEqual(audit["total"], 5)
        self.assertEqual(audit["verified_tenant"], 3)
        self.assertEqual(audit["shared"], 1)
        self.assertEqual(audit["unmapped"], 1)

    def test_staff_all_then_company_a_then_b(self):
        self.client.force_login(self.supply)
        all_page = self.client.get(
            reverse("erp:ventilation_floor", kwargs={"floor_id": self.floor.pk})
        )
        self.assertEqual(all_page.status_code, 200)
        self.assertContains(all_page, "Mərtəbədəki şirkətlər")
        self.assertContains(all_page, "Bütün mərtəbə")
        self.assertEqual(len(all_page.context["devices_json"]), 5)
        self.assertContains(all_page, "Alpha Co")
        self.assertContains(all_page, "Beta Co")

        a_page = self.client.get(
            reverse("erp:ventilation_floor", kwargs={"floor_id": self.floor.pk}),
            {"company": self.company_a.pk},
        )
        labels = {d["label"] for d in a_page.context["devices_json"]}
        self.assertEqual(labels, {"101", "102"})
        self.assertFalse(a_page.context["empty_company_filter"])

        b_page = self.client.get(
            reverse("erp:ventilation_floor", kwargs={"floor_id": self.floor.pk}),
            {"company": self.company_b.pk},
        )
        labels_b = {d["label"] for d in b_page.context["devices_json"]}
        self.assertEqual(labels_b, {"201"})

    def test_company_with_zero_devices_empty_not_all(self):
        empty_co = ResidentCompany.objects.create(
            name="Empty Co",
            slug="empty-co",
            status=CompanyStatus.ACTIVE,
            portal_active=True,
        )
        Space.objects.create(
            code="VB-E1",
            floor=self.floor,
            resident=empty_co,
            area_m2=10,
            occupancy=Occupancy.ACTIVE_LEASE,
        )
        self.client.force_login(self.supply)
        page = self.client.get(
            reverse("erp:ventilation_floor", kwargs={"floor_id": self.floor.pk}),
            {"company": empty_co.pk},
        )
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["empty_company_filter"])
        self.assertEqual(page.context["devices_json"], [])
        self.assertContains(page, "təsdiqlənmiş fankoil əlaqəsi yoxdur")

    def test_staff_bms_launch_opens_stored_https(self):
        self.client.force_login(self.supply)
        resp = self.client.get(
            reverse("erp:ventilation_device_launch", kwargs={"pk": self.d_a2.pk})
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "https://bms.test.example/unit/102")

    def test_missing_bms_link_message(self):
        self.client.force_login(self.supply)
        page = self.client.get(
            reverse("erp:ventilation_device", kwargs={"pk": self.d_unmapped.pk})
        )
        self.assertContains(page, "İdarəetmə keçidi hələ əlavə edilməyib")

    def test_reject_non_allowlisted_host_on_save(self):
        self.client.force_login(self.admin)
        resp = self.client.post(
            reverse("erp:ventilation_device", kwargs={"pk": self.d_unmapped.pk}),
            {
                "service_kind": "unmapped",
                "space_id": "",
                "bms_control_url": "https://evil.example/x",
                "notes": "",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.d_unmapped.refresh_from_db()
        self.assertEqual(self.d_unmapped.bms_control_url, "")

    def _login_resident_a(self):
        self.client.force_login(self.resident_a)
        self.client.post(
            reverse("portal:choose_companies"), {"choice": str(self.company_a.pk)}
        )

    def test_resident_only_sees_own_devices_and_no_full_plan_image(self):
        self._login_resident_a()
        page = self.client.get(
            reverse(
                "portal:ventilation_floor",
                kwargs={"company_id": self.company_a.pk, "floor_id": self.floor.pk},
            )
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Bu sahə üçün plan hələ hazırlanmayıb")
        self.assertContains(page, "101")
        self.assertContains(page, "AS 102")
        self.assertNotContains(page, "201")
        self.assertNotContains(page, "vent-base")
        self.assertContains(page, "Keçid rezidentlər üçün hələ aktiv deyil")

    def test_resident_cannot_access_other_company_floor_or_launch(self):
        self._login_resident_a()
        denied = self.client.get(
            reverse(
                "portal:ventilation_floor",
                kwargs={"company_id": self.company_b.pk, "floor_id": self.floor.pk},
            )
        )
        self.assertIn(denied.status_code, (302, 403))

        launch = self.client.get(
            reverse(
                "portal:ventilation_device_launch",
                kwargs={"company_id": self.company_a.pk, "pk": self.d_b1.pk},
            )
        )
        self.assertIn(launch.status_code, (302, 403))

    def test_staff_plan_image_still_private_auth(self):
        anon = self.client.get(
            reverse("erp:ventilation_plan_image", kwargs={"floor_id": self.floor.pk})
        )
        self.assertIn(anon.status_code, (302, 403))

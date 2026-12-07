import json

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import Role
from apps.property.models import Building, Floor, VentilationDevice
from apps.property.ventilation import import_floor2_plan
from apps.rbac.models import PermissionCode, UserPermission
from apps.rbac.services import seed_rbac_catalog

User = get_user_model()


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class VentilationPortalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_rbac_catalog()
        cls.building = Building.objects.create(code="CP-V", name="City Point V")
        result = import_floor2_plan(building=cls.building)
        cls.floor_id = result["floor_id"]
        cls.plan_id = result["plan_id"]
        cls.supply = User.objects.create_user(
            username="vent-supply",
            email="vent-supply@test.az",
            password="Pass12345!",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        cls.admin = User.objects.create_user(
            username="vent-admin",
            email="vent-admin@test.az",
            password="Pass12345!",
            role=Role.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        cls.stranger = User.objects.create_user(
            username="vent-security",
            email="vent-security@test.az",
            password="Pass12345!",
            role=Role.SECURITY,
            is_staff=True,
        )

    def setUp(self):
        self.client = Client()

    def test_import_counts_72_sections_28_13_31(self):
        devices = VentilationDevice.objects.filter(floor_plan_id=self.plan_id, is_active=True)
        self.assertEqual(devices.count(), 72)
        self.assertEqual(devices.filter(section="left").count(), 28)
        self.assertEqual(devices.filter(section="centre").count(), 13)
        self.assertEqual(devices.filter(section="right").count(), 31)
        self.assertTrue(devices.filter(display_label="66", equipment_code="AS 66").exists())
        self.assertTrue(devices.filter(display_label="156", equipment_code="156").exists())
        self.assertTrue(devices.filter(display_label="49", equipment_code="49").exists())

    def test_repeat_import_does_not_duplicate_or_overwrite_edited(self):
        device = VentilationDevice.objects.get(import_key="floor2:left:156")
        device.x = 11
        device.y = 22
        device.placement_edited = True
        device.save(update_fields=["x", "y", "placement_edited"])
        before = VentilationDevice.objects.filter(floor_plan_id=self.plan_id).count()
        result = import_floor2_plan(building=self.building)
        self.assertEqual(result["total_devices"], 72)
        self.assertEqual(
            VentilationDevice.objects.filter(floor_plan_id=self.plan_id).count(), before
        )
        device.refresh_from_db()
        self.assertEqual(device.x, 11)
        self.assertEqual(device.y, 22)
        self.assertTrue(device.placement_edited)

    def test_supply_can_open_floor_and_device_pages(self):
        self.client.force_login(self.supply)
        floors = self.client.get(reverse("erp:ventilation_floors"))
        self.assertEqual(floors.status_code, 200)
        self.assertContains(floors, "Havalandırma")
        plan = self.client.get(
            reverse("erp:ventilation_floor", kwargs={"floor_id": self.floor_id})
        )
        self.assertEqual(plan.status_code, 200)
        self.assertContains(plan, "Plana sığdır")
        self.assertNotContains(plan, "Planı redaktə et")
        d156 = VentilationDevice.objects.get(import_key="floor2:left:156")
        d66 = VentilationDevice.objects.get(import_key="floor2:centre:66")
        d49 = VentilationDevice.objects.get(import_key="floor2:right:49")
        for device, code in ((d156, "156"), (d66, "AS 66"), (d49, "49")):
            page = self.client.get(reverse("erp:ventilation_device", kwargs={"pk": device.pk}))
            self.assertEqual(page.status_code, 200, code)
            self.assertContains(page, code)
            self.assertContains(page, "2-ci mərtəbə")
        img = self.client.get(
            reverse("erp:ventilation_plan_image", kwargs={"floor_id": self.floor_id})
        )
        self.assertEqual(img.status_code, 200)
        self.assertEqual(img["Content-Type"], "image/png")

    def test_supply_cannot_save_placement(self):
        self.client.force_login(self.supply)
        device = VentilationDevice.objects.get(import_key="floor2:left:156")
        resp = self.client.post(
            reverse("erp:ventilation_placement_save", kwargs={"floor_id": self.floor_id}),
            data=json.dumps({"devices": [{"id": device.pk, "x": 50, "y": 60}]}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 403)
        device.refresh_from_db()
        self.assertNotEqual((device.x, device.y), (50, 60))

    def test_admin_can_save_placement(self):
        self.client.force_login(self.admin)
        plan_page = self.client.get(
            reverse("erp:ventilation_floor", kwargs={"floor_id": self.floor_id}) + "?edit=1"
        )
        self.assertEqual(plan_page.status_code, 200)
        self.assertContains(plan_page, "Yadda saxla")
        device = VentilationDevice.objects.get(import_key="floor2:right:49")
        resp = self.client.post(
            reverse("erp:ventilation_placement_save", kwargs={"floor_id": self.floor_id}),
            data=json.dumps({"devices": [{"id": device.pk, "x": 1600.5, "y": 200.25}]}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        device.refresh_from_db()
        self.assertAlmostEqual(device.x, 1600.5)
        self.assertAlmostEqual(device.y, 200.25)
        self.assertTrue(device.placement_edited)

    def test_role_without_space_or_asset_view_denied(self):
        self.client.force_login(self.stranger)
        resp = self.client.get(reverse("erp:ventilation_floors"))
        # Security portal users lack space.view / property.asset.view → redirected home.
        self.assertIn(resp.status_code, (302, 403))

    def test_floor_without_plan_message(self):
        other = Floor.objects.create(
            building=self.building, code="F99", name="99-cu mərtəbə"
        )
        self.client.force_login(self.supply)
        page = self.client.get(reverse("erp:ventilation_floor", kwargs={"floor_id": other.pk}))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Plan əlavə edilməyib")

    def test_explicit_edit_permission_allows_save(self):
        editor = User.objects.create_user(
            username="vent-editor",
            email="vent-editor@test.az",
            password="Pass12345!",
            role=Role.SERVICE_DESK,
            is_staff=True,
        )
        code = PermissionCode.objects.get(code="ventilation.plan.edit")
        UserPermission.objects.create(user=editor, permission=code)
        self.client.force_login(editor)
        device = VentilationDevice.objects.get(import_key="floor2:centre:66")
        resp = self.client.post(
            reverse("erp:ventilation_placement_save", kwargs={"floor_id": self.floor_id}),
            data=json.dumps({"devices": [{"id": device.pk, "x": 1100, "y": 160}]}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        device.refresh_from_db()
        self.assertEqual(device.x, 1100)
        self.assertTrue(device.placement_edited)

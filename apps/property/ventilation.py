"""Ventilation floor-plan helpers: permissions, packaged coords, import, company scope, BMS."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.core.files import File
from django.db import transaction
from django.db.models import Count, Q, QuerySet

from apps.accounts.models import Role
from apps.property.models import (
    Building,
    Floor,
    Space,
    VentilationDevice,
    VentilationFloorPlan,
)
from apps.rbac.services import user_has_permission
from apps.residents.models import ResidentCompany

DATA_DIR = Path(__file__).resolve().parent / "data" / "ventilation"
PLACEMENTS_FILE = DATA_DIR / "floor2_placements.json"
BASE_IMAGE_FILE = DATA_DIR / "floor-2-base.png"
FLOOR2_SOURCE_KEY = "floor2-v1"
FLOOR2_CODE = "F02"


def can_view_ventilation(user) -> bool:
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False) or getattr(user, "role", None) == Role.ADMIN:
        return True
    return user_has_permission(user, "property.asset.view") or user_has_permission(
        user, "space.view"
    )


def can_edit_ventilation_placement(user) -> bool:
    """Narrow plan-marker edit — not broad property/drawing rights."""
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False) or getattr(user, "role", None) == Role.ADMIN:
        return True
    return user_has_permission(user, "ventilation.plan.edit")


def can_configure_ventilation_device(user) -> bool:
    """Space mapping + BMS URL maintenance (distinct from placement edit)."""
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False) or getattr(user, "role", None) == Role.ADMIN:
        return True
    return user_has_permission(user, "ventilation.device.configure")


def mapping_audit_for_floor(floor: Floor) -> dict:
    """Report verified vs unknown mappings — never infer from drawing geometry."""
    qs = VentilationDevice.objects.filter(
        floor_plan__floor=floor, floor_plan__is_active=True, is_active=True
    )
    total = qs.count()
    tenant = qs.filter(
        service_kind=VentilationDevice.ServiceKind.TENANT, space_id__isnull=False
    ).count()
    shared = qs.filter(service_kind=VentilationDevice.ServiceKind.SHARED).count()
    unmapped = qs.filter(
        Q(service_kind=VentilationDevice.ServiceKind.UNMAPPED) | Q(space__isnull=True)
    ).exclude(service_kind=VentilationDevice.ServiceKind.SHARED).count()
    # shared counted separately; fix unmapped for shared-without-space
    unmapped = qs.filter(service_kind=VentilationDevice.ServiceKind.UNMAPPED).count()
    return {
        "total": total,
        "verified_tenant": tenant,
        "shared": shared,
        "unmapped": unmapped,
    }


def companies_on_floor(floor: Floor) -> list[dict]:
    """Current resident companies with spaces on this floor (incl. zero devices)."""
    spaces = (
        Space.objects.filter(floor=floor, resident_id__isnull=False)
        .select_related("resident")
        .order_by("resident__name", "code")
    )
    by_company: dict[int, dict] = {}
    for space in spaces:
        company = space.resident
        if company is None:
            continue
        row = by_company.setdefault(
            company.pk,
            {
                "id": company.pk,
                "name": company.name,
                "space_count": 0,
                "device_count": 0,
            },
        )
        row["space_count"] += 1

    counts = (
        VentilationDevice.objects.filter(
            floor_plan__floor=floor,
            floor_plan__is_active=True,
            is_active=True,
            service_kind=VentilationDevice.ServiceKind.TENANT,
            space__resident_id__isnull=False,
        )
        .values("space__resident_id")
        .annotate(n=Count("id"))
    )
    for row in counts:
        cid = row["space__resident_id"]
        if cid in by_company:
            by_company[cid]["device_count"] = row["n"]

    return sorted(by_company.values(), key=lambda r: (r["name"] or "").lower())


def devices_for_staff_floor(
    floor: Floor, *, company_id: int | None = None
) -> QuerySet[VentilationDevice]:
    qs = VentilationDevice.objects.filter(
        floor_plan__floor=floor,
        floor_plan__is_active=True,
        is_active=True,
    ).select_related("space", "space__resident", "floor_plan")
    if company_id is None:
        return qs.order_by("id")
    # Strict: only verified tenant mappings for this company's current spaces.
    return qs.filter(
        service_kind=VentilationDevice.ServiceKind.TENANT,
        space__resident_id=company_id,
        space__floor=floor,
    ).order_by("id")


def devices_for_resident_company(
    company: ResidentCompany, *, floor: Floor | None = None
) -> QuerySet[VentilationDevice]:
    """Recheck occupancy via Space.resident at query time."""
    qs = VentilationDevice.objects.filter(
        is_active=True,
        floor_plan__is_active=True,
        service_kind=VentilationDevice.ServiceKind.TENANT,
        space__resident_id=company.pk,
    ).select_related("space", "floor_plan", "floor_plan__floor")
    if floor is not None:
        qs = qs.filter(space__floor=floor, floor_plan__floor=floor)
    return qs.order_by("floor_plan__floor__code", "id")


def floors_for_resident_company(company: ResidentCompany) -> list[Floor]:
    floor_ids = (
        Space.objects.filter(resident_id=company.pk)
        .values_list("floor_id", flat=True)
        .distinct()
    )
    return list(Floor.objects.filter(id__in=floor_ids).order_by("code"))


def resident_has_private_plan(company: ResidentCompany, floor: Floor) -> bool:
    """Safe private raster/mask is not available yet (no verified boundary polygons)."""
    return False


def bms_allowed_hosts() -> set[str]:
    raw = getattr(settings, "VENTILATION_BMS_ALLOWED_HOSTS", "") or ""
    if isinstance(raw, (list, tuple, set)):
        return {str(h).strip().lower() for h in raw if str(h).strip()}
    return {h.strip().lower() for h in str(raw).split(",") if h.strip()}


def validate_bms_control_url(url: str) -> tuple[bool, str]:
    """Accept only configured HTTPS provider hosts; reject credentials in URL."""
    url = (url or "").strip()
    if not url:
        return True, ""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False, "only_https"
    if parsed.username or parsed.password:
        return False, "credentials_in_url"
    host = (parsed.hostname or "").lower()
    allowed = bms_allowed_hosts()
    if not allowed:
        return False, "no_allowed_hosts"
    if host not in allowed:
        return False, "host_not_allowed"
    return True, ""


def resident_bms_launch_enabled() -> bool:
    return bool(getattr(settings, "VENTILATION_RESIDENT_BMS_LAUNCH_ENABLED", False))


def load_floor2_packaged() -> dict:
    payload = json.loads(PLACEMENTS_FILE.read_text(encoding="utf-8"))
    devices = payload.get("devices") or []
    if len(devices) != 72:
        raise ValueError(f"Expected 72 floor-2 placements, found {len(devices)}")
    left = sum(1 for d in devices if d["section"] == "left")
    centre = sum(1 for d in devices if d["section"] == "centre")
    right = sum(1 for d in devices if d["section"] == "right")
    if (left, centre, right) != (28, 13, 31):
        raise ValueError(f"Section counts {left}/{centre}/{right} != 28/13/31")
    return payload


@transaction.atomic
def import_floor2_plan(*, building: Building | None = None) -> dict:
    """Idempotent floor-2 import. Never overwrites operator-edited placements or mappings."""
    payload = load_floor2_packaged()
    if not BASE_IMAGE_FILE.is_file():
        raise FileNotFoundError(str(BASE_IMAGE_FILE))

    if building is None:
        building, _ = Building.objects.get_or_create(
            code="CP", defaults={"name": "City Point Business Center"}
        )
    floor, _ = Floor.objects.get_or_create(
        building=building,
        code=FLOOR2_CODE,
        defaults={"name": "2-ci mərtəbə"},
    )

    plan, created_plan = VentilationFloorPlan.objects.get_or_create(
        floor=floor,
        defaults={
            "title": "2-ci mərtəbə · Havalandırma",
            "width": int(payload["width"]),
            "height": int(payload["height"]),
            "source_key": FLOOR2_SOURCE_KEY,
            "is_active": True,
        },
    )
    if not plan.base_image:
        with BASE_IMAGE_FILE.open("rb") as fh:
            plan.base_image.save("floor-2-base.png", File(fh), save=False)
    plan.width = int(payload["width"])
    plan.height = int(payload["height"])
    plan.source_key = FLOOR2_SOURCE_KEY
    plan.title = plan.title or "2-ci mərtəbə · Havalandırma"
    plan.is_active = True
    plan.save()

    created = updated = skipped_edited = 0
    identity_fields = ("display_label", "equipment_code", "section", "is_active")
    for row in payload["devices"]:
        defaults = {
            "floor_plan": plan,
            "display_label": str(row["display_label"]),
            "equipment_code": str(row["equipment_code"]),
            "section": row["section"],
            "x": float(row["x"]),
            "y": float(row["y"]),
            "is_active": True,
        }
        obj = VentilationDevice.objects.filter(import_key=row["import_key"]).first()
        if obj is None:
            VentilationDevice.objects.create(import_key=row["import_key"], **defaults)
            created += 1
            continue
        if obj.placement_edited:
            changed = False
            for field in identity_fields:
                if getattr(obj, field) != defaults[field]:
                    setattr(obj, field, defaults[field])
                    changed = True
            if obj.floor_plan_id != plan.id:
                obj.floor_plan = plan
                changed = True
            if changed:
                obj.save()
                updated += 1
            else:
                skipped_edited += 1
            continue
        for field, value in defaults.items():
            setattr(obj, field, value)
        obj.save()
        updated += 1

    return {
        "plan_id": plan.pk,
        "floor_id": floor.pk,
        "created_plan": created_plan,
        "created_devices": created,
        "updated_devices": updated,
        "skipped_edited": skipped_edited,
        "total_devices": plan.devices.filter(is_active=True).count(),
        "mapping_audit": mapping_audit_for_floor(floor),
    }

"""Supply portal — Havalandırma floor viewer, company filter, BMS launch."""

from __future__ import annotations

import json

from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import DetailView, TemplateView

from apps.accounts.mixins import PermissionRequiredMixin, StaffRequiredMixin
from apps.core.portal_nav import normalize_portal_path
from apps.property.models import Floor, Space, VentilationDevice, VentilationFloorPlan
from apps.property.ventilation import (
    can_configure_ventilation_device,
    can_edit_ventilation_placement,
    can_view_ventilation,
    companies_on_floor,
    devices_for_staff_floor,
    mapping_audit_for_floor,
    validate_bms_control_url,
)


class VentilationAccessMixin(PermissionRequiredMixin, StaffRequiredMixin):
    """View access via property.asset.view or space.view (Supply already has both)."""

    permission_required = ("property.asset.view", "space.view")

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not can_view_ventilation(request.user):
            from django.core.exceptions import PermissionDenied

            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


def _parse_company_filter(request) -> int | None:
    raw = (request.GET.get("company") or "all").strip().lower()
    if raw in {"", "all", "0"}:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _staff_device_payload(device: VentilationDevice, *, floor_id: int, company_id: int | None):
    detail_url = reverse("erp:ventilation_device", kwargs={"pk": device.pk})
    launch_url = None
    if (device.bms_control_url or "").strip():
        launch_url = reverse("erp:ventilation_device_launch", kwargs={"pk": device.pk})
    return {
        "id": device.pk,
        "label": device.display_label,
        "code": device.equipment_code,
        "x": device.x,
        "y": device.y,
        "section": device.section,
        "service_kind": device.service_kind,
        "url": detail_url,
        "launch_url": launch_url,
        "has_bms": bool(launch_url),
        "company_id": company_id,
    }


class VentilationFloorListView(VentilationAccessMixin, TemplateView):
    template_name = "erp/ventilation_floors.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        floors = (
            Floor.objects.select_related("building", "ventilation_plan")
            .order_by("building__code", "code")
        )
        rows = []
        for floor in floors:
            plan = getattr(floor, "ventilation_plan", None)
            rows.append(
                {
                    "floor": floor,
                    "has_plan": bool(plan and plan.is_active and plan.base_image),
                    "device_count": (
                        plan.devices.filter(is_active=True).count() if plan else 0
                    ),
                }
            )
        ctx["page_title"] = _("Havalandırma")
        ctx["floor_rows"] = rows
        return ctx


class VentilationFloorPlanView(VentilationAccessMixin, DetailView):
    template_name = "erp/ventilation_floor_plan.html"
    context_object_name = "floor"
    pk_url_kwarg = "floor_id"

    def get_queryset(self):
        return Floor.objects.select_related("building", "ventilation_plan")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        floor = self.object
        plan = getattr(floor, "ventilation_plan", None)
        can_edit = can_edit_ventilation_placement(self.request.user)
        edit_mode = can_edit and self.request.GET.get("edit") == "1"
        company_id = None if edit_mode else _parse_company_filter(self.request)
        company_rows = companies_on_floor(floor) if plan else []
        if company_id is not None and not any(c["id"] == company_id for c in company_rows):
            company_id = None

        devices = []
        empty_filter = False
        if plan and plan.is_active:
            qs = devices_for_staff_floor(floor, company_id=company_id)
            devices = [
                _staff_device_payload(d, floor_id=floor.pk, company_id=company_id)
                for d in qs
            ]
            empty_filter = company_id is not None and len(devices) == 0

        selected_company = next((c for c in company_rows if c["id"] == company_id), None)
        audit = mapping_audit_for_floor(floor) if plan else None
        ctx.update(
            {
                "page_title": _("Havalandırma · %(floor)s")
                % {"floor": floor.name or floor.code},
                "plan": plan if plan and plan.is_active else None,
                "devices_json": devices,
                "can_edit_plan": can_edit,
                "edit_mode": edit_mode,
                "plan_width": plan.width if plan else 1760,
                "plan_height": plan.height if plan else 1036,
                "base_image_url": (
                    reverse("erp:ventilation_plan_image", kwargs={"floor_id": floor.pk})
                    if plan and plan.base_image
                    else ""
                ),
                "placement_save_url": reverse(
                    "erp:ventilation_placement_save", kwargs={"floor_id": floor.pk}
                ),
                "floors_list_url": reverse("erp:ventilation_floors"),
                "company_rows": company_rows,
                "selected_company_id": company_id,
                "selected_company": selected_company,
                "empty_company_filter": empty_filter,
                "mapping_audit": audit,
                "filter_all_count": (
                    plan.devices.filter(is_active=True).count() if plan else 0
                ),
            }
        )
        return ctx


class VentilationPlanImageView(VentilationAccessMixin, View):
    def get(self, request, floor_id):
        plan = get_object_or_404(
            VentilationFloorPlan.objects.select_related("floor"),
            floor_id=floor_id,
            is_active=True,
        )
        if not plan.base_image:
            raise Http404
        return FileResponse(plan.base_image.open("rb"), content_type="image/png")


class VentilationDeviceDetailView(VentilationAccessMixin, DetailView):
    template_name = "erp/ventilation_device_detail.html"
    model = VentilationDevice
    context_object_name = "device"

    def get_queryset(self):
        return VentilationDevice.objects.select_related(
            "floor_plan",
            "floor_plan__floor",
            "floor_plan__floor__building",
            "space",
            "space__resident",
        ).filter(is_active=True)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        device = self.object
        floor = device.floor_plan.floor
        plan_url = reverse("erp:ventilation_floor", kwargs={"floor_id": floor.pk})
        back = self.request.GET.get("from") or plan_url
        can_configure = can_configure_ventilation_device(self.request.user)
        spaces = Space.objects.filter(floor=floor).select_related("resident").order_by("code")
        ctx.update(
            {
                "page_title": _("Fankoil %(code)s") % {"code": device.equipment_code},
                "floor": floor,
                "plan_url": plan_url,
                "portal_back_override": normalize_portal_path(back) or plan_url,
                "can_configure_device": can_configure,
                "floor_spaces": spaces,
                "has_bms_url": bool((device.bms_control_url or "").strip()),
                "launch_url": (
                    reverse("erp:ventilation_device_launch", kwargs={"pk": device.pk})
                    if (device.bms_control_url or "").strip()
                    else ""
                ),
                "service_kind_choices": VentilationDevice.ServiceKind.choices,
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not can_configure_ventilation_device(request.user):
            messages.error(request, _("Bu əməliyyat üçün icazəniz yoxdur."))
            return redirect("erp:ventilation_device", pk=self.object.pk)

        kind = (request.POST.get("service_kind") or "").strip()
        space_id = (request.POST.get("space_id") or "").strip()
        bms_url = (request.POST.get("bms_control_url") or "").strip()
        notes = (request.POST.get("notes") or "").strip()

        if kind not in VentilationDevice.ServiceKind.values:
            messages.error(request, _("Xidmət növü yanlışdır."))
            return redirect("erp:ventilation_device", pk=self.object.pk)

        space = None
        if space_id:
            space = Space.objects.filter(
                pk=space_id, floor=self.object.floor_plan.floor
            ).first()
            if space is None:
                messages.error(request, _("Seçilmiş sahə bu mərtəbəyə aid deyil."))
                return redirect("erp:ventilation_device", pk=self.object.pk)

        if kind == VentilationDevice.ServiceKind.TENANT and space is None:
            messages.error(request, _("İcarəçi cihazı üçün sahə mütləqdir."))
            return redirect("erp:ventilation_device", pk=self.object.pk)
        if kind == VentilationDevice.ServiceKind.SHARED:
            space = None
        if kind == VentilationDevice.ServiceKind.UNMAPPED:
            space = None

        ok, reason = validate_bms_control_url(bms_url)
        if not ok:
            messages.error(
                request,
                _("Webservis URL qəbul edilmədi (%(reason)s).") % {"reason": reason},
            )
            return redirect("erp:ventilation_device", pk=self.object.pk)

        self.object.service_kind = kind
        self.object.space = space
        self.object.bms_control_url = bms_url
        self.object.notes = notes[:255]
        self.object.save(
            update_fields=[
                "service_kind",
                "space",
                "bms_control_url",
                "notes",
                "updated_at",
            ]
        )
        messages.success(request, _("Cihaz konfiqurasiyası yadda saxlanıldı."))
        return redirect("erp:ventilation_device", pk=self.object.pk)


class VentilationDeviceLaunchView(VentilationAccessMixin, View):
    """Recheck staff access, validate stored HTTPS destination, redirect."""

    def get(self, request, pk):
        device = get_object_or_404(
            VentilationDevice.objects.select_related("floor_plan"),
            pk=pk,
            is_active=True,
            floor_plan__is_active=True,
        )
        url = (device.bms_control_url or "").strip()
        if not url:
            messages.warning(request, _("İdarəetmə keçidi hələ əlavə edilməyib."))
            return redirect("erp:ventilation_device", pk=device.pk)
        ok, reason = validate_bms_control_url(url)
        if not ok:
            messages.error(
                request,
                _("İdarəetmə keçidi konfiqurasiya xətası (%(reason)s).")
                % {"reason": reason},
            )
            return redirect("erp:ventilation_device", pk=device.pk)
        return HttpResponseRedirect(url)


class VentilationPlacementSaveView(VentilationAccessMixin, View):
    """POST JSON: {devices:[{id,x,y}, ...]} — only for plan editors."""

    def post(self, request, floor_id):
        if not can_edit_ventilation_placement(request.user):
            return JsonResponse({"ok": False, "error": "forbidden"}, status=403)
        plan = get_object_or_404(VentilationFloorPlan, floor_id=floor_id, is_active=True)
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return JsonResponse({"ok": False, "error": "invalid_json"}, status=400)
        rows = payload.get("devices") or []
        if not isinstance(rows, list):
            return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)
        updated = 0
        for row in rows:
            try:
                pk = int(row["id"])
                x = float(row["x"])
                y = float(row["y"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (0 <= x <= plan.width and 0 <= y <= plan.height):
                continue
            n = (
                VentilationDevice.objects.filter(pk=pk, floor_plan=plan, is_active=True)
                .exclude(x=x, y=y)
                .update(x=x, y=y, placement_edited=True)
            )
            if n == 0:
                VentilationDevice.objects.filter(
                    pk=pk, floor_plan=plan, is_active=True
                ).update(placement_edited=True)
            else:
                updated += n
        return JsonResponse({"ok": True, "updated": updated})

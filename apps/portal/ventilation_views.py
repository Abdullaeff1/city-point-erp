"""Resident portal — company-scoped ventilation (private plan / device list)."""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.generic import TemplateView

from apps.accounts.mixins import ResidentPortalMixin
from apps.accounts.portal_scope import get_portal_scope
from apps.property.models import Floor, VentilationDevice
from apps.property.ventilation import (
    devices_for_resident_company,
    floors_for_resident_company,
    resident_bms_launch_enabled,
    resident_has_private_plan,
)
from apps.residents.models import ResidentCompany


def _resolve_resident_company(request, *, company_id: int | None = None) -> ResidentCompany | None:
    """Require an explicit single company; Hamısı must choose before a plan."""
    scope = get_portal_scope(request)
    eligible = set(getattr(request, "portal_company_ids", None) or [])
    if not eligible and scope:
        eligible = set(scope.company_ids)
    if company_id is not None:
        if company_id not in eligible:
            raise PermissionDenied
        return get_object_or_404(ResidentCompany, pk=company_id)
    if scope and scope.is_single and scope.single_company_id:
        return get_object_or_404(ResidentCompany, pk=scope.single_company_id)
    return None


class PortalVentilationIndexView(ResidentPortalMixin, TemplateView):
    template_name = "portal/ventilation_index.html"

    def get(self, request, *args, **kwargs):
        raw = (request.GET.get("company") or "").strip()
        chosen_id = int(raw) if raw.isdigit() else None
        company = _resolve_resident_company(request, company_id=chosen_id)
        if company is None:
            # Multi-company / Hamısı — ask which company plan to open.
            return super().get(request, *args, **kwargs)
        floors = floors_for_resident_company(company)
        if len(floors) == 1:
            return redirect(
                "portal:ventilation_floor",
                company_id=company.pk,
                floor_id=floors[0].pk,
            )
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        raw = (self.request.GET.get("company") or "").strip()
        chosen_id = int(raw) if raw.isdigit() else None
        company = _resolve_resident_company(self.request, company_id=chosen_id)
        scope = get_portal_scope(self.request)
        companies = []
        if company is None:
            ids = list(getattr(self.request, "portal_company_ids", None) or [])
            if not ids and scope:
                ids = list(scope.company_ids)
            companies = list(
                ResidentCompany.objects.filter(id__in=ids).order_by("name")
            )
        floors = floors_for_resident_company(company) if company else []
        ctx.update(
            {
                "page_title": _("Havalandırma"),
                "need_company_choice": company is None,
                "companies": companies,
                "company": company,
                "floors": floors,
                "scope_is_all": bool(scope and scope.is_all),
            }
        )
        return ctx


class PortalVentilationFloorView(ResidentPortalMixin, TemplateView):
    template_name = "portal/ventilation_floor.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        company = _resolve_resident_company(
            self.request, company_id=int(self.kwargs["company_id"])
        )
        floor = get_object_or_404(Floor, pk=self.kwargs["floor_id"])
        # Occupancy rechecked via resident FK on spaces for this floor.
        if not floor.spaces.filter(resident_id=company.pk).exists():
            raise PermissionDenied
        devices = list(devices_for_resident_company(company, floor=floor))
        has_private = resident_has_private_plan(company, floor)
        allow_launch = resident_bms_launch_enabled()
        rows = []
        for d in devices:
            rows.append(
                {
                    "device": d,
                    "has_bms": bool((d.bms_control_url or "").strip()),
                    "launch_allowed": False,  # pending Webservis resident auth confirmation
                }
            )
        ctx.update(
            {
                "page_title": _("Havalandırma · %(floor)s")
                % {"floor": floor.name or floor.code},
                "company": company,
                "floor": floor,
                "devices": rows,
                "has_private_plan": has_private,
                "resident_bms_enabled": allow_launch,
                "index_url": reverse("portal:ventilation"),
            }
        )
        return ctx


class PortalVentilationDeviceLaunchView(ResidentPortalMixin, TemplateView):
    """Resident BMS launch — disabled until provider confirms access model."""

    def get(self, request, *args, **kwargs):
        company = _resolve_resident_company(
            request, company_id=int(kwargs["company_id"])
        )
        device = get_object_or_404(
            VentilationDevice.objects.select_related("space", "floor_plan"),
            pk=kwargs["pk"],
            is_active=True,
        )
        # Must be mapped to this company's current space.
        if (
            device.service_kind != VentilationDevice.ServiceKind.TENANT
            or not device.space_id
            or device.space.resident_id != company.pk
        ):
            raise PermissionDenied
        if not resident_bms_launch_enabled():
            messages.warning(
                request,
                _("Rezident Webservis keçidi hələ aktiv deyil (provayder təsdiqi gözlənilir)."),
            )
            return redirect(
                "portal:ventilation_floor",
                company_id=company.pk,
                floor_id=device.floor_plan.floor_id,
            )
        raise Http404

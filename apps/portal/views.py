from datetime import timedelta
import json

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import FormView, ListView, TemplateView
from apps.accounts.mixins import ResidentChooserMixin, ResidentPortalMixin
from apps.accounts.models import Role
from apps.accounts.portal_scope import (
    MODE_ALL,
    MODE_SINGLE,
    clear_portal_scope,
    eligible_companies_for,
    get_portal_scope,
    resolve_write_company,
    set_portal_scope,
)
from apps.comms.announcements import announcements_for_user
from apps.comms.models import BuildingProcedure, Notification
from apps.core.services import DomainError
from apps.documents.models import Document
from apps.erp.forms import PortalTicketForm
from apps.reception.models import GuestVisit
from apps.reception.services import can_portal_checkout, portal_check_out_visit
from apps.residents.access import (
    access_range_bounds,
    build_employee_access_rows,
    employee_access_period_context,
    employee_attendance_days,
    employee_day_flaps,
    employee_roster_qs,
    parse_date,
)
from apps.residents.access_export import access_xlsx_http_response
from apps.property.models import Space
from apps.residents.models import ResidentCompany, ResidentEmployee
from apps.residents.services import create_employee_card_order
from apps.tickets.access import can_delete_ticket
from apps.tickets.models import CLOSED_STATUSES, OPEN_STATUSES, Ticket, TicketSubcategory
from apps.tickets.services import add_message, create_ticket_from_portal, delete_ticket


def _scope_ids(request) -> list[int]:
    ids = getattr(request, "portal_company_ids", None)
    if ids is not None:
        return list(ids)
    scope = get_portal_scope(request)
    return list(scope.company_ids) if scope else []


def _scope_mode(request) -> str | None:
    scope = getattr(request, "portal_scope", None) or get_portal_scope(request)
    return scope.mode if scope else None


def _primary_display_company(request):
    ids = _scope_ids(request)
    if not ids:
        return None
    if _scope_mode(request) == MODE_SINGLE and len(ids) == 1:
        return ResidentCompany.objects.filter(pk=ids[0]).first()
    return None


class ChooseCompaniesView(ResidentChooserMixin, View):
    template_name = "portal/choose_companies.html"

    def get(self, request):
        # Clear previous scope so protected pages cannot be used until a new choice is POSTed
        clear_portal_scope(request)
        companies = eligible_companies_for(request.user)
        return render(
            request,
            self.template_name,
            {
                "companies": companies,
            },
        )

    def post(self, request):
        companies = eligible_companies_for(request.user)
        eligible_ids = {c.pk for c in companies}
        choice = (request.POST.get("choice") or "").strip()
        clear_portal_scope(request)

        if choice == "all":
            if len(companies) < 2:
                messages.error(request, _("Hamısı seçimi üçün ən azı iki şirkət lazımdır."))
                return render(request, self.template_name, {"companies": companies})
            set_portal_scope(request, MODE_ALL, [c.pk for c in companies])
            return redirect("portal:home")

        try:
            company_id = int(choice)
        except (TypeError, ValueError):
            messages.error(request, _("Şirkət seçin."))
            return render(request, self.template_name, {"companies": companies})

        if company_id not in eligible_ids:
            messages.error(request, _("Bu şirkətə icazəniz yoxdur."))
            return render(request, self.template_name, {"companies": companies})

        set_portal_scope(request, MODE_SINGLE, [company_id])
        return redirect("portal:home")


class HomeView(ResidentPortalMixin, TemplateView):
    template_name = "portal/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ids = _scope_ids(self.request)
        tickets = Ticket.objects.filter(company_id__in=ids) if ids else Ticket.objects.none()
        spaces = list(
            Space.objects.filter(resident_id__in=ids).select_related("floor", "resident")
        ) if ids else []
        active = tickets.filter(status__in=OPEN_STATUSES)
        latest = active.select_related("category").order_by("-updated_at", "-pk").first()
        company = _primary_display_company(self.request)
        ctx.update(
            {
                "company": company,
                "portal_scope_all": _scope_mode(self.request) == MODE_ALL,
                "portal_company_count": len(ids),
                "spaces": spaces,
                "featured_space": spaces[0] if spaces else None,
                "open_tickets": active,
                "recent_tickets": tickets.select_related("company", "category")[:6],
                "latest_ticket": latest,
                "announcements": announcements_for_user(
                    self.request.user, company_ids=ids
                )[:4],
            }
        )
        return ctx


class CompanyProfileView(ResidentPortalMixin, TemplateView):
    template_name = "portal/company_profile.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["companies"] = ResidentCompany.objects.filter(
            pk__in=_scope_ids(self.request), is_internal=False
        ).order_by("name")
        return ctx


class SpacesView(ResidentPortalMixin, TemplateView):
    template_name = "portal/spaces.html"

    def get_context_data(self, **kwargs):
        from collections import defaultdict

        from apps.residents.lease_dates import parking_for_company_ids

        ctx = super().get_context_data(**kwargs)
        ids = _scope_ids(self.request)
        spaces = list(
            Space.objects.filter(resident_id__in=ids).select_related("floor", "resident")
            if ids
            else []
        )
        parking = parking_for_company_ids(ids)
        by_space: dict[int, list] = defaultdict(list)
        unlinked_by_company: dict[int, list] = defaultdict(list)
        for p in parking:
            if p.space_id:
                by_space[p.space_id].append(p)
            elif p.party and p.party.legacy_resident_company_id:
                unlinked_by_company[p.party.legacy_resident_company_id].append(p)

        # Single-office company: unlinked parking attaches to that office.
        company_spaces: dict[int, list] = defaultdict(list)
        for s in spaces:
            company_spaces[s.resident_id].append(s)
        for company_id, rows in unlinked_by_company.items():
            offices = company_spaces.get(company_id) or []
            if len(offices) == 1:
                by_space[offices[0].pk].extend(rows)

        ctx["space_cards"] = [
            {"space": s, "parking": by_space.get(s.pk, [])} for s in spaces
        ]
        ctx["spaces"] = spaces
        ctx["show_company_column"] = _scope_mode(self.request) == MODE_ALL or len(ids) > 1
        return ctx


class SpaceDetailView(ResidentPortalMixin, TemplateView):
    """Resident space card — same tabs as ERP, scoped to portal companies."""

    template_name = "portal/space_detail.html"

    def get_space(self):
        ids = _scope_ids(self.request)
        if not ids:
            raise PermissionDenied
        return get_object_or_404(
            Space.objects.select_related("floor", "resident"),
            code=self.kwargs["code"],
            resident_id__in=ids,
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        space = self.get_space()
        tab = self.request.GET.get("tab") or "overview"
        allowed_tabs = {
            "overview",
            "tickets",
            "documents",
            "employees",
            "assets",
            "dwg",
            "technical_plan",
        }
        if tab not in allowed_tabs:
            tab = "overview"
        company_tickets = Ticket.objects.filter(company_id=space.resident_id, space=space)
        from apps.property.models import (
            SpaceDrawingAccessRequest,
            SpaceDrawingAccessStatus,
            SpaceDrawingKind,
        )

        drawings = list(space.drawings.all())
        dxf = [d for d in drawings if d.kind == SpaceDrawingKind.DXF]
        plans = [d for d in drawings if d.kind == SpaceDrawingKind.TECHNICAL_PLAN]
        latest_by_drawing = {}
        for r in SpaceDrawingAccessRequest.objects.filter(
            user=self.request.user, drawing__space=space
        ).order_by("-created_at"):
            if r.drawing_id not in latest_by_drawing:
                latest_by_drawing[r.drawing_id] = r

        def annotate(rows):
            out = []
            for d in rows:
                r = latest_by_drawing.get(d.pk)
                can_dl = bool(r and r.is_download_allowed)
                out.append(
                    {
                        "drawing": d,
                        "request": r,
                        "can_download": can_dl,
                        "pending": bool(r and r.status == SpaceDrawingAccessStatus.PENDING),
                    }
                )
            return out

        ctx.update(
            {
                "space": space,
                "tab": tab,
                "open_tickets": company_tickets.filter(status__in=OPEN_STATUSES),
                "all_tickets": company_tickets.select_related("category")[:20],
                "assets": space.assets.all(),
                "documents": space.documents.filter(visible_to_resident=True).exclude(file=""),
                "employees": (
                    space.resident.employees.filter(is_active=True)
                    if space.resident_id
                    else ResidentEmployee.objects.none()
                ),
                "dxf_rows": annotate(dxf),
                "plan_rows": annotate(plans),
            }
        )
        return ctx


class PortalDrawingAccessRequestView(ResidentPortalMixin, View):
    def post(self, request, pk):
        ids = _scope_ids(request)
        from apps.property.drawings import request_drawing_access
        from apps.property.models import SpaceDrawing

        drawing = get_object_or_404(
            SpaceDrawing.objects.select_related("space"),
            pk=pk,
            space__resident_id__in=ids,
        )
        request_drawing_access(user=request.user, drawing=drawing)
        messages.success(request, _("İcazə sorğusu göndərildi."))
        tab = "dwg" if drawing.kind == "dxf" else "technical_plan"
        return redirect(f"{reverse('portal:space_detail', kwargs={'code': drawing.space.code})}?tab={tab}")


class PortalDrawingDownloadView(ResidentPortalMixin, View):
    def get(self, request, pk):
        ids = _scope_ids(request)
        from apps.property.drawings import user_may_download_drawing
        from apps.property.models import SpaceDrawing
        import mimetypes

        drawing = get_object_or_404(
            SpaceDrawing.objects.select_related("space"),
            pk=pk,
            space__resident_id__in=ids,
        )
        if not user_may_download_drawing(request.user, drawing):
            raise PermissionDenied(_("İcazə müddəti bitib və ya təsdiq olunmayıb."))
        if not drawing.file:
            raise PermissionDenied
        from django.http import FileResponse

        filename = drawing.original_name or drawing.file.name.rsplit("/", 1)[-1]
        content_type = drawing.content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        return FileResponse(
            drawing.file.open("rb"),
            as_attachment=True,
            filename=filename,
            content_type=content_type,
        )


class RequestCreateView(ResidentPortalMixin, FormView):
    template_name = "portal/request_new.html"
    form_class = PortalTicketForm

    def _card_order_intent(self) -> bool:
        return (self.request.GET.get("intent") or self.request.POST.get("intent") or "") == "card_order"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        ids = _scope_ids(self.request)
        mode = _scope_mode(self.request)
        kwargs["companies"] = ResidentCompany.objects.filter(id__in=ids).order_by("name")
        kwargs["require_company"] = mode == MODE_ALL
        if mode == MODE_SINGLE and len(ids) == 1:
            kwargs["company"] = ResidentCompany.objects.filter(pk=ids[0]).first()
        return kwargs

    def get_initial(self):
        from apps.tickets.models import TicketType

        initial = super().get_initial()
        if not self._card_order_intent():
            return initial
        sub = (
            TicketSubcategory.objects.select_related("category")
            .filter(slug="card-order", category__slug="security", is_active=True)
            .first()
        )
        if not sub:
            return initial
        initial["ticket_type"] = TicketType.SERVICE_REQUEST
        initial["category"] = sub.category_id
        initial["subcategory"] = sub.pk
        initial["access_level"] = "1"
        # Space auto-fill when exactly one space in scope company
        ids = _scope_ids(self.request)
        mode = _scope_mode(self.request)
        company = None
        if mode == MODE_SINGLE and len(ids) == 1:
            company = ResidentCompany.objects.filter(pk=ids[0]).first()
        if company:
            spaces = list(Space.objects.filter(resident=company).order_by("code")[:2])
            if len(spaces) == 1:
                initial["space"] = spaces[0].pk
        return initial

    def get_context_data(self, **kwargs):
        from apps.tickets.taxonomy_map import type_category_map_payload

        ctx = super().get_context_data(**kwargs)
        mapping = {
            str(s.id): {
                "category_id": s.category_id,
                "name": s.name,
                "sort": s.sort_order,
                "slug": s.slug,
            }
            for s in TicketSubcategory.objects.filter(is_active=True)
            .order_by("sort_order", "name")
            .only("id", "category_id", "name", "sort_order", "slug")
        }
        ctx["subcategory_map_json"] = json.dumps(mapping, ensure_ascii=False)
        ctx["type_category_map"] = type_category_map_payload()
        ctx["portal_scope_all"] = _scope_mode(self.request) == MODE_ALL
        ctx["card_order_intent"] = self._card_order_intent()
        prefill = None
        if self._card_order_intent():
            sub = (
                TicketSubcategory.objects.select_related("category")
                .filter(slug="card-order", category__slug="security", is_active=True)
                .first()
            )
            if sub:
                from apps.tickets.models import TicketType

                prefill = {
                    "ticket_type": TicketType.SERVICE_REQUEST,
                    "category_id": sub.category_id,
                    "subcategory_id": sub.pk,
                    "category_slug": "security",
                    "subcategory_slug": "card-order",
                }
        ctx["card_order_prefill"] = prefill
        return ctx

    def form_valid(self, form):
        company, err = resolve_write_company(
            self.request, form.cleaned_data.get("company").pk if form.cleaned_data.get("company") else None
        )
        if err or not company:
            form.add_error("company" if "company" in form.fields else None, err or _("Şirkət seçin."))
            return self.form_invalid(form)
        space = form.cleaned_data.get("space")
        if space and space.resident_id != company.id:
            form.add_error("space", _("Sahə seçilmiş şirkətə aid deyil."))
            return self.form_invalid(form)

        subcategory = form.cleaned_data["subcategory"]
        if subcategory and subcategory.slug == "card-order":
            if company.is_internal:
                form.add_error(None, _("Bu hesab üçün kart sifarişi edilə bilməz."))
                return self.form_invalid(form)
            try:
                employee, ticket = create_employee_card_order(
                    company=company,
                    requester=self.request.user,
                    full_name=form.cleaned_data["full_name"],
                    id_document=form.cleaned_data["id_document"],
                    access_level=form.cleaned_data["access_level"],
                    space=space,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
                return self.form_invalid(form)
            messages.success(
                self.request,
                _("“%(name)s” üçün kart sifarişi təhlükəsizliyə göndərildi (%(code)s).")
                % {"name": employee.full_name, "code": ticket.code},
            )
            return redirect("portal:request_detail", code=ticket.code)

        ticket = create_ticket_from_portal(
            company=company,
            requester=self.request.user,
            ticket_type=form.cleaned_data["ticket_type"],
            category=form.cleaned_data["category"],
            subcategory=subcategory,
            description=form.cleaned_data["description"],
            space=space,
            priority_suggestion=form.cleaned_data.get("resident_priority_suggestion") or "",
        )
        photo = form.cleaned_data.get("photo")
        if photo:
            from apps.documents.ticket_bridge import register_ticket_attachment

            register_ticket_attachment(
                ticket=ticket,
                upload=photo,
                actor=self.request.user,
                visible_to_resident=True,
            )
        return redirect("portal:request_detail", code=ticket.code)


class RequestListView(ResidentPortalMixin, ListView):
    template_name = "portal/request_list.html"
    context_object_name = "tickets"

    def get_queryset(self):
        ids = _scope_ids(self.request)
        if not ids:
            return Ticket.objects.none()
        qs = Ticket.objects.filter(company_id__in=ids).select_related("company", "category", "space")
        if self.kwargs.get("scope") == "active":
            qs = qs.filter(status__in=OPEN_STATUSES)
        elif self.kwargs.get("scope") == "history":
            qs = qs.filter(status__in=CLOSED_STATUSES)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["show_company_column"] = _scope_mode(self.request) == MODE_ALL
        return ctx


class RequestDetailView(ResidentPortalMixin, TemplateView):
    template_name = "portal/request_detail.html"

    def get_ticket(self):
        ids = _scope_ids(self.request)
        return get_object_or_404(
            Ticket.objects.prefetch_related("attachments").select_related("company", "space"),
            code=self.kwargs["code"],
            company_id__in=ids,
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ticket = self.get_ticket()
        ctx["ticket"] = ticket
        ids = _scope_ids(self.request)
        ctx["can_delete"] = can_delete_ticket(self.request.user, ticket, company_ids=ids)
        return ctx

    def post(self, request, *args, **kwargs):
        ticket = self.get_ticket()
        action = request.POST.get("action")
        if action == "delete":
            try:
                ids = _scope_ids(request)
                code = delete_ticket(ticket, actor=request.user, company_ids=ids)
                messages.success(request, _("%(code)s silindi.") % {"code": code})
                return redirect("portal:requests_active")
            except DomainError as exc:
                messages.error(request, str(exc))
                return redirect("portal:request_detail", code=ticket.code)
        body = request.POST.get("body", "").strip()
        if body:
            add_message(ticket, request.user, body, "Siz")
        return redirect("portal:request_detail", code=ticket.code)


class AlertsView(ResidentPortalMixin, TemplateView):
    template_name = "portal/alerts.html"


    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        from apps.comms.links import user_notifications

        ids = _scope_ids(self.request)
        ctx["notifications"] = user_notifications(user, namespace="portal", company_ids=ids, limit=None)
        Notification.objects.filter(user=user, is_read=False, pk__in=[n.pk for n in ctx["notifications"]]).update(is_read=True)
        ctx["history"] = Ticket.objects.filter(company_id__in=ids, status__in=CLOSED_STATUSES)
        ctx["unread_alerts"] = 0
        return ctx


class EmployeeAccessView(ResidentPortalMixin, TemplateView):
    template_name = "portal/employees.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ids = _scope_ids(self.request)
        companies = list(ResidentCompany.objects.filter(id__in=ids, is_internal=False))
        if not companies:
            ctx.update(
                {
                    "rows": [],
                    "inside": 0,
                    "left": 0,
                    "present": 0,
                    "roster": "active",
                    "today": timezone.localdate(),
                    "selected_date": timezone.localdate(),
                    "is_today": True,
                    "export_preset": "month",
                    "export_from": timezone.localdate().replace(day=1),
                    "export_to": timezone.localdate(),
                    "show_company_column": False,
                    "can_add_employee": False,
                }
            )
            return ctx
        today = timezone.localdate()
        selected_date = parse_date(self.request.GET.get("date"), today)
        base = (
            ResidentEmployee.objects.filter(company_id__in=[c.pk for c in companies])
            .select_related("company")
            .order_by("company__name", "full_name")
        )
        employees, roster = employee_roster_qs(base, self.request.GET.get("roster"))
        rows, inside, left, present = build_employee_access_rows(employees, selected_date)
        export_preset, export_from, export_to = access_range_bounds(
            self.request, default_preset="month"
        )
        if "range" not in self.request.GET:
            export_preset = "month"
            export_from = today.replace(day=1)
            export_to = today
        pending_ids = set(
            Ticket.objects.filter(
                company_id__in=[c.pk for c in companies],
                subcategory__slug="card-order",
                status__in=OPEN_STATUSES,
                related_employee_id__isnull=False,
            ).values_list("related_employee_id", flat=True)
        )
        for row in rows:
            emp = row["employee"]
            row["card_pending"] = (not emp.card_number) and (emp.pk in pending_ids)
        ctx.update(
            {
                "rows": rows,
                "inside": inside,
                "left": left,
                "present": present,
                "roster": roster,
                "today": today,
                "selected_date": selected_date,
                "is_today": selected_date == today,
                "can_add_employee": True,
                "export_preset": export_preset,
                "export_from": export_from,
                "export_to": export_to,
                "show_company_column": _scope_mode(self.request) == MODE_ALL or len(companies) > 1,
                "export_companies": companies,
            }
        )
        return ctx


class EmployeesAccessExportView(ResidentPortalMixin, View):
    """Download company (or one employee) attendance as Excel for the selected range."""

    def get(self, request, pk=None):
        ids = _scope_ids(request)
        if not ids:
            raise PermissionDenied
        preset, date_from, date_to = access_range_bounds(request, default_preset="month")
        employee = None
        if pk is not None:
            employee = get_object_or_404(
                ResidentEmployee,
                pk=pk,
                company_id__in=ids,
                company__is_internal=False,
            )
            company = employee.company
        else:
            company_id = request.GET.get("company")
            if company_id:
                try:
                    cid = int(company_id)
                except (TypeError, ValueError):
                    raise PermissionDenied
                if cid not in ids:
                    raise PermissionDenied
                company = get_object_or_404(ResidentCompany, pk=cid, is_internal=False)
            elif _scope_mode(request) == MODE_SINGLE and len(ids) == 1:
                company = get_object_or_404(ResidentCompany, pk=ids[0], is_internal=False)
            else:
                messages.error(request, _("Export üçün şirkət seçin."))
                return redirect("portal:employees")
        roster = (request.GET.get("roster") or "active").strip().lower()
        return access_xlsx_http_response(
            company,
            date_from,
            date_to,
            employee=employee,
            roster=roster,
        )


class EmployeeCreateView(ResidentPortalMixin, View):
    """A.3: legacy URL → ticket create with card-order prefill (no separate section)."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not request.user.can_access_portal():
            raise PermissionDenied
        from apps.accounts.models import Role
        from apps.accounts.portal_scope import eligible_companies_for, require_portal_scope

        if request.user.role == Role.RESIDENT_USER:
            if not eligible_companies_for(request.user):
                raise PermissionDenied(_("Rezident şirkəti təyin olunmayıb və ya portal bağlıdır."))
            redir = require_portal_scope(request)
            if redir is not None:
                return redir
        else:
            require_portal_scope(request)

        ids = _scope_ids(request)
        companies = ResidentCompany.objects.filter(id__in=ids, is_internal=False)
        if not companies.exists():
            messages.error(request, _("Bu hesab üçün kart sifarişi edilə bilməz."))
            return redirect("portal:home")
        return redirect(f"{reverse('portal:request_new')}?intent=card_order")


class EmployeeAccessDetailView(ResidentPortalMixin, TemplateView):
    template_name = "portal/employee_access_detail.html"

    def get_employee(self):
        ids = _scope_ids(self.request)
        return get_object_or_404(
            ResidentEmployee,
            pk=self.kwargs["pk"],
            company_id__in=ids,
            company__is_internal=False,
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        employee = self.get_employee()
        period = employee_access_period_context(employee, self.request, default_preset="today")
        ctx.update(
            {
                "employee": employee,
                **period,
                "list_url_name": "portal:employees",
                "detail_url_name": "portal:employee_access_detail",
            }
        )
        return ctx


class GuestsView(ResidentPortalMixin, FormView):
    template_name = "portal/guests.html"
    form_class = None  # set in get_form_class

    def get_form_class(self):
        from apps.erp.forms import PortalGuestForm

        return PortalGuestForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        ids = _scope_ids(self.request)
        mode = _scope_mode(self.request)
        kwargs["companies"] = ResidentCompany.objects.filter(id__in=ids).order_by("name")
        kwargs["require_company"] = mode == MODE_ALL
        if mode == MODE_SINGLE and len(ids) == 1:
            kwargs["company"] = ResidentCompany.objects.filter(pk=ids[0]).first()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ids = _scope_ids(self.request)
        today = timezone.localdate()
        raw_from = (self.request.GET.get("from") or "").strip()
        raw_to = (self.request.GET.get("to") or "").strip()
        if raw_from or raw_to:
            date_from = parse_date(raw_from, today - timedelta(days=29))
            date_to = parse_date(raw_to, today)
            if date_from > date_to:
                date_from, date_to = date_to, date_from
            span = (date_to - date_from).days + 1
            days = max(1, min(span, 365))
        else:
            try:
                days = int(self.request.GET.get("days") or 30)
            except (TypeError, ValueError):
                days = 30
            days = max(1, min(days, 365))
            date_to = today
            date_from = today - timedelta(days=days - 1)
        ctx["guest_days"] = days
        ctx["guest_from"] = date_from
        ctx["guest_to"] = date_to
        ctx["show_company_column"] = _scope_mode(self.request) == MODE_ALL
        ctx["show_overdue_only"] = (self.request.GET.get("overdue") or "") == "1"
        from apps.reception.services import (
            is_portal_checkout_overdue,
            portal_cardless_overdue_queryset,
        )

        visits_qs = GuestVisit.objects.filter(
            company_id__in=ids, scheduled_for__range=(date_from, date_to)
        ).select_related(
            "guest", "host", "floor", "space", "visit_type", "visitor_access", "company"
        )
        if ctx["show_overdue_only"]:
            overdue_ids = portal_cardless_overdue_queryset().filter(company_id__in=ids).values("pk")
            visits_qs = visits_qs.filter(pk__in=overdue_ids)
        visits_qs = visits_qs.order_by("-scheduled_for", "-id")
        page = Paginator(visits_qs, 50).get_page(self.request.GET.get("page"))
        ctx["page_obj"] = page
        from apps.reception.services import apply_visit_focus, parse_focus_visit_id

        visits, focus_ctx = apply_visit_focus(
            page.object_list,
            visit_id=parse_focus_visit_id(self.request.GET.get("visit")),
            company_ids=ids,
        )
        for v in visits:
            v.portal_can_checkout = can_portal_checkout(v, company=v.company)
            v.portal_checkout_overdue = is_portal_checkout_overdue(v)
        ctx["visits"] = visits
        ctx.update(focus_ctx)
        return ctx

    def form_valid(self, form):
        from apps.reception.services import pre_register_visit

        company, err = resolve_write_company(
            self.request,
            form.cleaned_data.get("company").pk if form.cleaned_data.get("company") else None,
        )
        if err or not company:
            form.add_error("company" if "company" in form.fields else None, err or _("Şirkət seçin."))
            return self.form_invalid(form)
        host = form.cleaned_data.get("host")
        space = form.cleaned_data.get("space")
        if host and host.company_id != company.id:
            form.add_error("host", _("Host seçilmiş şirkətə aid deyil."))
            return self.form_invalid(form)
        if space and space.resident_id != company.id:
            form.add_error("space", _("Sahə seçilmiş şirkətə aid deyil."))
            return self.form_invalid(form)
        visit = pre_register_visit(
            company=company,
            first_name=form.cleaned_data["first_name"],
            last_name=form.cleaned_data["last_name"],
            email=form.cleaned_data.get("email") or "",
            phone=form.cleaned_data.get("phone") or "",
            host=host,
            space=space,
            location_note=form.cleaned_data.get("location_note") or "",
            visit_type=form.cleaned_data.get("visit_type"),
            portal_user=self.request.user,
        )
        if form.cleaned_data.get("expected_arrival"):
            visit.expected_arrival = form.cleaned_data["expected_arrival"]
            visit.scheduled_for = form.cleaned_data["expected_arrival"].date()
            visit.save(update_fields=["expected_arrival", "scheduled_for", "updated_at"])
        return redirect("portal:guests")


class GuestCheckoutView(ResidentPortalMixin, View):
    def post(self, request, pk):
        ids = _scope_ids(request)
        visit = get_object_or_404(
            GuestVisit.objects.select_related("guest", "visitor_access", "company"),
            pk=pk,
            company_id__in=ids,
        )
        raw_departed = (request.POST.get("departed_at") or "").strip()
        departed_at = None
        if raw_departed:
            from django.utils.dateparse import parse_datetime

            departed_at = parse_datetime(raw_departed)
            if departed_at is None:
                messages.error(request, _("Çıxış vaxtı düzgün deyil."))
                qs = request.GET.urlencode()
                if qs:
                    return redirect(f"{reverse('portal:guests')}?{qs}")
                return redirect("portal:guests")
        try:
            portal_check_out_visit(
                visit,
                actor=request.user,
                company=visit.company,
                departed_at=departed_at,
            )
            messages.success(request, _("Çıxış qeydə alındı."))
        except DomainError as exc:
            messages.error(request, str(exc))
        # Preserve date filters / pagination context across checkout
        qs = request.GET.urlencode()
        if qs:
            return redirect(f"{reverse('portal:guests')}?{qs}")
        return redirect("portal:guests")


class AnnouncementsView(ResidentPortalMixin, ListView):
    template_name = "portal/announcements.html"
    context_object_name = "announcements"

    def get_queryset(self):
        return announcements_for_user(
            self.request.user, company_ids=_scope_ids(self.request)
        ).prefetch_related("attachments")


class AnnouncementAttachmentDownloadView(ResidentPortalMixin, View):
    """Authenticated download for private announcement attachments (no public .url)."""

    def get(self, request, pk):
        import mimetypes

        from django.http import FileResponse, Http404

        from apps.comms.models import AnnouncementAttachment

        att = get_object_or_404(
            AnnouncementAttachment.objects.select_related("announcement"),
            pk=pk,
        )
        visible = announcements_for_user(
            request.user, company_ids=_scope_ids(request)
        ).filter(pk=att.announcement_id)
        if not visible.exists():
            raise PermissionDenied(_("Bu elan faylına giriş icazəniz yoxdur."))
        if not att.file:
            raise Http404()
        filename = att.display_name or att.file.name.rsplit("/", 1)[-1]
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        return FileResponse(
            att.file.open("rb"),
            as_attachment=True,
            filename=filename,
            content_type=content_type,
        )


class DocumentsView(ResidentPortalMixin, ListView):
    template_name = "portal/documents.html"
    context_object_name = "documents"

    def get_queryset(self):
        from apps.residents.permissions import portal_document_qs_for_request

        return portal_document_qs_for_request(self.request)


def _portal_invoice_qs(request):
    """Issued/paid invoices for companies in the current portal scope."""
    from apps.billing.models import Invoice, InvoiceStatus
    from apps.parties.models import Party

    ids = _scope_ids(request)
    parties = Party.objects.filter(legacy_resident_company_id__in=ids)
    mark_statuses = (InvoiceStatus.ISSUED, InvoiceStatus.OVERDUE, InvoiceStatus.PAID)
    return Invoice.objects.filter(party__in=parties, status__in=mark_statuses)


def _portal_document_file(document):
    """File a resident may download: the explicitly shared version.

    Documents created before explicit sharing (no ``portal_shared_version``) keep serving their
    current file; once a version is shared, draft replacements are never exposed.
    """
    from apps.documents.services import DocumentService

    if document.portal_shared_version_id:
        return DocumentService.current_portal_file(document)
    return document.file or None


def _official_invoice_document(invoice, company_ids: list[int]):
    """Portal-visible document attached to an issued invoice (Finance-shared version)."""
    from apps.documents.models import Document, DocumentSensitivity

    inv_company = getattr(
        getattr(invoice, "party", None), "legacy_resident_company_id", None
    )
    if inv_company not in company_ids:
        return None
    candidates = (
        Document.objects.filter(
            invoice=invoice,
            visible_to_resident=True,
            sensitivity=DocumentSensitivity.PUBLIC_RESIDENT,
        )
        .exclude(document_type__code="payment_instruction")
        .select_related("portal_shared_version")
        .order_by("-published_at", "-id")
    )
    for doc in candidates:
        if _portal_document_file(doc):
            return doc
    return None


class InvoicesView(ResidentPortalMixin, TemplateView):
    """Resident AR / debt (issued invoices for scoped companies)."""

    template_name = "portal/invoices.html"

    def get_context_data(self, **kwargs):
        from decimal import Decimal

        from apps.billing.models import InvoiceStatus
        from apps.billing.services import invoice_balance

        ctx = super().get_context_data(**kwargs)
        invoices = (
            _portal_invoice_qs(self.request)
            .select_related("party", "lease")
            .prefetch_related("payments", "charges")
            .order_by("-issue_date", "-id")
        )
        today = timezone.localdate()
        rows = []
        totals = {}
        for inv in invoices.iterator(chunk_size=200):
            currency = inv.currency or "AZN"
            amounts = totals.setdefault(currency, {"open": Decimal("0"), "overdue": Decimal("0")})
            bal = invoice_balance(inv)
            paid = (inv.total or Decimal("0")) - bal
            period_starts = [
                c.period_start for c in inv.charges.all() if c.period_start
            ]
            period_label = ""
            if period_starts:
                earliest = min(period_starts)
                period_label = earliest.strftime("%Y-%m")
            is_overdue = inv.status == InvoiceStatus.OVERDUE or (
                inv.status == InvoiceStatus.ISSUED
                and inv.due_date
                and inv.due_date < today
                and bal > 0
            )
            rows.append(
                {
                    "invoice": inv,
                    "balance": bal,
                    "paid": paid,
                    "period_label": period_label,
                    "is_overdue": is_overdue,
                    "company_name": inv.party.display_name if inv.party_id else "",
                    "currency": inv.currency or "AZN",
                }
            )
            if inv.status in (InvoiceStatus.ISSUED, InvoiceStatus.OVERDUE) and bal > 0:
                amounts["open"] += bal
                if is_overdue:
                    amounts["overdue"] += bal
        totals.setdefault("AZN", {"open": Decimal("0"), "overdue": Decimal("0")})
        page = Paginator(rows, 50).get_page(self.request.GET.get("page"))
        ctx["invoice_rows"] = page.object_list
        ctx["page_obj"] = page
        ctx["currency_totals"] = totals
        ctx["open_total"] = totals["AZN"]["open"]
        ctx["overdue_total"] = totals["AZN"]["overdue"]
        return ctx


class InvoiceDetailView(ResidentPortalMixin, TemplateView):
    """Read-only invoice detail: lines + confirmed payments (not official PDF)."""

    template_name = "portal/invoice_detail.html"

    def get_invoice(self):
        return get_object_or_404(
            _portal_invoice_qs(self.request)
            .select_related("party", "lease")
            .prefetch_related("lines", "payments", "charges"),
            code=self.kwargs["code"],
        )

    def get_context_data(self, **kwargs):
        from apps.billing.services import invoice_balance, invoice_vat_summary

        ctx = super().get_context_data(**kwargs)
        inv = self.get_invoice()
        official = _official_invoice_document(inv, _scope_ids(self.request))
        company_id = getattr(inv.party, "legacy_resident_company_id", None)
        ctx.update(
            {
                "invoice": inv,
                "balance": invoice_balance(inv),
                "vat_summary": invoice_vat_summary(inv),
                "official_document": official,
                "has_official_pdf": official is not None,
                "payment_evidence": inv.payment_evidence.filter(
                    company_id__in=_scope_ids(self.request)
                ).select_related("payment"),
                "can_upload_payment_instruction": bool(
                    company_id
                    and self.request.user.role == Role.RESIDENT_USER
                    and inv.status in ("issued", "overdue")
                ),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        """Resident uploads a payment instruction — an evidence claim, never a payment."""
        from apps.accounts.portal_scope import company_in_scope
        from apps.billing.evidence_services import resident_upload_payment_instruction

        inv = self.get_invoice()
        if request.POST.get("action") != "upload_payment_instruction":
            messages.error(request, _("Naməlum əməliyyat."))
            return redirect("portal:invoice_detail", code=inv.code)
        company_id = getattr(inv.party, "legacy_resident_company_id", None)
        upload = request.FILES.get("file")
        if not upload:
            messages.error(request, _("Fayl seçin."))
        elif not company_in_scope(request, company_id):
            messages.error(request, _("Bu şirkətə icazəniz yoxdur."))
        else:
            company = ResidentCompany.objects.filter(pk=company_id).first()
            try:
                resident_upload_payment_instruction(inv, upload, request.user, company)
                messages.success(
                    request,
                    _("Ödəniş sənədi göndərildi. Mühasib yoxlayana qədər faktura qalığı dəyişmir."),
                )
            except (DomainError, ValidationError) as exc:
                messages.error(
                    request,
                    "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc),
                )
        return redirect("portal:invoice_detail", code=inv.code)


class InvoiceOfficialDownloadView(ResidentPortalMixin, View):
    """Serve Finance-attached official invoice PDF only — no generated layout."""

    def get(self, request, code):
        import mimetypes

        from django.http import FileResponse, Http404

        inv = get_object_or_404(_portal_invoice_qs(request), code=code)
        doc = _official_invoice_document(inv, _scope_ids(request))
        file_field = _portal_document_file(doc) if doc is not None else None
        if not file_field:
            raise Http404(_("Rəsmi faktura PDF əlavə olunmayıb."))
        filename = file_field.name.rsplit("/", 1)[-1]
        content_type = (
            mimetypes.guess_type(filename)[0]
            or doc.content_type
            or "application/pdf"
        )
        return FileResponse(
            file_field.open("rb"),
            as_attachment=True,
            filename=filename,
            content_type=content_type,
        )


class DocumentDownloadView(ResidentPortalMixin, View):
    def get(self, request, pk):
        import mimetypes

        from django.http import FileResponse, Http404

        from apps.documents.models import DocumentSensitivity
        from apps.residents.permissions import user_can_access_portal_document_in_scope

        ids = _scope_ids(request)
        document = get_object_or_404(Document, pk=pk)
        if not user_can_access_portal_document_in_scope(request.user, document, ids):
            raise PermissionDenied(_("Bu sənədə giriş icazəniz yoxdur."))
        # Portal: require BOTH public_resident sensitivity AND visible flag (no confidential bypass).
        sens = document.sensitivity or DocumentSensitivity.CONFIDENTIAL
        if sens != DocumentSensitivity.PUBLIC_RESIDENT or not document.visible_to_resident:
            raise PermissionDenied(_("Bu sənədin məxfilik səviyyəsinə görə endirmə icazəniz yoxdur."))
        file_field = _portal_document_file(document)
        if not file_field:
            raise Http404()
        filename = file_field.name.rsplit("/", 1)[-1]
        content_type = (
            mimetypes.guess_type(filename)[0]
            or getattr(document, "content_type", "")
            or "application/octet-stream"
        )
        return FileResponse(
            file_field.open("rb"),
            as_attachment=True,
            filename=filename,
            content_type=content_type,
        )


class BuildingProceduresView(ResidentPortalMixin, ListView):
    template_name = "portal/building_procedures.html"
    context_object_name = "procedures"

    def get_queryset(self):
        return BuildingProcedure.objects.filter(is_published=True).exclude(file="")


class BuildingProcedureDownloadView(ResidentPortalMixin, View):
    def get(self, request, pk):
        import mimetypes

        from django.http import FileResponse, Http404

        procedure = get_object_or_404(
            BuildingProcedure.objects.filter(is_published=True),
            pk=pk,
        )
        if not procedure.file:
            raise Http404()
        filename = procedure.display_filename
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        return FileResponse(
            procedure.file.open("rb"),
            as_attachment=True,
            filename=filename,
            content_type=content_type,
        )


class UserGuideView(ResidentPortalMixin, TemplateView):
    """In-portal help: what residents can do in City Point."""

    template_name = "portal/user_guide.html"

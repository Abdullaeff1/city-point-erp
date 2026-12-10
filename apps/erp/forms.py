from datetime import datetime, time, timedelta

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from apps.core.search import fold_search
from apps.property.models import (
    Building,
    CommercialStatus,
    Floor,
    Occupancy,
    OperationalStatus,
    Space,
)
from apps.reception.models import VEHICLE_PLATE_MAX_LENGTH, VisitorType, normalize_vehicle_plate
from apps.residents.membership import current_resident_companies
from apps.residents.models import ResidentCompany, ResidentEmployee
from apps.tickets.models import Ticket, TicketCategory, TicketPriority, TicketSubcategory, TicketType
from apps.tickets.services import allowed_resident_priorities, allowed_staff_priorities, citypoint_ticket_assignees
from apps.tickets.taxonomy_map import (
    categories_for_ticket_type,
    category_allowed_for_type,
    ticket_type_choices_for_forms,
)

# Portal guest arrival: 24h clock, no AM/PM; earliest hour 09:00.
ARRIVAL_HOUR_CHOICES = [(f"{h:02d}", f"{h:02d}") for h in range(9, 24)]
ARRIVAL_MINUTE_CHOICES = [(f"{m:02d}", f"{m:02d}") for m in range(0, 60, 5)]


class ExpectedArrival24hWidget(forms.MultiWidget):
    """Date + hour + minute selects (24-hour labels, no AM/PM)."""

    def __init__(self, attrs=None):
        widgets = [
            forms.DateInput(attrs={"type": "date", "class": "cp-input"}),
            forms.Select(attrs={"class": "cp-input", "aria-label": str(_("Saat"))}, choices=ARRIVAL_HOUR_CHOICES),
            forms.Select(
                attrs={"class": "cp-input", "aria-label": str(_("Dəqiqə"))},
                choices=ARRIVAL_MINUTE_CHOICES,
            ),
        ]
        super().__init__(widgets, attrs)

    def decompress(self, value):
        if not value:
            return [None, "", ""]
        local = timezone.localtime(value) if timezone.is_aware(value) else value
        minute = (local.minute // 5) * 5
        return [local.date(), f"{local.hour:02d}", f"{minute:02d}"]

    def render(self, name, value, attrs=None, renderer=None):
        # Avoid custom form-widget templates (form renderer may miss project/app dirs).
        if self.is_localized:
            for widget in self.widgets:
                widget.is_localized = self.is_localized
        if not isinstance(value, list):
            value = self.decompress(value)
        final_attrs = self.build_attrs(attrs or {})
        id_ = final_attrs.get("id")
        parts = []
        for i, widget in enumerate(self.widgets):
            try:
                widget_value = value[i]
            except IndexError:
                widget_value = None
            widget_attrs = final_attrs.copy()
            if id_:
                widget_attrs["id"] = f"{id_}_{i}"
            parts.append(widget.render(f"{name}_{i}", widget_value, widget_attrs, renderer))
        return format_html(
            '<div class="cp-arrival-24h">{}{}<span class="cp-arrival-24h__sep" aria-hidden="true">:</span>{}</div>',
            mark_safe(parts[0]),
            mark_safe(parts[1]),
            mark_safe(parts[2]),
        )

class ExpectedArrival24hField(forms.MultiValueField):
    widget = ExpectedArrival24hWidget

    def __init__(self, **kwargs):
        fields = (
            forms.DateField(),
            forms.ChoiceField(choices=ARRIVAL_HOUR_CHOICES),
            forms.ChoiceField(choices=ARRIVAL_MINUTE_CHOICES),
        )
        kwargs.setdefault("require_all_fields", False)
        super().__init__(fields=fields, **kwargs)

    def compress(self, data_list):
        if not data_list:
            return None
        date_value, hour, minute = (list(data_list) + [None, None, None])[:3]
        # Optional field: no date means no expected arrival (hour/minute selects always post).
        if not date_value:
            return None
        if hour in (None, "") or minute in (None, ""):
            raise ValidationError(_("Saat və dəqiqəni seçin."), code="incomplete")
        hour_i = int(hour)
        minute_i = int(minute)
        if hour_i < 9:
            raise ValidationError(_("Gözlənilən gəliş ən tez 09:00 ola bilər."), code="before_nine")
        naive = datetime.combine(date_value, time(hour_i, minute_i))
        return timezone.make_aware(naive, timezone.get_current_timezone())

class PortalEmployeeCreateForm(forms.Form):
    company = forms.ModelChoiceField(
        queryset=ResidentCompany.objects.none(),
        required=False,
        label=_("Şirkət"),
    )
    full_name = forms.CharField(
        max_length=160,
        label=_("Ad Soyad Ata adı"),
        widget=forms.TextInput(
            attrs={
                "class": "cp-input",
                "placeholder": _("Ad Soyad Ata adı"),
                "autocomplete": "name",
            }
        ),
    )
    access_level = forms.ChoiceField(
        label=_("İstənilən kart səviyyəsi"),
        choices=[
            ("1", _("Səviyyə 1 — arxa turniket (turn_back) yox")),
            ("2", _("Səviyyə 2 — arxa turniket (turn_back) icazəli")),
        ],
        initial="1",
        widget=forms.RadioSelect,
        help_text=_("Kart sifarişi üçün. Faktiki səviyyə AxTraxNG-də təyin olunandan sonra sync ilə gəlir."),
    )
    id_document = forms.FileField(
        label=_("Şəxsiyyət vəsiqəsi/müraciət forması"),
        help_text=_(
            "Şablonu endirin, yeni əməkdaş üçün doldurun və buraya yükləyin "
            "(DOCX, DOC, PDF, JPG və ya PNG, maks. 10 MB)."
        ),
        widget=forms.ClearableFileInput(
            attrs={"class": "cp-input", "accept": ".pdf,.doc,.docx,.jpg,.jpeg,.png"}
        ),
    )

    def __init__(self, *args, company=None, companies=None, require_company=False, **kwargs):
        super().__init__(*args, **kwargs)
        company_qs = companies if companies is not None else ResidentCompany.objects.none()
        if hasattr(company_qs, "all"):
            company_qs = company_qs.all()
        self.fields["company"].queryset = company_qs
        self.fields["company"].required = require_company
        if not require_company:
            self.fields["company"].widget = forms.HiddenInput()
            if company is not None:
                self.fields["company"].initial = company.pk
        for name, field in self.fields.items():
            if name not in {"id_document", "access_level"}:
                field.widget.attrs.setdefault("class", "cp-input")

    def clean_full_name(self):
        value = " ".join((self.cleaned_data.get("full_name") or "").split()).strip()
        if not value:
            raise forms.ValidationError(_("Ad Soyad Ata adı mütləqdir."))
        return value

    def clean_id_document(self):
        from apps.residents.services import validate_id_document

        uploaded = self.cleaned_data.get("id_document")
        try:
            validate_id_document(uploaded)
        except ValidationError as exc:
            raise forms.ValidationError(exc.messages)
        return uploaded

    def clean(self):
        cleaned = super().clean()
        if self.fields["company"].required and not cleaned.get("company"):
            self.add_error("company", _("Şirkət seçin."))
        return cleaned


class PortalTicketForm(forms.ModelForm):
    company = forms.ModelChoiceField(
        queryset=ResidentCompany.objects.none(),
        required=False,
        label=_("Şirkət"),
    )
    photo = forms.FileField(required=False, label=_("Foto / sənəd"))
    ticket_type = forms.ChoiceField(
        choices=ticket_type_choices_for_forms(), label=_("Müraciət tipi")
    )
    subcategory = forms.ModelChoiceField(
        queryset=TicketSubcategory.objects.none(),
        label=_("Alt kateqoriya"),
    )
    resident_priority_suggestion = forms.ChoiceField(
        choices=allowed_resident_priorities(),
        required=False,
        initial=TicketPriority.NORMAL,
        label=_("Təxmini prioritet"),
    )
    full_name = forms.CharField(
        max_length=160,
        required=False,
        label=_("Ad Soyad Ata adı"),
        widget=forms.TextInput(
            attrs={
                "placeholder": _("Ad Soyad Ata adı"),
                "autocomplete": "name",
            }
        ),
    )
    access_level = forms.ChoiceField(
        required=False,
        label=_("İstənilən kart səviyyəsi"),
        choices=[
            ("", "---------"),
            ("1", _("Səviyyə 1 — arxa turniket (turn_back) yox")),
            ("2", _("Səviyyə 2 — arxa turniket (turn_back) icazəli")),
        ],
        initial="1",
        help_text=_("Kart sifarişi üçün. Faktiki səviyyə AxTraxNG sync-indən gəlir."),
    )
    id_document = forms.FileField(
        required=False,
        label=_("Şəxsiyyət vəsiqəsi/müraciət forması"),
        help_text=_(
            "Şablonu endirin, yeni əməkdaş üçün doldurun və buraya yükləyin "
            "(DOCX, DOC, PDF, JPG və ya PNG, maks. 10 MB)."
        ),
        widget=forms.ClearableFileInput(
            attrs={"accept": ".pdf,.doc,.docx,.jpg,.jpeg,.png"}
        ),
    )

    class Meta:
        model = Ticket
        fields = ("ticket_type", "category", "subcategory", "space", "description")
        labels = {
            "category": _("Kateqoriya"),
            "space": _("Sahə"),
            "description": _("Təsvir"),
        }
        widgets = {
            "description": forms.Textarea(
                attrs={"rows": 4, "placeholder": _("Problemi qısa təsvir edin...")}
            ),
        }

    @staticmethod
    def _is_card_order_subcategory(subcategory) -> bool:
        return bool(subcategory and getattr(subcategory, "slug", None) == "card-order")

    def __init__(self, *args, company=None, companies=None, require_company=False, **kwargs):
        super().__init__(*args, **kwargs)
        self._fixed_company = company
        company_qs = companies if companies is not None else ResidentCompany.objects.none()
        if hasattr(company_qs, "all"):
            company_qs = company_qs.all()
        self.fields["company"].queryset = company_qs
        self.fields["company"].required = require_company
        if not require_company:
            self.fields["company"].widget = forms.HiddenInput()
            if company is not None:
                self.fields["company"].initial = company.pk

        # Field order: company first when visible; card-order fields after subcategory
        order = [
            "company",
            "ticket_type",
            "category",
            "subcategory",
            "full_name",
            "access_level",
            "id_document",
            "space",
            "description",
            "resident_priority_suggestion",
            "photo",
        ]
        self.order_fields(order)

        self.fields["ticket_type"].choices = ticket_type_choices_for_forms()
        ticket_type = None
        if self.data.get("ticket_type"):
            ticket_type = self.data.get("ticket_type")
        elif self.initial.get("ticket_type"):
            ticket_type = self.initial.get("ticket_type")
        else:
            ticket_type = TicketType.INCIDENT
        # Do not overwrite get_initial() (e.g. card_order → service_request)
        self.fields["ticket_type"].initial = ticket_type
        self.fields["category"].queryset = categories_for_ticket_type(ticket_type)
        self.fields["space"].required = False
        self.fields["description"].required = True

        category_id = None
        if self.data.get("category"):
            category_id = self.data.get("category")
        elif self.initial.get("category"):
            category_id = getattr(self.initial["category"], "pk", self.initial["category"])

        if category_id:
            self.fields["category"].initial = category_id
            self.fields["subcategory"].queryset = TicketSubcategory.objects.filter(
                is_active=True, category_id=category_id
            )
        else:
            self.fields["subcategory"].queryset = TicketSubcategory.objects.none()

        if self.initial.get("subcategory") and not self.data:
            self.fields["subcategory"].initial = getattr(
                self.initial["subcategory"], "pk", self.initial["subcategory"]
            )
        if self.initial.get("access_level") and not self.data:
            self.fields["access_level"].initial = self.initial["access_level"]

        space_company = company
        if require_company and self.data.get("company"):
            try:
                space_company = ResidentCompany.objects.filter(pk=int(self.data.get("company"))).first()
            except (TypeError, ValueError):
                space_company = None
        if space_company:
            self.fields["space"].queryset = Space.objects.filter(resident=space_company)
        elif companies is not None:
            self.fields["space"].queryset = Space.objects.filter(resident__in=company_qs)

        # Single space → auto-select
        space_qs = self.fields["space"].queryset
        if not self.data and not self.initial.get("space") and space_qs.count() == 1:
            self.fields["space"].initial = space_qs.first().pk

        for name, field in self.fields.items():
            if name not in {"photo", "id_document", "access_level"}:
                field.widget.attrs["class"] = "cp-input"
            elif name in {"photo", "id_document"}:
                field.widget.attrs.setdefault("class", "cp-input")
            # Mark card-order-only fields for template/JS
            if name in {"full_name", "access_level", "id_document"}:
                field.widget.attrs["data-card-order-only"] = "1"

    def clean(self):
        cleaned = super().clean()
        category = cleaned.get("category")
        subcategory = cleaned.get("subcategory")
        ticket_type = cleaned.get("ticket_type")
        description = (cleaned.get("description") or "").strip()
        cleaned["description"] = description
        if not description and "description" not in self.errors:
            self.add_error("description", _("Təsvir mütləqdir."))
        if self.fields["company"].required and not cleaned.get("company"):
            self.add_error("company", _("Şirkət seçin."))
        company = cleaned.get("company") or self._fixed_company
        space = cleaned.get("space")
        if space and company and space.resident_id != company.id:
            self.add_error("space", _("Sahə seçilmiş şirkətə aid deyil."))
        if category and not category_allowed_for_type(ticket_type, category):
            self.add_error("category", _("Bu kateqoriya seçilmiş müraciət tipinə aid deyil."))
        if subcategory and category and subcategory.category_id != category.id:
            self.add_error("subcategory", _("Alt kateqoriya seçilmiş kateqoriyaya aid deyil."))

        if self._is_card_order_subcategory(subcategory):
            name = " ".join((cleaned.get("full_name") or "").split()).strip()
            cleaned["full_name"] = name
            if not name:
                self.add_error("full_name", _("Ad Soyad Ata adı mütləqdir."))
            level = cleaned.get("access_level") or ""
            if level not in {"1", "2"}:
                self.add_error("access_level", _("Kart səviyyəsi 1 və ya 2 olmalıdır."))
            from apps.residents.services import validate_id_document

            try:
                validate_id_document(cleaned.get("id_document"))
            except ValidationError as exc:
                self.add_error("id_document", exc.messages)
        else:
            cleaned["full_name"] = ""
            cleaned["access_level"] = ""
            cleaned["id_document"] = None
        return cleaned


class StaffTicketForm(forms.Form):
    company = forms.ModelChoiceField(
        queryset=ResidentCompany.objects.none(),
        label=_("Şirkət"),
    )
    space = forms.ModelChoiceField(
        queryset=Space.objects.none(),
        required=False,
        label=_("Sahə"),
    )
    ticket_type = forms.ChoiceField(
        choices=ticket_type_choices_for_forms(), label=_("Müraciət tipi")
    )
    category = forms.ModelChoiceField(
        queryset=TicketCategory.objects.none(),
        label=_("Problem"),
    )
    subcategory = forms.ModelChoiceField(
        queryset=TicketSubcategory.objects.none(),
        label=_("Alt problem"),
    )
    priority = forms.ChoiceField(
        choices=[("", _("Avtomatik"))] + list(allowed_staff_priorities()),
        required=False,
        label=_("Prioritet"),
    )
    assigned_employee = forms.ModelChoiceField(
        queryset=ResidentEmployee.objects.none(),
        required=False,
        label=_("Cavabdeh"),
    )
    description = forms.CharField(
        label=_("Təsvir"),
        widget=forms.Textarea(
            attrs={"rows": 5, "placeholder": _("Problemi ətraflı yazın...")}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["company"].queryset = ResidentCompany.objects.filter(status="active").order_by("name")
        self.fields["space"].queryset = Space.objects.filter(resident__status="active").order_by("code")
        self.fields["ticket_type"].choices = ticket_type_choices_for_forms()
        self.fields["ticket_type"].initial = TicketType.INCIDENT
        ticket_type = self.data.get("ticket_type") if self.data else TicketType.INCIDENT
        self.fields["category"].queryset = categories_for_ticket_type(ticket_type)
        self.fields["assigned_employee"].queryset = citypoint_ticket_assignees()
        category_id = self.data.get("category") if self.data else None
        if category_id:
            self.fields["subcategory"].queryset = TicketSubcategory.objects.filter(
                is_active=True, category_id=category_id
            )
        else:
            self.fields["subcategory"].queryset = TicketSubcategory.objects.none()
        for field in self.fields.values():
            field.widget.attrs["class"] = "cp-input"
        self.fields["company"].widget.attrs["hidden"] = True
        self.fields["assigned_employee"].widget.attrs["hidden"] = True

    def clean(self):
        cleaned = super().clean()
        company = cleaned.get("company")
        space = cleaned.get("space")
        category = cleaned.get("category")
        subcategory = cleaned.get("subcategory")
        ticket_type = cleaned.get("ticket_type")
        description = (cleaned.get("description") or "").strip()
        if space and company and space.resident_id != company.id:
            self.add_error("space", _("Sahə seçilmiş şirkətə aid deyil."))
        if category and not category_allowed_for_type(ticket_type, category):
            self.add_error("category", _("Bu kateqoriya seçilmiş müraciət tipinə aid deyil."))
        if subcategory and category and subcategory.category_id != category.id:
            self.add_error("subcategory", _("Alt problem seçilmiş problemə aid deyil."))
        if subcategory and subcategory.requires_description_min:
            if len(description) < subcategory.requires_description_min:
                self.add_error(
                    "description",
                    _("Bu problem üçün ən az %(n)s simvol yazın.")
                    % {"n": subcategory.requires_description_min},
                )
        cleaned["description"] = description
        return cleaned


class PortalGuestForm(forms.Form):
    company = forms.ModelChoiceField(
        queryset=ResidentCompany.objects.none(),
        required=False,
        label=_("Şirkət"),
    )
    first_name = forms.CharField(label=_("Ad"), max_length=80)
    last_name = forms.CharField(label=_("Soyad"), max_length=80)
    email = forms.EmailField(
        required=False,
        label=_("E-poçt (istəyə bağlı)"),
    )
    phone = forms.CharField(
        required=False,
        label=_("Telefon (istəyə bağlı)"),
        max_length=64,
    )
    host = forms.ModelChoiceField(queryset=ResidentEmployee.objects.none(), required=False, label=_("Host"))
    visit_type = forms.ModelChoiceField(
        queryset=VisitorType.objects.filter(is_active=True),
        required=False,
        label=_("Ziyarət tipi"),
    )
    space = forms.ModelChoiceField(queryset=Space.objects.none(), required=False, label=_("Sahə"))
    expected_arrival = ExpectedArrival24hField(
        required=False,
        label=_("Gözlənilən gəliş"),
        help_text=_("24 saat formatı · ən tez 09:00 · növbəti 24 saat ərzində."),
    )
    location_note = forms.CharField(required=False, label=_("Qeyd"))

    def __init__(self, *args, company=None, companies=None, require_company=False, **kwargs):
        super().__init__(*args, **kwargs)
        self._fixed_company = company
        company_qs = companies if companies is not None else ResidentCompany.objects.none()
        if hasattr(company_qs, "all"):
            company_qs = company_qs.all()
        self.fields["company"].queryset = company_qs
        self.fields["company"].required = require_company
        if not require_company:
            self.fields["company"].widget = forms.HiddenInput()
            if company is not None:
                self.fields["company"].initial = company.pk

        space_company = company
        if require_company and self.data.get("company"):
            try:
                space_company = ResidentCompany.objects.filter(pk=int(self.data.get("company"))).first()
            except (TypeError, ValueError):
                space_company = None
        if space_company:
            self.fields["host"].queryset = ResidentEmployee.objects.filter(
                company=space_company, is_active=True
            )
            self.fields["space"].queryset = Space.objects.filter(resident=space_company)
        elif companies is not None:
            self.fields["host"].queryset = ResidentEmployee.objects.filter(
                company__in=company_qs, is_active=True
            )
            self.fields["space"].queryset = Space.objects.filter(resident__in=company_qs)
        now = timezone.localtime()
        date_widget = self.fields["expected_arrival"].widget.widgets[0]
        date_widget.attrs["min"] = now.date().isoformat()
        date_widget.attrs["max"] = (now + timedelta(hours=24)).date().isoformat()
        for name, field in self.fields.items():
            if name == "expected_arrival":
                continue
            field.widget.attrs["class"] = "cp-input"
            field.widget.attrs.pop("required", None)
            if name in ("email", "phone"):
                field.required = False

    def clean(self):
        cleaned = super().clean()
        if self.fields["company"].required and not cleaned.get("company"):
            self.add_error("company", _("Şirkət seçin."))
        company = cleaned.get("company") or self._fixed_company
        host = cleaned.get("host")
        space = cleaned.get("space")
        if host and company and host.company_id != company.id:
            self.add_error("host", _("Host seçilmiş şirkətə aid deyil."))
        if space and company and space.resident_id != company.id:
            self.add_error("space", _("Sahə seçilmiş şirkətə aid deyil."))
        return cleaned

    def clean_expected_arrival(self):
        value = self.cleaned_data.get("expected_arrival")
        if value is None:
            return value
        if timezone.is_naive(value):
            value = timezone.make_aware(value, timezone.get_current_timezone())
        local = timezone.localtime(value)
        if local.hour < 9:
            raise ValidationError(_("Gözlənilən gəliş ən tez 09:00 ola bilər."))
        now = timezone.now()
        earliest = now - timedelta(minutes=5)
        latest = now + timedelta(hours=24)
        if value < earliest or value > latest:
            raise ValidationError(_("Gözlənilən gəliş növbəti 24 saat ərzində olmalıdır."))
        return value


FORGOTTEN_CARD_CODE = "forgotten-card"
LEASE_AREA_CODE = "lease-area"
MEETING_CODE = "meeting"
TECHNICIAN_CODE = "technician"
PATIENT_CODE = "patient"
CITY_POINT_SLUG = "city-point"
PSYCHOLOGIST_SLUG_PREFIX = "psixoloq"
PSYCHOLOGIST_HOST_NAME = "LEYLA TƏBRİZ ŞAMİLOVA"
NO_HOST_VISIT_CODES = {FORGOTTEN_CARD_CODE, LEASE_AREA_CODE, MEETING_CODE, TECHNICIAN_CODE}


def psychologist_host(company):
    target = fold_search(PSYCHOLOGIST_HOST_NAME)
    for employee in ResidentEmployee.objects.filter(company=company, is_active=True):
        if fold_search(employee.full_name) == target:
            return employee
    return None


class VisitTypeSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex=subindex, attrs=attrs)
        instance = getattr(value, "instance", None)
        if instance is not None:
            option["attrs"]["data-code"] = instance.code
        if instance is not None and instance.code in NO_HOST_VISIT_CODES:
            option["attrs"]["data-no-host"] = "1"
        if instance is not None and instance.code == LEASE_AREA_CODE:
            option["attrs"]["data-lock-company"] = CITY_POINT_SLUG
        return option


class GuestVisitForm(forms.Form):
    fin_code = forms.CharField(
        label=_("Seriya nömrəsi"),
        max_length=32,
        required=False,
        help_text=_("İstəyə bağlı — vəsiqə saxlanılanda tələb olunur (kuryer üçün boş buraxıla bilər)"),
    )
    first_name = forms.CharField(label=_("Ad"), max_length=80)
    last_name = forms.CharField(label=_("Soyad"), max_length=80)
    phone = forms.CharField(required=False, label=_("Telefon"), max_length=64)
    company = forms.ModelChoiceField(queryset=ResidentCompany.objects.none(), label=_("Şirkət"))
    host = forms.ModelChoiceField(queryset=ResidentEmployee.objects.none(), required=False, label=_("Host"))
    visit_type = forms.ModelChoiceField(
        queryset=VisitorType.objects.filter(is_active=True),
        label=_("Gəliş səbəbi"),
        empty_label=_("Seçin…"),
        widget=VisitTypeSelect,
    )
    id_document_held = forms.BooleanField(
        required=False,
        initial=False,
        label=_("Vəsiqə qəbul olundu"),
        help_text=_("Qonaq kartı veriləndə işarələyin — seriya nömrəsi tələb olunur."),
    )
    guest_card_number = forms.CharField(
        required=False,
        label=_("Qonaq kartı №"),
        max_length=64,
        help_text=_("Yalnız vəsiqə qəbul olunanda. İstəyə bağlı; çıxış Access ilə bağlana bilər."),
        widget=forms.TextInput(attrs={"placeholder": _("Kart nömrəsi"), "autocomplete": "off"}),
    )
    arrived_by_vehicle = forms.BooleanField(
        required=False,
        initial=False,
        label=_("Avtomobillə gəlib"),
    )
    vehicle_plate = forms.CharField(
        required=False,
        label=_("Avtomobilin dövlət qeydiyyat nişanı"),
        max_length=VEHICLE_PLATE_MAX_LENGTH,
        help_text=_("İstəyə bağlı. Məsələn: 10-YS-508"),
        widget=forms.TextInput(attrs={"placeholder": "10-YS-508", "autocomplete": "off"}),
    )
    id_override_reason = forms.CharField(
        required=False,
        label=_("Vəsiqəsiz giriş səbəbi"),
        max_length=255,
        help_text=_("İstəyə bağlı qeyd (giriş üçün məcburi deyil)"),
    )
    notes = forms.CharField(
        required=False,
        label=_("Qeyd"),
        max_length=500,
        widget=forms.TextInput(
            attrs={"placeholder": _("Qısa qeyd"), "maxlength": "500"}
        ),
    )
    floor = forms.ModelChoiceField(queryset=Floor.objects.none(), required=False, label=_("Mərtəbə"))
    space = forms.ModelChoiceField(queryset=Space.objects.none(), required=False, label=_("Sahə"))

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["company"].queryset = current_resident_companies()
        hosts = ResidentEmployee.objects.filter(is_active=True).select_related("company")
        if company:
            hosts = hosts.filter(company=company)
        self.fields["host"].queryset = hosts
        self.fields["floor"].queryset = Floor.objects.all()
        self.fields["space"].queryset = Space.objects.all()
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                continue
            field.widget.attrs["class"] = "cp-input"
        self.fields["fin_code"].widget.attrs["autocomplete"] = "off"
        self.fields["fin_code"].widget.attrs["id"] = "id_fin_code"
        self.fields["fin_code"].widget.attrs["placeholder"] = _("Seriya №")
        self.fields["guest_card_number"].widget.attrs["id"] = "id_guest_card_number"

    def clean(self):
        cleaned = super().clean()
        held = cleaned.get("id_document_held")
        card = (cleaned.get("guest_card_number") or "").strip()
        if card and not held:
            self.add_error(
                "id_document_held",
                _("Qonaq kartı üçün vəsiqə qəbul olunmalıdır."),
            )
        if held and not (cleaned.get("fin_code") or "").strip():
            self.add_error("fin_code", _("Vəsiqə qəbul olunanda seriya nömrəsi tələb olunur."))
        # Plate is optional; without "Avtomobillə gəlib" any (hidden) value is discarded.
        if cleaned.get("arrived_by_vehicle"):
            cleaned["vehicle_plate"] = normalize_vehicle_plate(cleaned.get("vehicle_plate"))
        else:
            cleaned["vehicle_plate"] = ""
        visit_type = cleaned.get("visit_type")
        if visit_type is not None and visit_type.code == LEASE_AREA_CODE:
            company = ResidentCompany.objects.filter(slug=CITY_POINT_SLUG, status="active").first()
            if company is None:
                self.add_error("company", _("City Point şirkəti tapılmadı."))
            else:
                cleaned["company"] = company
        company = cleaned.get("company")
        if company is not None and (company.slug or "").startswith(PSYCHOLOGIST_SLUG_PREFIX):
            patient = VisitorType.objects.filter(code=PATIENT_CODE, is_active=True).first()
            if patient is None:
                self.add_error("visit_type", _("Pasiyent gəliş səbəbi tapılmadı."))
            else:
                cleaned["visit_type"] = patient
                visit_type = patient
            host = psychologist_host(company)
            if host is None:
                self.add_error("host", _("Leyla Təbriz Şamilova tapılmadı."))
            else:
                cleaned["host"] = host
        if visit_type is not None and visit_type.code in NO_HOST_VISIT_CODES:
            cleaned["host"] = None
        return cleaned


def suggest_next_space_code() -> str:
    """Next CP-L### style code based on existing CP-L numeric suffixes."""
    import re

    max_n = 0
    for code in Space.objects.filter(code__startswith="CP-L").values_list("code", flat=True):
        m = re.match(r"^CP-L(\d+)", code or "")
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"CP-L{max_n + 1:03d}"


class FloorForm(forms.ModelForm):
    class Meta:
        model = Floor
        fields = ("building", "code", "name")
        labels = {
            "building": _("Bina"),
            "code": _("Kod"),
            "name": _("Ad"),
        }
        widgets = {
            "building": forms.Select(attrs={"class": "cp-input"}),
            "code": forms.TextInput(attrs={"class": "cp-input", "placeholder": "F11"}),
            "name": forms.TextInput(attrs={"class": "cp-input", "placeholder": "11-ci mərtəbə"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["building"].queryset = Building.objects.order_by("code")
        if not self.is_bound and not self.instance.pk:
            default = Building.objects.order_by("pk").first()
            if default:
                self.fields["building"].initial = default.pk

    def clean_code(self):
        return (self.cleaned_data.get("code") or "").strip().upper()


class SpaceForm(forms.ModelForm):
    class Meta:
        model = Space
        fields = (
            "code",
            "name",
            "floor",
            "resident",
            "area_m2",
            "rentable_area_m2",
            "occupancy",
            "commercial_status",
            "operational_status",
            "availability_date",
            "base_rent_rate",
            "service_charge_rate",
            "access_zone",
            "cost_center",
            "fit_out_status",
            "renovation_needed",
            "has_internal_kitchen",
            "parking_included",
            "parking_slots",
            "sales_notes",
        )
        labels = {
            "code": _("Kod"),
            "name": _("Ad"),
            "floor": _("Mərtəbə"),
            "resident": _("Rezident"),
            "area_m2": _("Sahə (m²)"),
            "rentable_area_m2": _("İcarəyə verilən sahə (m²)"),
            "occupancy": _("Doluluq"),
            "commercial_status": _("Kommersiya statusu"),
            "operational_status": _("Əməliyyat statusu"),
            "availability_date": _("Əlçatanlıq tarixi"),
            "base_rent_rate": _("Baza icarə tarifi (AZN/m²/ay)"),
            "service_charge_rate": _("Xidmət haqqı tarifi (AZN/m²/ay)"),
            "access_zone": _("Keçid zonası"),
            "cost_center": _("Xərc mərkəzi"),
            "fit_out_status": _("Təmir / təchizat statusu"),
            "renovation_needed": _("Təmirə ehtiyac var"),
            "has_internal_kitchen": _("Daxili mətbəx"),
            "parking_included": _("Parkinq ayrılıb"),
            "parking_slots": _("Parkinq yer sayı"),
            "sales_notes": _("Satış qeydləri"),
        }
        widgets = {
            "code": forms.TextInput(attrs={"class": "cp-input"}),
            "name": forms.TextInput(attrs={"class": "cp-input"}),
            "floor": forms.Select(attrs={"class": "cp-input"}),
            "resident": forms.Select(attrs={"class": "cp-input"}),
            "area_m2": forms.NumberInput(attrs={"class": "cp-input", "step": "0.1", "min": "0"}),
            "rentable_area_m2": forms.NumberInput(
                attrs={"class": "cp-input", "step": "0.01", "min": "0"}
            ),
            "occupancy": forms.Select(attrs={"class": "cp-input"}),
            "commercial_status": forms.Select(attrs={"class": "cp-input"}),
            "operational_status": forms.Select(attrs={"class": "cp-input"}),
            "availability_date": forms.DateInput(attrs={"class": "cp-input", "type": "date"}),
            "base_rent_rate": forms.NumberInput(
                attrs={"class": "cp-input", "step": "0.01", "min": "0"}
            ),
            "service_charge_rate": forms.NumberInput(
                attrs={"class": "cp-input", "step": "0.01", "min": "0"}
            ),
            "access_zone": forms.TextInput(attrs={"class": "cp-input"}),
            "cost_center": forms.TextInput(attrs={"class": "cp-input"}),
            "fit_out_status": forms.TextInput(attrs={"class": "cp-input"}),
            "renovation_needed": forms.CheckboxInput(),
            "has_internal_kitchen": forms.CheckboxInput(),
            "parking_included": forms.CheckboxInput(),
            "parking_slots": forms.NumberInput(attrs={"class": "cp-input", "min": "0"}),
            "sales_notes": forms.Textarea(attrs={"class": "cp-input", "rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["floor"].queryset = Floor.objects.select_related("building").order_by("code")
        companies = current_resident_companies()
        if self.instance.resident_id:
            companies |= ResidentCompany.objects.filter(pk=self.instance.resident_id, is_internal=False)
        self.fields["resident"].queryset = companies.order_by("name")
        self.fields["resident"].required = False
        self.fields["resident"].empty_label = _("— Boş —")
        self.fields["name"].required = False
        self.fields["access_zone"].required = False
        self.fields["cost_center"].required = False
        self.fields["fit_out_status"].required = False
        for optional in (
            "rentable_area_m2",
            "availability_date",
            "base_rent_rate",
            "service_charge_rate",
            "parking_slots",
            "sales_notes",
        ):
            if optional in self.fields:
                self.fields[optional].required = False
        # Re-bind labels/choices under the active request language.
        for name, label in self.Meta.labels.items():
            if name in self.fields:
                self.fields[name].label = label
        self.fields["occupancy"].choices = list(Occupancy.choices)
        self.fields["commercial_status"].choices = list(CommercialStatus.choices)
        self.fields["operational_status"].choices = list(OperationalStatus.choices)
        if not self.is_bound and not self.instance.pk:
            self.fields["code"].initial = suggest_next_space_code()
            self.fields["occupancy"].initial = Occupancy.VACANT
            self.fields["commercial_status"].initial = CommercialStatus.VACANT
            self.fields["operational_status"].initial = OperationalStatus.AVAILABLE

    def clean_code(self):
        code = (self.cleaned_data.get("code") or "").strip()
        if not code:
            raise ValidationError(_("Kod vacibdir."))
        qs = Space.objects.filter(code=code)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError(_("Bu kod artıq mövcuddur."))
        return code

    def clean(self):
        cleaned = super().clean()
        resident = cleaned.get("resident")
        occupancy = cleaned.get("occupancy")
        if resident and occupancy == Occupancy.VACANT:
            cleaned["occupancy"] = Occupancy.ACTIVE_LEASE
        if not resident and occupancy == Occupancy.ACTIVE_LEASE:
            cleaned["occupancy"] = Occupancy.VACANT
            cleaned["commercial_status"] = CommercialStatus.VACANT
        return cleaned


RESIDENT_FORM_SECTIONS = {
    "general": (
        "name",
        "slug",
        "status",
        "portal_active",
        "voen",
        "legal_form",
        "justice_registration_no",
        "justice_registration_date",
        "registry_extract_ref",
        "charter_capital",
        "legal_address",
        "actual_address",
    ),
    "contacts": (
        "phone",
        "contact_email",
        "website",
        "billing_email",
        "manager_name",
        "manager_position",
        "manager_phone",
        "manager_email",
        "contact_person_name",
        "contact_person_position",
        "contact_person_phone",
        "contact_person_email",
    ),
    "bank": (
        "bank_name",
        "bank_voen",
        "bank_code",
        "swift_bic",
        "iban",
        "account_number",
        "correspondent_account",
        "bank_branch",
        "bank_currency",
    ),
}


class ResidentCompanyForm(forms.ModelForm):
    class Meta:
        model = ResidentCompany
        fields = (
            "name",
            "slug",
            "status",
            "portal_active",
            "voen",
            "legal_form",
            "justice_registration_no",
            "justice_registration_date",
            "registry_extract_ref",
            "charter_capital",
            "legal_address",
            "actual_address",
            "contact_email",
            "billing_email",
            "phone",
            "website",
            "manager_name",
            "manager_position",
            "manager_phone",
            "manager_email",
            "contact_person_name",
            "contact_person_position",
            "contact_person_phone",
            "contact_person_email",
            "bank_name",
            "bank_voen",
            "bank_code",
            "swift_bic",
            "iban",
            "account_number",
            "correspondent_account",
            "bank_branch",
            "bank_currency",
        )
        labels = {
            "name": _("Şirkət adı (hüquqi)"),
            "slug": _("Slug"),
            "status": _("Status"),
            "portal_active": _("Portal aktiv"),
            "voen": _("VÖEN"),
            "legal_form": _("Hüquqi forma"),
            "justice_registration_no": _("Ədliyyə qeydiyyat №"),
            "justice_registration_date": _("Ədliyyə qeydiyyat tarixi"),
            "registry_extract_ref": _("Reyestrdən çıxarış"),
            "charter_capital": _("Nizamnamə kapitalı (AZN)"),
            "legal_address": _("Hüquqi ünvan"),
            "actual_address": _("Faktiki ünvan"),
            "contact_email": _("Əsas email"),
            "billing_email": _("Faktura email"),
            "phone": _("Telefon"),
            "website": _("Veb-sayt"),
            "manager_name": _("Direktor / rəhbər"),
            "manager_position": _("Rəhbər vəzifəsi"),
            "manager_phone": _("Rəhbər telefon"),
            "manager_email": _("Rəhbər email"),
            "contact_person_name": _("Əlaqəli şəxs"),
            "contact_person_position": _("Əlaqəli şəxs vəzifəsi"),
            "contact_person_phone": _("Əlaqə telefon"),
            "contact_person_email": _("Əlaqə email"),
            "bank_name": _("Bank adı"),
            "bank_voen": _("Bank VÖEN"),
            "bank_code": _("Bank kodu"),
            "swift_bic": _("SWIFT/BIC"),
            "iban": _("IBAN"),
            "account_number": _("Hesab nömrəsi"),
            "correspondent_account": _("Müxbir hesab"),
            "bank_branch": _("Bank filialı"),
            "bank_currency": _("Hesab valyutası"),
        }
        widgets = {
            name: forms.TextInput(attrs={"class": "cp-input"})
            for name in (
                "name",
                "slug",
                "voen",
                "legal_form",
                "justice_registration_no",
                "registry_extract_ref",
                "legal_address",
                "actual_address",
                "contact_email",
                "billing_email",
                "phone",
                "website",
                "manager_name",
                "manager_position",
                "manager_phone",
                "manager_email",
                "contact_person_name",
                "contact_person_position",
                "contact_person_phone",
                "contact_person_email",
                "bank_name",
                "bank_voen",
                "bank_code",
                "swift_bic",
                "iban",
                "account_number",
                "correspondent_account",
                "bank_branch",
                "bank_currency",
            )
        } | {
            "status": forms.Select(attrs={"class": "cp-input"}),
            "portal_active": forms.CheckboxInput(),
            "justice_registration_date": forms.DateInput(attrs={"class": "cp-input", "type": "date"}),
            "charter_capital": forms.NumberInput(attrs={"class": "cp-input", "step": "0.01", "min": "0"}),
        }

    def __init__(self, *args, section=None, **kwargs):
        self.section = section if section in RESIDENT_FORM_SECTIONS else None
        super().__init__(*args, **kwargs)
        self.fields["slug"].required = False
        for name, label in self.Meta.labels.items():
            if name in self.fields:
                self.fields[name].label = label
        if self.instance and self.instance.pk and self.instance.is_archived:
            if "portal_active" in self.fields:
                self.fields["portal_active"].disabled = True
                self.fields["portal_active"].help_text = _(
                    "Arxivdə portal açıla bilməz. Əvvəl unarchive edin."
                )
        if self.section:
            keep = set(RESIDENT_FORM_SECTIONS[self.section])
            for name in list(self.fields.keys()):
                if name not in keep:
                    self.fields.pop(name)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("portal_active") and (
            (self.instance and self.instance.is_archived) or cleaned.get("is_archived")
        ):
            self.add_error("portal_active", _("Arxivdə olan şirkətin portalı aktiv ola bilməz."))
        return cleaned



class ResidentDocumentForm(forms.Form):
    def __init__(self, *args, company=None, instance=None, **kwargs):
        from apps.documents.models import DOCUMENT_TYPE_LEASE_CONTRACT, Document, DocumentType
        from apps.leases.models import Lease
        from apps.residents.lease_dates import leases_for_company

        self.company = company
        self.instance = instance
        super().__init__(*args, **kwargs)
        parent_qs = Document.objects.filter(
            company=company,
            document_type__code=DOCUMENT_TYPE_LEASE_CONTRACT,
        ).order_by("-document_date", "-id")
        if instance and instance.pk:
            parent_qs = parent_qs.exclude(pk=instance.pk)

        self.fields["title"] = forms.CharField(
            max_length=200,
            label=_("Başlıq"),
            widget=forms.TextInput(attrs={"class": "cp-input"}),
            initial=instance.title if instance else "",
        )
        self.fields["document_type"] = forms.ModelChoiceField(
            queryset=DocumentType.objects.order_by("name"),
            required=False,
            label=_("Tip"),
            widget=forms.Select(attrs={"class": "cp-input"}),
            initial=instance.document_type_id if instance else None,
        )
        self.fields["document_date"] = forms.DateField(
            required=False,
            label=_("Sənəd tarixi"),
            widget=forms.DateInput(attrs={"class": "cp-input", "type": "date"}),
            initial=(instance.document_date or instance.published_at) if instance else None,
        )
        self.fields["visible_to_resident"] = forms.BooleanField(
            required=False,
            label=_("Portala görünən"),
            initial=instance.visible_to_resident if instance else False,
        )
        self.fields["parent_document"] = forms.ModelChoiceField(
            queryset=parent_qs,
            required=False,
            label=_("Əsas müqavilə"),
            widget=forms.Select(attrs={"class": "cp-input"}),
            empty_label=_("— Yoxdur —"),
            initial=instance.parent_document_id if instance else None,
        )
        self.fields["lease"] = forms.ModelChoiceField(
            queryset=leases_for_company(company) if company else Lease.objects.none(),
            required=False,
            label=_("İcarə"),
            widget=forms.Select(attrs={"class": "cp-input"}),
            empty_label=_("— Yoxdur —"),
            initial=instance.lease_id if instance else None,
        )
        self.fields["file"] = forms.FileField(
            required=not (instance and instance.pk),
            label=_("Fayl"),
        )

    def clean(self):
        from apps.documents.models import DOCUMENT_TYPE_LEASE_AMENDMENT
        from apps.documents.validation import validate_document_file

        cleaned = super().clean()
        uploaded = cleaned.get("file")
        if uploaded:
            try:
                validate_document_file(uploaded)
            except ValidationError as exc:
                self.add_error("file", exc)
        elif not self.instance:
            self.add_error("file", _("Fayl tələb olunur."))
        dtype = cleaned.get("document_type")
        parent = cleaned.get("parent_document")
        if dtype and getattr(dtype, "code", None) == DOCUMENT_TYPE_LEASE_AMENDMENT and not parent:
            self.add_error("parent_document", _("İcarə əlavəsi üçün əsas müqavilə seçilməlidir."))
        return cleaned


class BuildingProcedureForm(forms.ModelForm):
    class Meta:
        from apps.comms.models import BuildingProcedure as _BuildingProcedure

        model = _BuildingProcedure
        fields = ("title", "description", "file", "sort_order", "is_published", "published_at")
        widgets = {
            "title": forms.TextInput(attrs={"class": "cp-input"}),
            "description": forms.Textarea(attrs={"class": "cp-input", "rows": 3}),
            "sort_order": forms.NumberInput(attrs={"class": "cp-input", "min": 0}),
            "published_at": forms.DateInput(attrs={"class": "cp-input", "type": "date"}),
        }
        labels = {
            "title": _("Başlıq"),
            "description": _("Təsvir"),
            "file": _("Fayl"),
            "sort_order": _("Sıra"),
            "is_published": _("Portala görünən"),
            "published_at": _("Nəşr tarixi"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        has_file = bool(self.instance and self.instance.pk and self.instance.file)
        self.fields["file"].required = not has_file
        # Private storage has no public .url — ClearableFileInput would crash the edit form.
        self.fields["file"].widget = forms.FileInput(attrs={"class": "cp-input"})
        self.fields["description"].required = False
        self.fields["published_at"].required = False
        self.fields["sort_order"].required = False

    def clean_file(self):
        from apps.documents.validation import validate_document_file

        uploaded = self.cleaned_data.get("file")
        if uploaded:
            validate_document_file(uploaded)
            return uploaded
        if self.instance and self.instance.pk and self.instance.file:
            return uploaded
        raise ValidationError(_("Fayl tələb olunur."))


class AnnouncementForm(forms.ModelForm):
    """ERP create/edit: building-wide or one/many companies (A.8)."""

    class Meta:
        from apps.comms.models import Announcement as _Announcement

        model = _Announcement
        fields = ("title", "body", "severity", "published_at", "visibility", "companies")
        widgets = {
            "title": forms.TextInput(attrs={"class": "cp-input"}),
            "body": forms.Textarea(attrs={"class": "cp-input", "rows": 6}),
            "severity": forms.Select(attrs={"class": "cp-input"}),
            "published_at": forms.DateInput(attrs={"class": "cp-input", "type": "date"}),
            "visibility": forms.Select(attrs={"class": "cp-input"}),
            "companies": forms.SelectMultiple(attrs={"class": "cp-input", "size": 8}),
        }
        labels = {
            "title": _("Başlıq"),
            "body": _("Mətn"),
            "severity": _("Vaciblik"),
            "published_at": _("Nəşr tarixi"),
            "visibility": _("Görünürlük"),
            "companies": _("Şirkətlər"),
        }

    def __init__(self, *args, **kwargs):
        from apps.comms.models import AnnouncementVisibility
        from apps.residents.models import ResidentCompany

        super().__init__(*args, **kwargs)
        self.fields["visibility"].choices = [
            (AnnouncementVisibility.BUILDING, _("Bina-ümumi")),
            (AnnouncementVisibility.COMPANY, _("Seçilmiş şirkət(lər)")),
        ]
        self.fields["companies"].queryset = ResidentCompany.objects.filter(
            is_archived=False
        ).order_by("name")
        self.fields["companies"].required = False
        self.fields["companies"].help_text = _(
            "Görünürlük «Seçilmiş şirkət(lər)» olanda ən azı birini seçin. Bina-ümumi üçün boş buraxın."
        )

    def clean(self):
        from apps.comms.models import AnnouncementVisibility

        cleaned = super().clean()
        visibility = cleaned.get("visibility")
        companies = cleaned.get("companies")
        if visibility == AnnouncementVisibility.COMPANY and not companies:
            self.add_error(
                "companies",
                _("Şirkət görünürlüyü üçün ən azı bir şirkət seçin."),
            )
        return cleaned

    def save(self, commit=True):
        from apps.comms.announcements import sync_legacy_company_fk
        from apps.comms.models import AnnouncementVisibility

        obj = super().save(commit=False)
        if obj.visibility == AnnouncementVisibility.BUILDING:
            obj.company = None
        if commit:
            obj.save()
            self.save_m2m()
            if obj.visibility == AnnouncementVisibility.BUILDING:
                obj.companies.clear()
            sync_legacy_company_fk(obj)
        return obj


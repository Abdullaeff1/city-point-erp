"""Yalniz CityPoint saytinin 06 Muraciet axini ucun CRM girisi."""

import json
import os
import re
from secrets import compare_digest
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.crm.access import can_mutate_crm, can_view_crm
from apps.crm.models import Lead, LeadSource
from apps.crm.services import CrmLeadService

AREA = {
    "area_30_70": (30, 70), "area_70_150": (70, 150),
    "area_150_300": (150, 300), "area_300_plus": (300, None),
    "area_unsure": (None, None),
}
TEAM = {
    "size_1_5": "1–5", "size_6_15": "6–15", "size_16_40": "16–40",
    "size_41_100": "41–100", "size_100_plus": "100+",
}
MOVE = {
    "this_month": "Bu ay", "in_1_3_months": "1–3 ay",
    "in_3_6_months": "3–6 ay", "exploring": "Sadəcə araşdırır",
}
PRIORITIES = {
    "parking": "Parkinq yeri", "meeting_room": "Görüş otağı",
    "security": "Gücləndirilmiş təhlükəsizlik", "access_247": "24/7 giriş",
    "furnished": "Hazır təmirli", "custom_layout": "Fərdi planlaşdırma",
}
CHANNEL = {"phone": "Telefon", "whatsapp": "WhatsApp", "email": "E-poçt"}
MAX_BODY = 8192
# Real producer: lead_<uuid> (41). Legacy bare UUID (36) still accepted.
_LEAD_ID_RE = re.compile(
    r"^(?:lead_)?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)


def _text(obj, key, maximum, *, required=False):
    value = obj.get(key, "")
    if not isinstance(value, str):
        raise ValueError
    value = value.strip()
    if "\x00" in value or len(value) > maximum or (required and not value):
        raise ValueError
    return value


def _parse_website_lead_id(raw):
    """Accept lead_<uuid> or bare uuid; return (submitted_id, canonical_uuid)."""
    if not isinstance(raw, str):
        raise ValueError
    submitted = raw.strip()
    if "\x00" in submitted or len(submitted) > 41:
        raise ValueError
    match = _LEAD_ID_RE.fullmatch(submitted)
    if not match:
        raise ValueError
    canonical = str(UUID(match.group(1)))
    # Reject mixed-case / non-canonical UUID spellings inside the payload.
    if submitted.startswith("lead_"):
        if submitted != f"lead_{canonical}":
            raise ValueError
    elif submitted != canonical:
        raise ValueError
    return submitted, canonical


def _external_ids_for(canonical_uuid):
    """Prefixed and bare forms of the same UUID share one CRM identity."""
    return (
        f"citypoint_web:{canonical_uuid}",
        f"citypoint_web:lead_{canonical_uuid}",
    )


def _find_existing_lead(canonical_uuid):
    canonical, prefixed_legacy = _external_ids_for(canonical_uuid)
    # Canonical storage is citypoint_web:<uuid>; also match a legacy prefixed row.
    return Lead.objects.filter(Q(external_id=canonical) | Q(external_id=prefixed_legacy)).first()


def _lead_fields(body):
    contact, requirement = body["contact"], body["requirement"]
    viewing = body.get("viewing")
    if not isinstance(contact, dict) or not isinstance(requirement, dict):
        raise ValueError
    if viewing is not None and not isinstance(viewing, dict):
        raise ValueError

    full_name = _text(contact, "fullName", 200, required=True)
    email = _text(contact, "email", 254)
    phone = _text(contact, "phone", 64)
    channel = _text(contact, "preferredChannel", 16, required=True)
    if email:
        validate_email(email)
    if channel not in CHANNEL or (channel == "email" and not email) or (channel != "email" and not phone):
        raise ValueError

    company = _text(requirement, "companyName", 200, required=True)
    industry = _text(requirement, "industry", 300, required=True)
    area_lo, area_hi = AREA[_text(requirement, "areaRange", 32, required=True)]
    team = TEAM[_text(requirement, "teamSize", 32, required=True)]
    move = MOVE[_text(requirement, "moveInWindow", 32, required=True)]
    priorities = requirement["priorities"]
    if not isinstance(priorities, list) or not 1 <= len(priorities) <= len(PRIORITIES):
        raise ValueError
    if any(not isinstance(key, str) or key not in PRIORITIES for key in priorities):
        raise ValueError

    notes = [
        f"Fəaliyyət sahəsi: {industry}", f"Köçmə vaxtı: {move}",
        "Prioritetlər: " + ", ".join(PRIORITIES[key] for key in dict.fromkeys(priorities)),
        f"Üstün əlaqə üsulu: {CHANNEL[channel]}",
    ]
    if viewing:
        preference = _text(viewing, "preference", 120)
        date = _text(viewing, "requestedDate", 20)
        start = _text(viewing, "requestedTimeFrom", 20)
        end = _text(viewing, "requestedTimeTo", 20)
        requested = " ".join(x for x in [date, start, end] if x)
        if preference or requested:
            notes.append("Baxış istəyi (təsdiqlənməyib): " + " · ".join(x for x in [preference, requested] if x))
    other = _text(requirement, "otherRequirement", 500)
    if other:
        notes.append(f"Digər tələb: {other}")

    return {
        "full_name": full_name, "email": email, "phone": phone, "company_name": company,
        "source": LeadSource.WEBSITE, "source_note": "CityPoint · 06 Müraciət",
        "min_area_m2": area_lo, "max_area_m2": area_hi, "employee_count_raw": team,
        "message": "\n".join(notes),
    }


@csrf_exempt
@require_POST
def website_leads(request):
    # Brauzer sessiyasi yetmir: yalniz ayrica server tokeni ile.
    token = os.environ.get("CITYPOINT_ERP_LEADS_TOKEN", "").strip()
    owner = os.environ.get("CITYPOINT_ERP_LEADS_OWNER_EMAIL", "").strip()
    if len(token) < 32 or not owner:
        return JsonResponse({"error": "not_configured"}, status=503)
    header = request.headers.get("Authorization", "")
    if not compare_digest(header.encode(), f"Bearer {token}".encode()):
        return JsonResponse({"error": "unauthorized"}, status=401)
    if request.content_type != "application/json":
        return JsonResponse({"error": "unsupported_media_type"}, status=415)
    raw = request.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        return JsonResponse({"error": "payload_too_large"}, status=413)
    try:
        body = json.loads(raw)
        if not isinstance(body, dict) or (
            body.get("schema_version"), body.get("source_system"), body.get("intent")
        ) != ("1.0", "citypoint_web", "office_inquiry"):
            raise ValueError
        submitted_id, canonical_uuid = _parse_website_lead_id(body.get("lead_id"))
        if request.headers.get("Idempotency-Key") != f"citypoint:v1:lead:{submitted_id}":
            raise ValueError
        data = _lead_fields(body)
    except (KeyError, UnicodeError, ValueError, ValidationError):
        return JsonResponse({"error": "invalid_payload"}, status=422)

    # Canonical CRM external identity is always citypoint_web:<uuid>.
    external_id = f"citypoint_web:{canonical_uuid}"
    existing = _find_existing_lead(canonical_uuid)
    if existing:
        return JsonResponse({"lead_id": existing.pk, "created": False})

    actor = get_user_model().objects.filter(email__iexact=owner, is_active=True).first()
    if not actor or not can_view_crm(actor) or not can_mutate_crm(actor):
        return JsonResponse({"error": "sales_owner_not_configured"}, status=503)

    try:
        lead = CrmLeadService.create_lead(actor=actor, data=data, external_id=external_id)
    except (IntegrityError, ValidationError):
        # Eyni muraciet paralel geldikde unikal external_id ikinci lidi bloklayir.
        existing = _find_existing_lead(canonical_uuid)
        if existing:
            return JsonResponse({"lead_id": existing.pk, "created": False})
        raise
    return JsonResponse({"lead_id": lead.pk, "created": True}, status=201)

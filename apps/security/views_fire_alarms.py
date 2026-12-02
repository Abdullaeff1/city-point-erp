import json
from datetime import timedelta, timezone as datetime_timezone

from django import forms
from django.conf import settings
from django.core.exceptions import RequestDataTooBig, ValidationError
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.dateparse import parse_datetime
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView

from apps.accounts.mixins import SecurityPortalMixin
from apps.security.models import FireAlarmEvent, FireAlarmFeed, FireEventType

HEARTBEAT_MAX_AGE = timedelta(seconds=90)
MAX_PAYLOAD_BYTES = 8192


class FireEventPayload(forms.ModelForm):
    occurred_at = forms.CharField(max_length=64)

    class Meta:
        model = FireAlarmEvent
        fields = (
            "external_id", "event_type", "occurred_at", "panel",
            "point_address", "floor", "office", "message",
        )

    def clean_occurred_at(self):
        try:
            timestamp = parse_datetime(self.cleaned_data["occurred_at"])
            if timestamp is not None and timezone.is_aware(timestamp):
                return timestamp.astimezone(datetime_timezone.utc)
        except (ValueError, OverflowError):
            pass
        raise ValidationError("Send an ISO 8601 timestamp with a UTC offset.")

    def clean(self):
        data = super().clean()
        if data.get("event_type") == FireEventType.ALARM and not data.get("point_address"):
            self.add_error("point_address", "An alarm must include its point or zone address.")
        return data

    def validate_unique(self):
        # The ingest endpoint handles retries against the database constraint.
        pass


@csrf_exempt
@require_POST
def ingest_fire_alarm(request):
    token = settings.FIRE_ALARM_INGEST_TOKEN
    if not token:
        return JsonResponse({"error": "feed_not_configured"}, status=503)
    if not constant_time_compare(request.headers.get("Authorization", ""), f"Bearer {token}"):
        return JsonResponse(
            {"error": "unauthorized"}, status=401, headers={"WWW-Authenticate": "Bearer"}
        )
    if request.content_type != "application/json":
        return JsonResponse({"error": "expected_json"}, status=415)
    try:
        body = request.read(MAX_PAYLOAD_BYTES + 1)
        if len(body) > MAX_PAYLOAD_BYTES:
            return JsonResponse({"error": "payload_too_large"}, status=413)
        payload = json.loads(body.decode("utf-8"))
    except RequestDataTooBig:
        return JsonResponse({"error": "payload_too_large"}, status=413)
    except (UnicodeError, ValueError, RecursionError):
        return JsonResponse({"error": "invalid_json"}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"error": "expected_object"}, status=400)

    if payload == {"type": "heartbeat"}:
        FireAlarmFeed.objects.update_or_create(pk=1, defaults={"last_contact_at": timezone.now})
        return JsonResponse({"status": "ok"})

    form = FireEventPayload(payload)
    if any(key not in form.fields or not isinstance(value, str) for key, value in payload.items()):
        return JsonResponse({"error": "unknown_field_or_non_string_value"}, status=400)
    try:
        for value in payload.values():
            value.encode("utf-8")
    except UnicodeEncodeError:
        return JsonResponse({"error": "invalid_text"}, status=400)
    if not form.is_valid():
        return JsonResponse({"errors": form.errors.get_json_data()}, status=400)

    fields = form.cleaned_data.copy()
    external_id = fields.pop("external_id")
    event, created = FireAlarmEvent.objects.get_or_create(external_id=external_id, defaults=fields)
    if not created and any(getattr(event, key) != value for key, value in fields.items()):
        return JsonResponse({"error": "event_id_conflict"}, status=409)
    return JsonResponse({"status": "created" if created else "duplicate"}, status=201 if created else 200)


@method_decorator(never_cache, name="get")
class FireAlarmJournal(SecurityPortalMixin, TemplateView):
    template_name = "security/fire_alarms.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        configured = bool(settings.FIRE_ALARM_INGEST_TOKEN)
        last_contact = FireAlarmFeed.objects.filter(pk=1).values_list("last_contact_at", flat=True).first()
        context.update(
            configured=configured,
            last_contact=last_contact,
            contact_is_current=bool(last_contact and timezone.now() - last_contact <= HEARTBEAT_MAX_AGE),
            page_obj=Paginator(FireAlarmEvent.objects.all(), 50).get_page(self.request.GET.get("page")),
        )
        return context


class FireAlarmJournalFeed(FireAlarmJournal):
    template_name = "security/_fire_alarm_journal.html"

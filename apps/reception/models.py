import re

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

VEHICLE_PLATE_MAX_LENGTH = 32
_PLATE_DASHES = str.maketrans({ch: "-" for ch in "\u2010\u2011\u2012\u2013\u2014\u2212"})


# Azerbaijani plate: 2 digits, 1-2 letters, 3 digits - typed as 10-YS-508, "10 YS 508", 77YH221 ...
AZ_PLATE_RE = re.compile(r"^(\d{2})\s*-?\s*([A-Z]{1,2})\s*-?\s*(\d{3})$")


def normalize_vehicle_plate(value) -> str:
    """Trim, collapse whitespace, unify dash glyphs and upper-case a vehicle plate.

    Plates are text: leading zeros and foreign formats are kept as typed
    (``0012 AB``, ``B 1234 XY``). An Azerbaijani plate typed in any spacing
    (``77YH221``, ``77- ye-261``) is written in the standard ``77-YH-221`` form.
    """
    text = " ".join(str(value or "").translate(_PLATE_DASHES).split()).upper()
    match = AZ_PLATE_RE.match(text)
    if match:
        return "-".join(match.groups())
    return text


class VisitStatus(models.TextChoices):
    PRE_REGISTERED = "pre_registered", _("Əvvəlcədən qeyd")
    WAITING = "waiting", _("Gözləyir")
    INSIDE = "inside", _("İçəridə")
    LEFT = "left", _("Çıxış edib")
    CANCELLED = "cancelled", _("Ləğv")
    NO_SHOW = "no_show", _("Gəlməyib")
    RETURN_PENDING = "return_pending", _("Vəsiqə gözləyir")


class VisitorAccessStatus(models.TextChoices):
    PENDING = "pending", _("Gözləmədə")
    ACTIVE = "active", _("Aktiv")
    EXPIRED = "expired", _("Bitib")
    REVOKED = "revoked", _("Ləğv edilib")
    FAILED = "failed", _("Uğursuz")


class SyncStatus(models.TextChoices):
    PENDING = "pending", _("Gözləmədə")
    SUCCESS = "success", _("Uğurlu")
    ERROR = "error", _("Xəta")


class VisitorType(models.Model):
    code = models.SlugField(unique=True)
    name = models.CharField(max_length=120)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class Guest(models.Model):
    first_name = models.CharField(max_length=80, blank=True)
    last_name = models.CharField(max_length=80, blank=True)
    # Kept for migration/compat; prefer first_name + last_name
    full_name = models.CharField(max_length=160, blank=True)
    # Şəxsiyyət vəsiqəsi seriya № (köhnə ad: fin_code — DB uyğunluğu üçün saxlanılır)
    fin_code = models.CharField(
        _("Seriya nömrəsi"),
        max_length=32,
        blank=True,
        db_index=True,
        help_text=_("Şəxsiyyət vəsiqəsindəki seriya nömrəsi"),
    )
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=64, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["last_name", "first_name", "full_name"]

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        parts = f"{self.first_name} {self.last_name}".strip()
        return parts or self.full_name or "—"

    def save(self, *args, **kwargs):
        if self.fin_code:
            self.fin_code = normalize_fin(self.fin_code)
        if not self.full_name and (self.first_name or self.last_name):
            self.full_name = f"{self.first_name} {self.last_name}".strip()
        if (self.first_name or self.last_name) is not None and self.full_name and not self.first_name:
            # leave as-is if only full_name set
            pass
        super().save(*args, **kwargs)


def normalize_fin(value: str) -> str:
    """Normalize ID serial / legacy FIN to uppercase alphanumeric."""
    return "".join(ch for ch in (value or "").upper().strip() if ch.isalnum())


def mask_fin(value: str) -> str:
    """Mask sensitive ID serial for display without view_sensitive_data."""
    fin = normalize_fin(value)
    if len(fin) < 5:
        return "****" if fin else "—"
    return f"{fin[:3]}****{fin[-2:]}"


# Aliases — reception uses ID document series number (not FIN)
normalize_id_serial = normalize_fin
mask_id_serial = mask_fin


class GuestListImport(models.Model):
    """One uploaded guest list for a company on a date."""

    company = models.ForeignKey(
        "residents.ResidentCompany",
        on_delete=models.CASCADE,
        related_name="guest_list_imports",
    )
    scheduled_for = models.DateField()
    preview_id = models.UUIDField(null=True, editable=False)
    filename = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="guest_list_imports",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["preview_id", "company", "scheduled_for"],
                name="reception_guest_list_preview_group",
            )
        ]

    def __str__(self):
        return f"{self.company} · {self.scheduled_for}"


class GuestVisit(models.Model):
    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name="visits")
    company = models.ForeignKey(
        "residents.ResidentCompany", on_delete=models.CASCADE, related_name="guest_visits"
    )
    host = models.ForeignKey(
        "residents.ResidentEmployee",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="hosted_visits",
    )
    visit_type = models.ForeignKey(
        VisitorType,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="visits",
    )
    floor = models.ForeignKey("property.Floor", null=True, blank=True, on_delete=models.SET_NULL)
    space = models.ForeignKey("property.Space", null=True, blank=True, on_delete=models.SET_NULL)
    location_note = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=VisitStatus.choices, default=VisitStatus.WAITING)
    scheduled_for = models.DateField(default=timezone.localdate)
    check_in_at = models.DateTimeField(null=True, blank=True)
    check_out_at = models.DateTimeField(null=True, blank=True)
    # Known physical/electronic departure when recorded; null = unknown actual exit time.
    actual_departure_at = models.DateTimeField(null=True, blank=True)
    # When the visit was administratively closed (actor action), distinct from departure.
    check_out_recorded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    pre_registered = models.BooleanField(default=False)
    invite_code = models.CharField(max_length=32, blank=True, db_index=True)
    expected_arrival = models.DateTimeField(null=True, blank=True)
    created_by_portal_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="portal_guest_visits",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_guest_visits",
    )
    list_import = models.ForeignKey(
        GuestListImport,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="visits",
    )
    # Set when the whole saved bulk batch (``list_import``) was cancelled before check-in:
    # the visit is CANCELLED (audited) and no longer shown in the reception journal.
    batch_cancelled_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # Optional vehicle plate of THIS visit (a returning guest may arrive in another car);
    # stored as text, never as a number, so leading zeros and foreign formats survive.
    vehicle_plate = models.CharField(max_length=VEHICLE_PLATE_MAX_LENGTH, blank=True, default="")
    id_document_held = models.BooleanField(default=False)
    id_document_returned_at = models.DateTimeField(null=True, blank=True)
    document_note = models.CharField(max_length=255, blank=True)
    id_override_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-check_in_at", "-created_at"]

    def __str__(self):
        return f"{self.guest} / {self.company}"

    @property
    def id_document_label(self):
        if self.id_document_returned_at:
            return _("Qaytarılıb")
        if self.id_document_held:
            return _("Alınıb")
        if self.status == VisitStatus.RETURN_PENDING:
            return _("Qaytarılmayıb")
        return _("—")


class VisitorAccess(models.Model):
    visit = models.OneToOneField(GuestVisit, on_delete=models.CASCADE, related_name="visitor_access")
    provider = models.CharField(max_length=64, default="mock")
    external_id = models.CharField(max_length=128, blank=True)
    credential = models.CharField(max_length=128, blank=True)
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=16, choices=VisitorAccessStatus.choices, default=VisitorAccessStatus.PENDING
    )
    sync_status = models.CharField(max_length=16, choices=SyncStatus.choices, default=SyncStatus.PENDING)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.visit_id}:{self.status}"

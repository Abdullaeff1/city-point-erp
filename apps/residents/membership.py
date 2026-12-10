"""Cari rezident şirkət siyahısı: üzvlük siyasəti və TƏK sorğu.

Bütün «cari rezidentlər» göstəriciləri (kataloq, dashboard sayı, şirkət seçiciləri)
``current_resident_companies()`` üzərindən gedir. Üzvlüyü kimin təyin etdiyi
(``ACTIVE_POLICY``) yalnız bu modulda saxlanılır — sonradan siyasət yüklənmiş
müqavilələrə keçirilsə, dəyişiklik ``is_eligible`` funksiyasında olacaq.

Tarixi mühasibat/faktura/qalıq məlumatı bu sorğuya bağlı DEYİL: keçmiş rezident
(``is_current_resident=False``) üçün şirkət kartı, fakturalar və borc qalıqları
slug/id ilə əvvəlki kimi açılır; ``former_resident_companies()`` isə onları siyahılayır.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import QuerySet

from apps.residents.models import CompanyStatus, ResidentCompany

# Aktiv siyasət. Sonrakı iş: "uploaded_contracts" əlavə edilib is_eligible-də budaqlanacaq.
POLICY_AXTRAX_EMPLOYEES = "axtrax_employees"
ACTIVE_POLICY = POLICY_AXTRAX_EMPLOYEES

# AxTrax-da bloklanmış (bAccessDenied) işçi «təyin edilmiş əməkdaş» sayılmır:
# ResidentEmployee.is_active = AxTrax enabled (mövcud təsnifat).
COUNT_BLOCKED_EMPLOYEES = False

# Ad üzrə mümkün qeyri-icarəçi qruplar — avtomatik çıxarılmır, yalnız yoxlamaya işarələnir.
# (Çıxarmaq üçün mövcud mexanizm: slug-ı INTERNAL_COMPANY_SLUGS-a əlavə etmək.)
NON_TENANT_NAME_HINTS = (
    "qonaq",
    "guest",
    "visitor",
    "ziyarət",
    "ziyaret",
    "mərtəbə",
    "mertebe",
    "floor",
)


@dataclass(frozen=True)
class MembershipEvidence:
    """Siyasətin qərar üçün gördüyü fakt (mənbədən)."""

    in_source: bool
    assigned_employees: int
    enabled_employees: int

    @property
    def counted_employees(self) -> int:
        return self.assigned_employees if COUNT_BLOCKED_EMPLOYEES else self.enabled_employees


def is_eligible(evidence: MembershipEvidence) -> bool:
    """Şirkət cari rezidentdirmi? Qayda yalnız burada."""
    if ACTIVE_POLICY == POLICY_AXTRAX_EMPLOYEES:
        return evidence.in_source and evidence.counted_employees >= 1
    raise NotImplementedError(f"Naməlum rezident üzvlük siyasəti: {ACTIVE_POLICY}")


def looks_like_non_tenant_group(name: str) -> bool:
    text = (name or "").casefold()
    return any(hint in text for hint in NON_TENANT_NAME_HINTS)


def current_resident_companies(queryset: QuerySet | None = None) -> QuerySet:
    """Cari rezident şirkətlər — bütün portallar üçün vahid sorğu."""
    qs = ResidentCompany.objects.all() if queryset is None else queryset
    return qs.filter(
        is_internal=False,
        is_archived=False,
        status=CompanyStatus.ACTIVE,
        is_current_resident=True,
    )


def former_resident_companies(queryset: QuerySet | None = None) -> QuerySet:
    """Operator olmayan, amma cari siyahıda olmayan şirkətlər (tarixi məlumat açıqdır)."""
    qs = ResidentCompany.objects.all() if queryset is None else queryset
    current_ids = current_resident_companies().values("pk")
    return qs.filter(is_internal=False).exclude(pk__in=current_ids)

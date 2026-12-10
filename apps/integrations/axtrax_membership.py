"""AxTrax NG → cari rezident üzvlüyü: snapshot, doğrulama, uzlaşdırma, tətbiq.

AxTrax yalnız oxunur. Üzvlük bayrağı (``ResidentCompany.is_current_resident``)
YALNIZ uğurla bitmiş və doğrulanmış sinxron daxilində dəyişir; uğursuz/natamam
oxuma sonuncu təsdiqlənmiş siyahını saxlayır. Qayda özü
``apps.residents.membership.is_eligible``-dədir.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from apps.integrations.models import ExternalIdentity, SyncLog, SyncStatus
from apps.residents.membership import (
    MembershipEvidence,
    is_eligible,
    looks_like_non_tenant_group,
)
from apps.residents.models import ResidentCompany, ResidentEmployee

AXTRAX_SYSTEM = "axtraxng"

# Doğrulama: mənbədən oxunan aktiv işçi/şirkət sayı son təsdiqlənmişin bu hissəsindən
# aşağı düşərsə, oxu natamam sayılır (sinxron rədd edilir, siyahı dəyişmir).
DEFAULT_MIN_RETAIN_RATIO = 0.5
MIN_BASELINE_FOR_RATIO = 10
# Fayl ixracı yalnız təzə olduqda üzvlüyü dəyişə bilər.
EXPORT_MAX_AGE = timedelta(hours=24)

BUCKET_QUALIFIES = "qualifies"
BUCKET_ZERO = "zero_employees"
BUCKET_ABSENT = "absent_from_source"


class PeopleSyncValidationError(RuntimeError):
    """Mənbə oxunuşu natamam/etibarsızdır — üzvlük dəyişdirilmir."""


@dataclass
class Department:
    department_id: int
    name: str
    parent_id: int | None = None
    assigned: set[int] = field(default_factory=set)  # fərqli (kanonik) işçi id-ləri
    enabled: set[int] = field(default_factory=set)


@dataclass
class Snapshot:
    departments: dict[int, Department]
    departments_known: bool  # mənbə bütün departamentləri (işçisizləri də) verir?
    hierarchy_known: bool
    source: str


@dataclass
class CompanyDecision:
    company: ResidentCompany
    dept_ids: list[int]
    evidence: MembershipEvidence
    eligible: bool
    bucket: str
    review: str = ""


def _canonical_emp(raw_emp_id: int) -> int:
    from apps.integrations.axtrax_people_sync import AXTRAX_EMP_ALIASES

    return AXTRAX_EMP_ALIASES.get(int(raw_emp_id), int(raw_emp_id))


def snapshot_from_payload(payload: dict) -> Snapshot:
    """Payload-dan: hər departamentdə FƏRQLİ işçilər (çox kart/hadisə say artırmır)."""
    from apps.integrations.axtrax_people_sync import _group_rows

    grouped = _group_rows(payload.get("rows") or [])
    depts: dict[int, Department] = {}
    listed = payload.get("departments")
    if isinstance(listed, list):
        for raw in listed:
            dept_id = int(raw["id"])
            parent = raw.get("parent_id")
            depts[dept_id] = Department(
                department_id=dept_id,
                name=str(raw.get("name") or "").strip(),
                parent_id=None if parent in (None, "", 0) else int(parent),
            )
    for dept_id, row in grouped.items():
        dept = depts.setdefault(
            dept_id,
            Department(department_id=dept_id, name=str(row["department_name"]).strip()),
        )
        for emp in row["employees"].values():
            canon = _canonical_emp(emp["employee_id"])
            dept.assigned.add(canon)
            if emp.get("is_enabled", True):
                dept.enabled.add(canon)
    return Snapshot(
        departments=depts,
        departments_known=isinstance(listed, list),
        hierarchy_known=bool(payload.get("hierarchy_column")),
        source=str(payload.get("source") or "payload"),
    )


def snapshot_from_mirror() -> Snapshot:
    """ERP güzgüsündən (sonuncu uğurlu sinxron) — canlı mənbə əlçatmaz olanda dry-run üçün."""
    company_ct = ContentType.objects.get_for_model(ResidentCompany)
    employee_ct = ContentType.objects.get_for_model(ResidentEmployee)
    depts: dict[int, Department] = {}
    company_by_dept: dict[int, int] = {}
    for ident in ExternalIdentity.objects.filter(
        system=AXTRAX_SYSTEM, external_id__startswith="dept:", entity_type=company_ct
    ):
        try:
            dept_id = int(str(ident.external_id).split(":", 1)[1])
        except (IndexError, ValueError):
            continue
        company_by_dept[dept_id] = ident.entity_id
    names = dict(
        ResidentCompany.objects.filter(pk__in=set(company_by_dept.values())).values_list("pk", "name")
    )
    linked_emp_ids = set(
        ExternalIdentity.objects.filter(
            system=AXTRAX_SYSTEM, external_id__startswith="emp:", entity_type=employee_ct
        ).values_list("entity_id", flat=True)
    )
    company_depts: dict[int, list[int]] = {}
    for dept_id, company_pk in company_by_dept.items():
        depts[dept_id] = Department(department_id=dept_id, name=names.get(company_pk, ""))
        company_depts.setdefault(company_pk, []).append(dept_id)
    for emp in ResidentEmployee.objects.filter(
        company_id__in=company_depts.keys(), pk__in=linked_emp_ids
    ).values("pk", "company_id", "is_active"):
        # Bir şirkət bir neçə departamentə bağlıdırsa, işçi ilk (ən kiçik id) departamentə yazılır.
        dept_id = sorted(company_depts[emp["company_id"]])[0]
        depts[dept_id].assigned.add(emp["pk"])
        if emp["is_active"]:
            depts[dept_id].enabled.add(emp["pk"])
    return Snapshot(
        departments=depts, departments_known=False, hierarchy_known=False, source="ERP güzgüsü"
    )


def company_dept_links() -> dict[int, list[int]]:
    """company_pk → [AxTrax department id]."""
    company_ct = ContentType.objects.get_for_model(ResidentCompany)
    links: dict[int, list[int]] = {}
    for ident in ExternalIdentity.objects.filter(
        system=AXTRAX_SYSTEM, external_id__startswith="dept:", entity_type=company_ct
    ):
        try:
            dept_id = int(str(ident.external_id).split(":", 1)[1])
        except (IndexError, ValueError):
            continue
        links.setdefault(ident.entity_id, []).append(dept_id)
    return links


def _norm(name: str) -> str:
    return " ".join((name or "").casefold().split())


def build_decisions(snapshot: Snapshot) -> dict:
    """Şirkət-şirkət qərarlar + ERP-də olmayan + qeyri-müəyyənliklər (yazmır)."""
    links = company_dept_links()
    companies = list(ResidentCompany.objects.filter(is_internal=False).order_by("name", "id"))
    linked_dept_ids = {d for ids in links.values() for d in ids}

    children: dict[int, list[int]] = {}
    for dept in snapshot.departments.values():
        if dept.parent_id:
            children.setdefault(dept.parent_id, []).append(dept.department_id)

    ambiguities: list[dict] = []
    name_count: dict[str, list[ResidentCompany]] = {}
    for company in companies:
        name_count.setdefault(_norm(company.name), []).append(company)

    unlinked_dept_by_name: dict[str, list[Department]] = {}
    for dept in snapshot.departments.values():
        if dept.department_id not in linked_dept_ids:
            unlinked_dept_by_name.setdefault(_norm(dept.name), []).append(dept)

    decisions: list[CompanyDecision] = []
    for company in companies:
        dept_ids = sorted(links.get(company.pk, []))
        assigned: set[int] = set()
        enabled: set[int] = set()
        in_source = False
        for dept_id in dept_ids:
            dept = snapshot.departments.get(dept_id)
            if dept is not None:
                in_source = True
                assigned |= dept.assigned
                enabled |= dept.enabled
        if dept_ids and not snapshot.departments_known:
            # Güzgü/fayl: departament sətri yoxdursa «işçisiz» sayılır, silinib-silinmədiyi bilinmir.
            in_source = True
        evidence = MembershipEvidence(
            in_source=in_source,
            assigned_employees=len(assigned),
            enabled_employees=len(enabled),
        )
        eligible = is_eligible(evidence)
        if not dept_ids or not in_source:
            bucket = BUCKET_ABSENT
        elif not eligible:
            bucket = BUCKET_ZERO
        else:
            bucket = BUCKET_QUALIFIES

        review = ""
        key = _norm(company.name)
        if len(name_count.get(key, [])) > 1:
            others = [c for c in name_count[key] if c.pk != company.pk]
            review = "Eyni adlı şirkət var (ID: %s) — birləşdirilməyib" % ", ".join(
                str(c.pk) for c in others
            )
            ambiguities.append({"kind": "duplicate_name", "company": company, "detail": review})
        elif not dept_ids and key in unlinked_dept_by_name:
            depts = unlinked_dept_by_name[key]
            review = "AxTrax-da eyni adlı departament var (ID: %s) — bağlanmayıb" % ", ".join(
                str(d.department_id) for d in depts
            )
            ambiguities.append({"kind": "name_match_unlinked", "company": company, "detail": review})
        if not review and looks_like_non_tenant_group(company.name) and dept_ids:
            review = "Mümkün qeyri-icarəçi qrup (qonaq/mərtəbə) — təsdiq tələb olunur"
            ambiguities.append({"kind": "non_tenant_group", "company": company, "detail": review})
        if not review and snapshot.hierarchy_known:
            for dept_id in dept_ids:
                dept = snapshot.departments.get(dept_id)
                if dept and (dept.parent_id or dept_id in children):
                    review = "Departament iyerarxiyasının bir hissəsidir (ata/alt) — təsdiq tələb olunur"
                    ambiguities.append(
                        {"kind": "hierarchy", "company": company, "detail": review}
                    )
                    break
        decisions.append(
            CompanyDecision(
                company=company,
                dept_ids=dept_ids,
                evidence=evidence,
                eligible=eligible,
                bucket=bucket,
                review=review[:200],
            )
        )

    missing = [
        dept
        for dept in snapshot.departments.values()
        if dept.department_id not in linked_dept_ids
        and is_eligible(MembershipEvidence(True, len(dept.assigned), len(dept.enabled)))
    ]
    missing.sort(key=lambda d: (d.name, d.department_id))
    for dept in snapshot.departments.values():
        if dept.department_id in linked_dept_ids:
            continue
        if looks_like_non_tenant_group(dept.name):
            ambiguities.append(
                {
                    "kind": "non_tenant_group",
                    "department": dept,
                    "detail": "Mümkün qeyri-icarəçi qrup (qonaq/mərtəbə)",
                }
            )
    return {"decisions": decisions, "missing_in_erp": missing, "ambiguities": ambiguities}


def summarize(result: dict) -> dict:
    buckets = {BUCKET_QUALIFIES: [], BUCKET_ZERO: [], BUCKET_ABSENT: []}
    for decision in result["decisions"]:
        buckets[decision.bucket].append(decision)
    return buckets


def apply_membership(result: dict, *, stats: dict, now=None) -> dict:
    """Qərarları bazaya yaz (idempotent: yalnız fərqli sətirlər dəyişir)."""
    now = now or timezone.now()
    became, left, unchanged, flagged = [], [], 0, 0
    for decision in result["decisions"]:
        company = decision.company
        updates: dict = {}
        if company.is_current_resident != decision.eligible:
            updates["is_current_resident"] = decision.eligible
            updates["membership_changed_at"] = now
            (became if decision.eligible else left).append(company.pk)
        count = decision.evidence.counted_employees
        if company.membership_employee_count != count:
            updates["membership_employee_count"] = count
        if (company.membership_review or "") != decision.review:
            updates["membership_review"] = decision.review
        if decision.review:
            flagged += 1
        if updates:
            # update(): updated_at/imza dəyişmir, signal yoxdur — yalnız üzvlük sütunları.
            ResidentCompany.objects.filter(pk=company.pk).update(**updates)
        else:
            unchanged += 1
    stats["membership_became_current"] = len(became)
    stats["membership_left_current"] = len(left)
    stats["membership_unchanged"] = unchanged
    stats["membership_flagged"] = flagged
    stats["membership_current_total"] = sum(1 for d in result["decisions"] if d.eligible)
    SyncLog.objects.create(
        system=AXTRAX_SYSTEM,
        operation="resident_membership",
        status=SyncStatus.SUCCESS,
        response_payload={
            "became_current": became,
            "left_current": left,
            "current_total": stats["membership_current_total"],
            "missing_in_erp": [d.department_id for d in result["missing_in_erp"]],
        },
    )
    return stats


def _active_linked_baseline() -> tuple[int, int]:
    """(aktiv bağlı işçi sayı, cari şirkət sayı) — sonuncu təsdiqlənmiş vəziyyət."""
    employee_ct = ContentType.objects.get_for_model(ResidentEmployee)
    linked = ExternalIdentity.objects.filter(
        system=AXTRAX_SYSTEM, external_id__startswith="emp:", entity_type=employee_ct
    ).values_list("entity_id", flat=True)
    employees = ResidentEmployee.objects.filter(pk__in=linked, is_active=True).count()
    from apps.residents.membership import current_resident_companies

    companies = current_resident_companies().filter(
        pk__in=list(company_dept_links().keys())
    ).count()
    return employees, companies


def validate_payload(payload: dict, *, live: bool, now: datetime | None = None) -> Snapshot:
    """Üzvlüyü dəyişməzdən əvvəl oxunuşun tamlığını yoxla; pozulubsa PeopleSyncValidationError."""
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise PeopleSyncValidationError("AxTrax işçi siyahısı boşdur və ya oxunmayıb.")
    try:
        snapshot = snapshot_from_payload(payload)
    except (KeyError, TypeError, ValueError) as exc:
        raise PeopleSyncValidationError(f"AxTrax sətirləri etibarsızdır: {exc}") from exc

    expected = payload.get("expected_employee_count")
    if payload.get("complete") is not True or expected is None:
        raise PeopleSyncValidationError("AxTrax oxunuşunun tamlığı təsdiqlənməyib.")
    raw_distinct = {int(row["employee_id"]) for row in rows}
    if len(raw_distinct) != expected or payload.get("row_count", len(rows)) != len(rows):
        raise PeopleSyncValidationError(
            f"AxTrax işçi sayı uyğun deyil: oxunan {len(raw_distinct)}, gözlənilən {expected}."
        )
    if not live:
        exported_at = payload.get("exported_at")
        try:
            stamp = datetime.fromisoformat(str(exported_at))
        except (TypeError, ValueError):
            raise PeopleSyncValidationError("İxracın tarixi yoxdur — üzvlük dəyişdirilmir.") from None
        if timezone.is_naive(stamp):
            stamp = timezone.make_aware(stamp)
        if (now or timezone.now()) - stamp > EXPORT_MAX_AGE:
            raise PeopleSyncValidationError("İxrac köhnədir (>24 saat) — üzvlük dəyişdirilmir.")

    ratio = float(getattr(settings, "AXTRAX_MEMBERSHIP_MIN_RETAIN_RATIO", DEFAULT_MIN_RETAIN_RATIO))
    base_employees, base_companies = _active_linked_baseline()
    enabled_now = {emp for dept in snapshot.departments.values() for emp in dept.enabled}
    if base_employees >= MIN_BASELINE_FOR_RATIO and len(enabled_now) < base_employees * ratio:
        raise PeopleSyncValidationError(
            f"Aktiv işçi sayı kəskin azalıb ({base_employees} → {len(enabled_now)}); oxunuş natamam ehtimalı."
        )
    companies_now = sum(1 for d in snapshot.departments.values() if d.enabled)
    if base_companies >= MIN_BASELINE_FOR_RATIO and companies_now < base_companies * ratio:
        raise PeopleSyncValidationError(
            f"İşçisi olan şirkət sayı kəskin azalıb ({base_companies} → {companies_now}); oxunuş natamam ehtimalı."
        )
    return snapshot


def record_validation_failure(exc: Exception, payload: dict | None) -> None:
    """Rədd edilən sinxronu yaz (üzvlük toxunulmaz qalır)."""
    SyncLog.objects.create(
        system=AXTRAX_SYSTEM,
        operation="resident_membership",
        status=SyncStatus.ERROR,
        request_payload={"row_count": (payload or {}).get("row_count")},
        error_message=str(exc)[:2000],
    )

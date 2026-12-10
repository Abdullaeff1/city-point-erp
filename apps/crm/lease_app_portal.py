"""Shared lease-application (Müqavilə müraciətləri) logic for every portal that shows it.

CRM (``/erp/crm/lease-applications/``) and Finance (``/finance/lease-applications/``)
read and write the *same* ``LeaseApplication`` rows through this module. Only the
URL namespace, the layout template and the set of POST actions a portal may expose
differ — the query, the KPI strip, the tabs, the pagination and the action handling
live here once.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qsl, urlencode, urlsplit

from django.contrib import messages
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _

from apps.crm.access import can_mutate_crm, can_review_lease_application
from apps.crm.models import LeaseApplication, LeaseApplicationStatus
from apps.crm.services import LeaseApplicationService

LIST_PAGE_SIZE = 50

# Accountant / management review actions (Finance may expose these).
REVIEW_ACTIONS = frozenset({"accept", "return", "lease_draft", "complete", "fitout_wo"})
# Sales-only actions — never exposed from the Finance portal.
SALES_ACTIONS = frozenset({"update", "submit", "cancel"})
ALL_ACTIONS = REVIEW_ACTIONS | SALES_ACTIONS

ACCOUNTING_QUEUE_STATUSES = (
    LeaseApplicationStatus.SUBMITTED_TO_ACCOUNTING,
    LeaseApplicationStatus.UNDER_REVIEW,
    LeaseApplicationStatus.LEASE_DRAFT_CREATED,
)


def _dec(raw):
    if raw in (None, ""):
        return None
    try:
        return Decimal(str(raw).replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def lease_application_queryset(user, params):
    """Filtered list — identical for every portal (status filter + accountant queue)."""
    qs = LeaseApplication.objects.select_related(
        "offer", "space", "lease", "opportunity", "submitted_by"
    ).order_by("-created_at")
    status = params.get("status")
    if status:
        qs = qs.filter(status=status)
    if can_review_lease_application(user) and params.get("queue") == "1":
        qs = qs.filter(status__in=ACCOUNTING_QUEUE_STATUSES)
    return qs


def _kpi(label, value, *, url: str = "") -> dict:
    item = {"label": label, "value": value, "meta": ""}
    if url:
        item["url"] = url
    return item


def _tab(label, url: str, active: bool, count=None) -> dict:
    return {"label": label, "url": url, "active": active, "count": count}


def lease_application_list_context(request, *, list_url: str) -> dict:
    """KPI strip, filter tabs and filter state for the list, bound to ``list_url``."""
    status = request.GET.get("status") or ""
    queue = request.GET.get("queue") or ""
    base = LeaseApplication.objects.all()
    total = base.count()
    draft = base.filter(status=LeaseApplicationStatus.DRAFT).count()
    returned = base.filter(status=LeaseApplicationStatus.RETURNED_FOR_CORRECTION).count()
    accounting = base.filter(status__in=ACCOUNTING_QUEUE_STATUSES).count()

    def _url(*, st="", q=""):
        params = request.GET.copy()
        params.pop("page", None)  # a new filter always starts at page 1
        if st:
            params["status"] = st
        else:
            params.pop("status", None)
        if q:
            params["queue"] = q
        else:
            params.pop("queue", None)
        qs = params.urlencode()
        return list_url + (f"?{qs}" if qs else "")

    return {
        "list_total": total,
        "kpi_items": [
            _kpi(_("Müraciətlər"), total),
            _kpi(_("Qaralama"), draft, url=_url(st=LeaseApplicationStatus.DRAFT)),
            _kpi(_("Mühasib növbəsi"), accounting, url=_url(q="1")),
            _kpi(
                _("Düzəliş"),
                returned,
                url=_url(st=LeaseApplicationStatus.RETURNED_FOR_CORRECTION),
            ),
        ],
        "filter_tabs": [
            _tab(_("Hamısı"), _url(), status == "" and queue == "", total),
            _tab(
                _("Qaralama"),
                _url(st=LeaseApplicationStatus.DRAFT),
                status == LeaseApplicationStatus.DRAFT,
                draft,
            ),
            _tab(_("Mühasib"), _url(q="1"), queue == "1", accounting),
            _tab(
                _("Düzəliş"),
                _url(st=LeaseApplicationStatus.RETURNED_FOR_CORRECTION),
                status == LeaseApplicationStatus.RETURNED_FOR_CORRECTION,
                returned,
            ),
        ],
        "statuses": LeaseApplicationStatus.choices,
        "filters": request.GET,
        "list_url": list_url,
    }


def pager_querystring(request) -> str:
    """Current filters without ``page`` — prefix for the pager links."""
    params = request.GET.copy()
    params.pop("page", None)
    return params.urlencode()


def safe_return_to_list(request, list_path: str) -> str:
    """Return the ``from=`` target only when it is this portal's own list page.

    This keeps the accountant's filters and page number on the way back, and can
    never be abused to jump to an arbitrary or foreign-portal URL.
    """
    raw = (request.GET.get("from") or "").strip()
    if not raw or not raw.startswith("/"):
        return list_path
    parts = urlsplit(raw)
    if parts.netloc or parts.scheme or parts.path != list_path:
        return list_path
    items = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "from"]
    return list_path + (f"?{urlencode(items)}" if items else "")


def detail_url_with_from(detail_url: str, list_full_path: str) -> str:
    """Detail link that remembers the exact filtered/paginated list it came from."""
    from apps.core.portal_nav import append_from_param

    return append_from_param(detail_url, list_full_path)


def apply_lease_application_action(request, app: LeaseApplication, *, allowed_actions) -> LeaseApplication:
    """Run one POST action through ``LeaseApplicationService`` (service layer re-checks ACL).

    ``allowed_actions`` is the portal-level allow-list. Anything outside it is a
    permission error (HTTP 403) before any service is touched.
    """
    from django.core.exceptions import PermissionDenied

    action = request.POST.get("action") or ""
    if action not in ALL_ACTIONS or action not in allowed_actions:
        raise PermissionDenied(_("Bu əməliyyat bu portaldan icra olunmur."))
    try:
        if action == "update":
            is_legal = request.POST.get("is_legal_entity", "1") == "1"
            checklist = {
                "voen": request.POST.get("chk_voen") == "on",
                "bank": request.POST.get("chk_bank") == "on",
                "registry": (request.POST.get("chk_registry") == "on") if is_legal else False,
            }
            LeaseApplicationService.update_draft(
                app,
                actor=request.user,
                data={
                    "person_name": request.POST.get("person_name", ""),
                    "tax_id": request.POST.get("tax_id", ""),
                    "legal_address": request.POST.get("legal_address", ""),
                    "actual_address": request.POST.get("actual_address", ""),
                    "floor_label": request.POST.get("floor_label", ""),
                    "space_label": request.POST.get("space_label", ""),
                    "use_purpose": request.POST.get("use_purpose", ""),
                    "rent_rate_per_m2": _dec(request.POST.get("rent_rate_per_m2")),
                    "monthly_rent_net": _dec(request.POST.get("monthly_rent_net")),
                    "deposit_amount": _dec(request.POST.get("deposit_amount")),
                    "rent_free_note": request.POST.get("rent_free_note", ""),
                    "cleaning_included": request.POST.get("cleaning_included") == "on",
                    "tea_service_included": request.POST.get("tea_service_included") == "on",
                    "lease_start": parse_date(request.POST.get("lease_start") or "") or None,
                    "lease_end": parse_date(request.POST.get("lease_end") or "") or None,
                    "application_date": parse_date(request.POST.get("application_date") or "")
                    or None,
                    "bank_requisites": {
                        "currency": request.POST.get("bank_currency", ""),
                        "bank_name": request.POST.get("bank_name", ""),
                        "branch_code": request.POST.get("bank_branch_code", ""),
                        "voen": request.POST.get("bank_voen", ""),
                        "swift": request.POST.get("bank_swift", ""),
                        "current_account": request.POST.get("bank_current_account", ""),
                        "correspondent": request.POST.get("bank_correspondent", ""),
                    },
                    "fit_out_notes": request.POST.get("fit_out_notes", ""),
                    "extra_notes": request.POST.get("extra_notes", ""),
                    "signer_title_name": request.POST.get("signer_title_name", ""),
                    "sales_notes": request.POST.get("sales_notes", ""),
                    "is_legal_entity": is_legal,
                    "attachment_checklist": checklist,
                },
            )
            messages.success(request, "Forma yeniləndi.")
        elif action == "submit":
            LeaseApplicationService.submit_to_accounting(app, actor=request.user)
            messages.success(request, "Mühasibə göndərildi.")
        elif action == "accept":
            LeaseApplicationService.accountant_accept(
                app, actor=request.user, notes=request.POST.get("accountant_notes", "")
            )
            messages.success(request, "Baxışa alındı.")
        elif action == "return":
            LeaseApplicationService.accountant_return(
                app, actor=request.user, notes=request.POST.get("accountant_notes", "")
            )
            messages.success(request, "Düzəlişə qaytarıldı.")
        elif action == "lease_draft":
            app = LeaseApplicationService.create_lease_draft(app, actor=request.user)
            messages.success(request, f"İcarə qaralaması: {app.lease.code if app.lease_id else ''}")
        elif action == "cancel":
            LeaseApplicationService.cancel_lease_application(
                app, actor=request.user, reason=request.POST.get("reason", "")
            )
            messages.success(request, "Müraciət ləğv edildi.")
        elif action == "fitout_wo":
            wo = LeaseApplicationService.create_fit_out_work_order(
                app,
                actor=request.user,
                pay_note=request.POST.get("pay_note", ""),
            )
            messages.success(request, f"Fit-out iş əmri: {wo.code}")
        elif action == "complete":
            LeaseApplicationService.mark_signed_and_complete(app, actor=request.user)
            messages.success(request, "Tamamlandı — imzalanmış sənədlər qeyd olundu.")
    except Exception as exc:  # noqa: BLE001
        messages.error(request, str(exc))
    return app


def detail_context(user, application: LeaseApplication, *, mutate_ui: bool) -> dict:
    """Permission flags + bank requisites shared by every detail layout."""
    return {
        "application": application,
        "can_mutate": bool(mutate_ui and can_mutate_crm(user)),
        "can_review": can_review_lease_application(user),
        "bank_requisites": application.bank_requisites or {},
    }

"""One-step portal back navigation — validated internal destinations."""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

# Path prefixes a signed-in operator/resident may return to.
_ALLOWED_PREFIXES = (
    "/erp/",
    "/finance/",
    "/security/",
    "/portal/",
    "/management/",
)

_HOME_URL_NAMES = frozenset(
    {
        "dashboard",
        "supply_dashboard",
        "reception",
        "home",
    }
)

# Paths that should not become stack entries (downloads, language, auth).
_NON_NAV_PREFIXES = (
    "/i18n/",
    "/login",
    "/logout",
    "/go/",
    "/nav/",
    "/static/",
    "/media/",
    "/accounts/password",
)


def normalize_portal_path(url: str) -> str:
    """Return path + query without fragment; strip nested ``from`` to limit size."""
    if not url:
        return ""
    parts = urlsplit(url)
    path = parts.path or "/"
    query_items = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k != "from"
    ]
    query = urlencode(query_items)
    return urlunsplit(("", "", path, query, ""))


def is_non_navigable_path(path: str) -> bool:
    path = path or ""
    if path.startswith(_NON_NAV_PREFIXES):
        return True
    if path.endswith("/download/") or "/download?" in path:
        return True
    if path.endswith(".xlsx") or path.endswith(".pdf") or path.endswith(".csv"):
        return True
    return False


def is_safe_portal_path(url: str, *, allowed_hosts: set[str] | None = None) -> bool:
    """True when ``url`` is an internal relative portal destination."""
    candidate = (url or "").strip()
    if not candidate:
        return False
    if candidate.startswith("//") or "://" in candidate.split("?", 1)[0]:
        # Absolute URLs only if host is allowed (normally we require relative).
        if not url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts=allowed_hosts or set(),
            require_https=False,
        ):
            return False
        candidate = urlsplit(candidate).path + (
            ("?" + urlsplit(candidate).query) if urlsplit(candidate).query else ""
        )
    if not candidate.startswith("/"):
        return False
    path = urlsplit(candidate).path or "/"
    if is_non_navigable_path(path):
        return False
    return any(path == p.rstrip("/") or path.startswith(p) for p in _ALLOWED_PREFIXES)


def portal_prefixes_for(user) -> tuple[str, ...]:
    """URL prefixes of the portals this user may actually enter."""
    if user is None or not getattr(user, "is_authenticated", False):
        return ()
    prefixes: list[str] = []
    if user.can_access_erp():
        prefixes += ["/erp/", "/management/"]
    if user.can_access_finance_portal():
        prefixes.append("/finance/")
    if user.can_access_security_portal():
        prefixes.append("/security/")
    if user.can_access_portal() or getattr(user, "role", "") == "resident_user":
        prefixes.append("/portal/")
    return tuple(prefixes)


def is_path_in_user_portals(url: str, user) -> bool:
    """True when ``url`` stays inside a portal ``user`` is allowed to open."""
    path = urlsplit(url or "").path or "/"
    return any(path == p.rstrip("/") or path.startswith(p) for p in portal_prefixes_for(user))


def append_from_param(target_url: str, origin_url: str) -> str:
    """Attach validated ``from`` origin onto ``target_url``."""
    origin = normalize_portal_path(origin_url)
    if not origin or not is_safe_portal_path(origin):
        return target_url
    parts = urlsplit(target_url)
    items = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "from"]
    items.append(("from", origin))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(items), parts.fragment))


def fallback_for_request(request) -> str:
    """Nearest authorized parent for direct entry / empty stack."""
    match = getattr(request, "resolver_match", None)
    if match is None:
        return ""
    ns = getattr(match, "namespace", "") or ""
    name = match.url_name or ""
    kwargs = match.kwargs or {}

    if name in _HOME_URL_NAMES:
        return ""

    user = getattr(request, "user", None)

    def _ok(url: str) -> str:
        return url if is_safe_portal_path(url) else ""

    # ERP detail → list parents
    if ns == "erp":
        if name in {
            "procurement_po_detail",
            "procurement_pr_detail",
            "procurement_pr_create",
            "procurement_rfq_detail",
            "procurement_po_reorder",
            "procurement_suppliers",
            "procurement_supplier_detail",
            "procurement_supplier_form",
            "procurement_pending_approvals",
            "procurement_ready_to_issue",
        }:
            return _ok(reverse("erp:procurement"))
        if name in {
            "warehouse_sku_detail",
            "warehouse_sku_create",
            "stocktake_list",
            "stocktake_detail",
        }:
            return _ok(reverse("erp:warehouse"))
        if name in {"ticket_detail", "ticket_create"}:
            return _ok(reverse("erp:tickets"))
        if name in {
            "work_order_detail",
            "work_order_create",
            "work_order_import",
            "maintenance_plan_create",
            "maintenance_plan_edit",
        }:
            return _ok(reverse("erp:work_orders"))
        if name in {"space_detail"}:
            return _ok(reverse("erp:spaces"))
        if name == "ventilation_device":
            device_id = kwargs.get("pk")
            if device_id:
                try:
                    from apps.property.models import VentilationDevice

                    device = (
                        VentilationDevice.objects.select_related("floor_plan")
                        .filter(pk=device_id)
                        .first()
                    )
                    if device:
                        return _ok(
                            reverse(
                                "erp:ventilation_floor",
                                kwargs={"floor_id": device.floor_plan.floor_id},
                            )
                        )
                except Exception:
                    pass
            return _ok(reverse("erp:ventilation_floors"))
        if name in {
            "ventilation_floor",
            "ventilation_plan_image",
            "ventilation_placement_save",
            "ventilation_device_launch",
        }:
            return _ok(reverse("erp:ventilation_floors"))
        if name.startswith("crm_"):
            # Best-effort CRM parents
            mapping = {
                "crm_offer_detail": "erp:crm_offers",
                "crm_opportunity_detail": "erp:crm_opportunities",
                "crm_lease_application_detail": "erp:crm_lease_applications",
            }
            if name in mapping:
                return _ok(reverse(mapping[name]))
        # Role home as last ERP resort (not department crumb duplicate of Geri)
        if user is not None and getattr(user, "is_authenticated", False):
            role = getattr(user, "role", "")
            if role == "service_desk":
                return _ok(reverse("erp:supply_dashboard"))
            if role == "reception":
                return _ok(reverse("erp:reception"))
            return _ok(reverse("erp:dashboard"))
        return _ok(reverse("erp:dashboard"))

    if ns == "finance":
        if name in {"journal_detail", "journal_new", "journal_edit"}:
            return _ok(reverse("finance:journals"))
        if name in {"invoice_detail"}:
            return _ok(reverse("finance:invoices"))
        if name in {"payable_detail"}:
            return _ok(reverse("finance:payables"))
        if name in {"lease_application_detail"}:
            return _ok(reverse("finance:lease_applications"))
        return _ok(reverse("finance:home")) if name != "home" else ""

    if ns == "security":
        if name in {"ticket_detail"}:
            try:
                return _ok(reverse("security:tickets"))
            except Exception:
                pass
        return _ok(reverse("security:home")) if name != "home" else ""

    if ns == "management":
        if name in {"crm_offer_detail"}:
            try:
                return _ok(reverse("management:crm_offers"))
            except Exception:
                pass
        return _ok(reverse("management:home")) if name != "home" else ""

    if ns == "portal":
        if name in {"request_detail", "request_new"}:
            return _ok(reverse("portal:requests_active"))
        if name in {"space_detail"}:
            return _ok(reverse("portal:spaces"))
        if name in {"invoice_detail", "invoice_official_download"}:
            return _ok(reverse("portal:invoices"))
        if name in {"employee_access_detail"}:
            return _ok(reverse("portal:employees"))
        if name in {"ventilation_floor", "ventilation_device_launch"}:
            return _ok(reverse("portal:ventilation"))
        if name in {"choose_companies"}:
            return ""
        return _ok(reverse("portal:home")) if name != "home" else ""

    return ""


def resolve_back_target(request) -> str:
    """Prefer explicit ``from`` query, else structural fallback."""
    raw = (request.GET.get("from") or "").strip()
    if (
        raw
        and is_safe_portal_path(raw, allowed_hosts={request.get_host()})
        and is_path_in_user_portals(raw, getattr(request, "user", None))
    ):
        target = normalize_portal_path(raw)
        current = normalize_portal_path(request.get_full_path())
        if target and target != current:
            return target
    return fallback_for_request(request)


def should_show_portal_back(request) -> bool:
    match = getattr(request, "resolver_match", None)
    if match is None:
        return False
    if (match.url_name or "") in _HOME_URL_NAMES and not (request.GET.get("from") or "").strip():
        # Direct portal home — no meaningful previous destination
        if fallback_for_request(request) == "":
            return False
    return bool(resolve_back_target(request))

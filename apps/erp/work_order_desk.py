"""Supply Desk work-order workspace — queues, search, next actions, detail panel."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.maintenance.access import (
    can_create_standalone_work_order,
    can_mutate_work_order,
    can_view_work_order,
    work_orders_queryset_for,
)
from apps.erp.department_dashboards import Q_material_wait
from apps.maintenance.fulfilment import MaterialFulfilmentSnapshot, build_work_order_fulfilment
from apps.maintenance.models import CostLineKind, WorkOrder, WorkOrderMaterialLine, WorkOrderStatus
from apps.procurement.models import POStatus, PurchaseRequest
from apps.rbac.services import user_has_permission
from apps.tickets.access import can_view_ticket
from apps.tickets.models import WaitingReasonCode
from apps.warehouse.access import can_mutate_warehouse
from apps.warehouse.models import IssueStatus, WarehouseIssue

PAGE_SIZE = 40
QUEUE_OPEN = "open"
QUEUE_MATERIAL = "material"
QUEUE_MINE = "mine"
QUEUE_ALL = "all"

OPEN_STATUSES = (
    WorkOrderStatus.OPEN,
    WorkOrderStatus.ASSIGNED,
    WorkOrderStatus.IN_PROGRESS,
)


@dataclass
class MaterialProgressRow:
    sku_code: str
    sku_name: str
    required: Decimal
    issued: Decimal
    pending_issue: Decimal
    on_order: Decimal
    uncovered: Decimal
    unit: str
    action: str
    action_label: str
    purchase_url: str = ""
    purchase_code: str = ""
    po_url: str = ""
    po_code: str = ""
    available_for_handover: Decimal = Decimal("0")
    still_on_order: Decimal = Decimal("0")
    note: str = ""


@dataclass
class WorkOrderCard:
    code: str
    title: str
    status_key: str
    status_label: str
    wait_label: str = ""
    wait_kind: str = ""  # material | ticket | ""
    assignee_label: str = ""
    action_label: str = ""
    action_url: str = ""
    action_kind: str = ""
    responsible: str = ""
    timing_label: str = ""  # Gecikib / age — never invent SLA
    timing_kind: str = ""  # overdue | age | ticket_sla | ""
    ticket_code: str = ""
    ticket_url: str = ""
    can_view_ticket: bool = False
    created_at: Any = None
    scheduled_for: Any = None
    detail_url: str = ""
    can_mutate: bool = False
    materials: list[MaterialProgressRow] = field(default_factory=list)
    material_summary: str = ""
    material_panel_kind: str = ""  # structured | historical | empty | ""
    material_panel_message: str = ""
    material_panel_link_label: str = ""
    material_panel_link_url: str = ""
    source_label: str = ""


def _fmt_qty(value: Decimal | int | float | str) -> str:
    d = Decimal(str(value or 0))
    text = f"{d.normalize():f}" if d == d.to_integral_value() else f"{d:.3f}".rstrip("0").rstrip(".")
    return text


def _qs_base(user):
    return work_orders_queryset_for(user).prefetch_related(
        Prefetch(
            "material_requirements",
            queryset=WorkOrderMaterialLine.objects.select_related("sku").order_by("id"),
        ),
        Prefetch(
            "purchase_requests",
            queryset=PurchaseRequest.objects.exclude(status="cancelled")
            .prefetch_related("purchase_orders")
            .order_by("-created_at"),
        ),
        Prefetch(
            "warehouse_issues",
            queryset=WarehouseIssue.objects.filter(status=IssueStatus.OPEN)
            .select_related("warehouse")
            .order_by("-created_at"),
        ),
    )


def _apply_filters(qs, *, queue: str, status_filter: str, wait_filter: str, q: str, user):
    if queue == QUEUE_OPEN or status_filter == "open":
        qs = qs.filter(status__in=OPEN_STATUSES)
    elif status_filter in {s.value for s in WorkOrderStatus}:
        qs = qs.filter(status=status_filter)

    if queue == QUEUE_MATERIAL or wait_filter == "material":
        qs = qs.filter(Q_material_wait()).distinct()
    elif wait_filter in {c.value for c in WaitingReasonCode}:
        qs = qs.filter(ticket__waiting_reason_code=wait_filter).distinct()
    elif wait_filter == "ticket":
        qs = qs.filter(
            Q(ticket__waiting_reason_code__gt="") | Q(ticket__waiting_reason__gt="")
        ).distinct()

    if queue == QUEUE_MINE:
        qs = qs.filter(assigned_to_id=user.pk)

    q = (q or "").strip()
    if q:
        qs = qs.filter(
            Q(code__icontains=q)
            | Q(title__icontains=q)
            | Q(ticket__code__icontains=q)
        ).distinct()
    return qs


def _timing(wo: WorkOrder, *, today: date) -> tuple[str, str]:
    """Return (label, kind). Gecikib only with scheduled_for or ticket SLA due."""
    if wo.status in {WorkOrderStatus.COMPLETED, WorkOrderStatus.CANCELLED}:
        return "", ""
    if wo.scheduled_for and wo.scheduled_for < today:
        return _("Gecikib"), "overdue"
    ticket = wo.ticket
    if ticket and getattr(ticket, "sla_due_at", None) and not getattr(ticket, "sla_paused_at", None):
        due = ticket.sla_due_at
        if timezone.is_aware(due):
            due_date = timezone.localtime(due).date()
        else:
            due_date = due.date() if hasattr(due, "date") else due
        if due_date < today:
            return _("Müraciət SLA keçib"), "ticket_sla"
    if wo.created_at:
        created = timezone.localtime(wo.created_at).date() if timezone.is_aware(wo.created_at) else wo.created_at.date()
        age = (today - created).days
        if age >= 7:
            return _("%(n)s gün") % {"n": age}, "age"
    return "", ""


def _wait_from_ticket(wo: WorkOrder) -> tuple[str, str]:
    ticket = wo.ticket
    if not ticket:
        return "", ""
    code = (ticket.waiting_reason_code or "").strip()
    if code:
        label = dict(WaitingReasonCode.choices).get(code, ticket.waiting_reason or code)
        return str(label), "ticket"
    if (ticket.waiting_reason or "").strip():
        return ticket.waiting_reason.strip(), "ticket"
    return "", ""


def _purchase_links(wo: WorkOrder, snap: MaterialFulfilmentSnapshot) -> tuple[str, str, str, str]:
    """Best PR/PO deep links for on-order coverage."""
    pr_url = pr_code = po_url = po_code = ""
    for pr_line in snap.linked_prs:
        pr = pr_line.pr
        if not pr_url:
            pr_code = pr.code
            pr_url = reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
        for pol in pr_line.po_lines.all() if hasattr(pr_line, "po_lines") else []:
            po = pol.po
            if po and po.status not in {POStatus.CANCELLED, POStatus.CLOSED}:
                po_code = po.code
                po_url = reverse("erp:procurement_po_detail", kwargs={"code": po.code})
                return pr_url, pr_code, po_url, po_code
    # Fallback: latest WO PR / PO without line link
    prs = list(wo.purchase_requests.all()) if hasattr(wo, "purchase_requests") else []
    for pr in prs:
        if not pr_url:
            pr_code = pr.code
            pr_url = reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
        orders = list(pr.purchase_orders.all()) if hasattr(pr, "purchase_orders") else []
        for po in orders:
            if po.status not in {POStatus.CANCELLED, POStatus.CLOSED}:
                return (
                    pr_url,
                    pr_code,
                    reverse("erp:procurement_po_detail", kwargs={"code": po.code}),
                    po.code,
                )
    return pr_url, pr_code, po_url, po_code


def _material_rows(wo: WorkOrder, snaps: list[MaterialFulfilmentSnapshot]) -> list[MaterialProgressRow]:
    rows: list[MaterialProgressRow] = []
    for snap in snaps:
        pr_url, pr_code, po_url, po_code = _purchase_links(wo, snap)
        # After partial receipt: proposed_issue = available for handover; on_order = still ordered
        note = ""
        if snap.issued or snap.pending_issue or snap.on_order or snap.uncovered:
            bits = []
            if snap.issued:
                bits.append(_("verilib %(n)s") % {"n": _fmt_qty(snap.issued)})
            if snap.pending_issue:
                bits.append(_("veriliş gözləyir %(n)s") % {"n": _fmt_qty(snap.pending_issue)})
            if snap.on_order:
                bits.append(_("alışda %(n)s") % {"n": _fmt_qty(snap.on_order)})
            if snap.uncovered:
                bits.append(_("açıq %(n)s") % {"n": _fmt_qty(snap.uncovered)})
            note = " · ".join(bits)
        rows.append(
            MaterialProgressRow(
                sku_code=snap.line.sku.code,
                sku_name=snap.line.sku.name,
                required=snap.required,
                issued=snap.issued,
                pending_issue=snap.pending_issue,
                on_order=snap.on_order,
                uncovered=snap.uncovered,
                unit=snap.unit,
                action=snap.action,
                action_label=snap.action_label,
                purchase_url=pr_url,
                purchase_code=pr_code,
                po_url=po_url,
                po_code=po_code,
                available_for_handover=sum(snap.proposed_issue_by_wh.values(), Decimal("0"))
                if snap.action in {"issue", "split"}
                else Decimal("0"),
                still_on_order=snap.on_order,
                note=note,
            )
        )
    return rows


def _light_material_flags(wo: WorkOrder) -> tuple[bool, bool, bool, str, str]:
    """Return (has_material, has_open_issue, has_pr, pr_url, po_url) without fulfilment math."""
    has_lines = bool(list(wo.material_requirements.all()) if hasattr(wo, "material_requirements") else [])
    open_issues = [
        iss
        for iss in (wo.warehouse_issues.all() if hasattr(wo, "warehouse_issues") else [])
        if iss.status == IssueStatus.OPEN
    ]
    prs = list(wo.purchase_requests.all()) if hasattr(wo, "purchase_requests") else []
    pr_url = po_url = ""
    for pr in prs:
        if not pr_url:
            pr_url = reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
        for po in list(pr.purchase_orders.all()) if hasattr(pr, "purchase_orders") else []:
            if po.status not in {POStatus.CANCELLED, POStatus.CLOSED}:
                po_url = reverse("erp:procurement_po_detail", kwargs={"code": po.code})
                break
        if po_url:
            break
    return has_lines or bool(prs), bool(open_issues), bool(prs), pr_url, po_url


def _supporting_material_records(wo: WorkOrder) -> tuple[bool, bool, bool, str, str]:
    """Evidence without structured requirements: PR, any issue, material cost line."""
    prs = list(wo.purchase_requests.all()) if hasattr(wo, "purchase_requests") else []
    issues = list(wo.warehouse_issues.all()) if hasattr(wo, "warehouse_issues") else []
    # Prefetch may only include OPEN issues; fall back for historical confirmed ones.
    if not issues:
        issues = list(
            WarehouseIssue.objects.filter(work_order=wo).only("id", "code", "status")[:5]
        )
    has_material_cost = wo.cost_lines.filter(kind=CostLineKind.MATERIAL).exists()
    pr_url = pr_code = ""
    for pr in prs:
        pr_code = pr.code
        pr_url = reverse("erp:procurement_pr_detail", kwargs={"code": pr.code})
        break
    return bool(prs), bool(issues), has_material_cost, pr_url, pr_code


def _material_panel_state(
    wo: WorkOrder,
    *,
    user,
    snaps: list[MaterialFulfilmentSnapshot],
) -> tuple[str, str, str, str]:
    """Return panel_kind, message, link_label, link_url for the desk detail."""
    detail = reverse("erp:work_order_detail", kwargs={"code": wo.code})
    has_structured = bool(snaps) or bool(
        list(wo.material_requirements.all()) if hasattr(wo, "material_requirements") else []
    )
    if has_structured:
        return "structured", "", "", ""

    has_pr, has_issue, has_cost, pr_url, pr_code = _supporting_material_records(wo)
    if has_pr or has_issue or has_cost:
        message = _("Material planı qeydə alınmayıb")
        can_see_pr = bool(pr_url) and user_has_permission(user, "procurement.view")
        if can_see_pr:
            return (
                "historical",
                message,
                _("Əlaqəli satınalma tələbinə bax"),
                pr_url,
            )
        return (
            "historical",
            message,
            _("İş sifarişinin kartını aç"),
            detail,
        )
    return (
        "empty",
        _("Bu iş üçün material qeydi yoxdur"),
        "",
        "",
    )


def _next_action(
    wo: WorkOrder,
    *,
    user,
    snaps: list[MaterialFulfilmentSnapshot],
    can_mutate: bool,
) -> tuple[str, str, str, str]:
    """Return action_label, action_url, action_kind, responsible."""
    detail = reverse("erp:work_order_detail", kwargs={"code": wo.code})
    if wo.status == WorkOrderStatus.COMPLETED:
        return _("Tamamlanıb"), detail, "done", ""
    if wo.status == WorkOrderStatus.CANCELLED:
        return _("Ləğv edilib"), detail, "done", ""

    # Material-driven next step (full snapshots when available)
    for snap in snaps:
        pr_url, pr_code, po_url, po_code = _purchase_links(wo, snap)
        if snap.uncovered > 0 and snap.action in {"purchase", "split", "issue"}:
            if can_mutate and can_mutate_warehouse(user):
                return snap.action_label, detail, "fulfil", ""
            if can_mutate:
                return snap.action_label, detail, "fulfil", _("Təchizat")
            return (
                _("Material gözləyir"),
                detail,
                "readonly",
                _("Təchizat"),
            )
        if snap.pending_issue > 0:
            wh_url = reverse("erp:warehouse") + "#cp-wh-issues"
            if can_mutate_warehouse(user):
                return _("Verilişi təsdiqlə"), wh_url, "handover", ""
            return _("Veriliş gözlənilir"), detail, "wait", _("Anbar")
        if snap.on_order > 0:
            target = po_url or pr_url or detail
            if po_code:
                label = _("Sifariş № %(c)s") % {"c": po_code}
            elif pr_code:
                label = _("Tələb № %(c)s") % {"c": pr_code}
            else:
                label = _("Alışda")
            return label, target, "purchase", _("Satınalma") if not can_mutate else ""

    has_material, has_open_issue, has_pr, pr_url, po_url = _light_material_flags(wo)
    if has_open_issue:
        wh_url = reverse("erp:warehouse") + "#cp-wh-issues"
        if can_mutate_warehouse(user):
            return _("Verilişi təsdiqlə"), wh_url, "handover", ""
        return _("Veriliş gözlənilir"), detail, "wait", _("Anbar")
    if has_pr and (po_url or pr_url):
        target = po_url or pr_url
        return _("Alışı aç"), target, "purchase", _("Satınalma") if not can_mutate else ""
    if has_material:
        if can_mutate and can_mutate_warehouse(user):
            return _("Materialı planla"), detail, "fulfil", ""
        return _("Material gözləyir"), detail, "wait", _("Təchizat")

    if wo.status == WorkOrderStatus.OPEN and not wo.assigned_to_id:
        if can_mutate:
            return _("Təyin et"), detail, "assign", ""
        return _("Təyin gözlənilir"), detail, "readonly", _("Təchizat")

    if can_mutate and wo.status in OPEN_STATUSES:
        if wo.status != WorkOrderStatus.IN_PROGRESS:
            return _("İcraya al"), detail, "progress", ""
        return _("Texniki tamamla"), detail, "complete", ""

    return _("Kartı aç"), detail, "view", ""


def _build_card(wo: WorkOrder, *, user, today: date, with_materials: bool) -> WorkOrderCard:
    can_mutate = can_mutate_work_order(user, wo)
    snaps: list[MaterialFulfilmentSnapshot] = []
    if with_materials:
        try:
            snaps = build_work_order_fulfilment(wo)
        except Exception:
            snaps = []
    materials = _material_rows(wo, snaps) if with_materials else []
    panel_kind = panel_msg = panel_link_label = panel_link_url = ""
    if with_materials:
        panel_kind, panel_msg, panel_link_label, panel_link_url = _material_panel_state(
            wo, user=user, snaps=snaps
        )
    wait_label, wait_kind = _wait_from_ticket(wo)
    if not wait_kind:
        has_material, has_open_issue, has_pr, _pr_u, _po_u = _light_material_flags(wo)
        if has_material or has_open_issue or has_pr or snaps:
            wait_label, wait_kind = _("Material"), "material"
        elif with_materials and panel_kind == "historical":
            wait_label, wait_kind = _("Material"), "material"

    action_label, action_url, action_kind, responsible = _next_action(
        wo, user=user, snaps=snaps, can_mutate=can_mutate
    )
    timing_label, timing_kind = _timing(wo, today=today)
    ticket_code = wo.ticket.code if wo.ticket_id else ""
    can_tk = bool(wo.ticket_id) and can_view_ticket(user, wo.ticket)
    ticket_url = reverse("erp:ticket_detail", kwargs={"code": ticket_code}) if can_tk else ""
    summary = ""
    if snaps:
        parts = []
        for s in snaps[:2]:
            bit = f"{s.line.sku.code}: {_fmt_qty(s.issued + s.pending_issue)}/{_fmt_qty(s.required)}"
            if s.on_order:
                bit += f" · {_('alış')} {_fmt_qty(s.on_order)}"
            parts.append(bit)
        summary = " · ".join(parts)

    return WorkOrderCard(
        code=wo.code,
        title=wo.title,
        status_key=wo.status,
        status_label=wo.get_status_display(),
        wait_label=wait_label,
        wait_kind=wait_kind,
        assignee_label=(
            wo.assigned_to.get_full_name()
            or wo.assigned_to.username
            if wo.assigned_to_id
            else _("Təyinatsız")
        ),
        action_label=action_label,
        action_url=action_url,
        action_kind=action_kind,
        responsible=responsible,
        timing_label=timing_label,
        timing_kind=timing_kind,
        ticket_code=ticket_code,
        ticket_url=ticket_url,
        can_view_ticket=can_tk,
        created_at=wo.created_at,
        scheduled_for=wo.scheduled_for,
        detail_url=reverse("erp:work_order_detail", kwargs={"code": wo.code}),
        can_mutate=can_mutate,
        materials=materials,
        material_summary=summary,
        material_panel_kind=panel_kind,
        material_panel_message=panel_msg,
        material_panel_link_label=panel_link_label,
        material_panel_link_url=panel_link_url,
        source_label=_("Müraciət") if wo.ticket_id else _("Planlı"),
    )


def _queue_counts(base_qs, user) -> dict[str, int]:
    return {
        "open_count": base_qs.filter(status__in=OPEN_STATUSES).count(),
        "material_count": base_qs.filter(status__in=OPEN_STATUSES)
        .filter(Q_material_wait())
        .distinct()
        .count(),
        "mine_count": base_qs.filter(assigned_to_id=user.pk, status__in=OPEN_STATUSES).count(),
        "all_count": base_qs.count(),
    }


def _list_query(**parts) -> str:
    cleaned = {k: v for k, v in parts.items() if v not in (None, "", False)}
    return urlencode(cleaned)


def build_work_order_desk_context(request) -> dict[str, Any]:
    user = request.user
    queue = (request.GET.get("queue") or "").strip().lower()
    if queue not in {QUEUE_OPEN, QUEUE_MATERIAL, QUEUE_MINE, QUEUE_ALL, ""}:
        queue = QUEUE_OPEN
    if not queue:
        # Preserve legacy dashboard deep-links
        status_hint = (request.GET.get("status") or "").strip().lower()
        wait_hint = (request.GET.get("wait") or "").strip().lower()
        if wait_hint == "material":
            queue = QUEUE_MATERIAL
        elif status_hint == "open" or not status_hint:
            queue = QUEUE_OPEN
        else:
            queue = QUEUE_ALL

    status_filter = (request.GET.get("status") or "").strip().lower()
    wait_filter = (request.GET.get("wait") or "").strip().lower()
    q = (request.GET.get("q") or "").strip()
    selected_code = (request.GET.get("wo") or "").strip()
    detail_open = (request.GET.get("detail") or "").strip() == "1"

    base = _qs_base(user)
    counts = _queue_counts(base, user)
    qs = _apply_filters(
        base,
        queue=queue,
        status_filter=status_filter if queue == QUEUE_ALL else ("open" if queue in {QUEUE_OPEN, QUEUE_MATERIAL, QUEUE_MINE} and not status_filter else status_filter),
        wait_filter=wait_filter if queue != QUEUE_MATERIAL else "material",
        q=q,
        user=user,
    ).order_by("-created_at", "code")

    try:
        page_num = max(1, int(request.GET.get("page") or 1))
    except (TypeError, ValueError):
        page_num = 1
    page = Paginator(qs, PAGE_SIZE).get_page(page_num)
    today = timezone.localdate()

    # Light cards for list (materials only when selected)
    work_orders = []
    selected: WorkOrderCard | None = None
    selected_wo_obj: WorkOrder | None = None

    page_list = list(page.object_list)
    codes = {wo.code for wo in page_list}
    if selected_code and selected_code not in codes:
        # Allow selecting a WO that passes ACL even if off-page (search/deep link)
        candidate = base.filter(code=selected_code).first()
        if candidate and can_view_work_order(user, candidate):
            selected_wo_obj = candidate

    for wo in page_list:
        is_sel = selected_code == wo.code
        card = _build_card(wo, user=user, today=today, with_materials=is_sel and detail_open)
        work_orders.append(card)
        if is_sel:
            selected = card
            selected_wo_obj = wo

    if selected_code and selected is None and selected_wo_obj is not None:
        selected = _build_card(selected_wo_obj, user=user, today=today, with_materials=True)

    if selected and not selected.materials and selected_wo_obj is not None:
        selected = _build_card(selected_wo_obj, user=user, today=today, with_materials=True)

    def url_for(**extra) -> str:
        parts = {
            "queue": queue if queue != QUEUE_ALL else "",
            "status": status_filter if queue == QUEUE_ALL and status_filter else "",
            "wait": wait_filter if wait_filter and wait_filter != "material" else "",
            "q": q,
            "page": page.number if page.number > 1 else "",
        }
        parts.update(extra)
        qs_s = _list_query(**{k: v for k, v in parts.items() if v})
        return f"?{qs_s}" if qs_s else "?"

    # Waiting-reason options present in authorized open set
    wait_codes = (
        base.filter(status__in=OPEN_STATUSES)
        .exclude(ticket__waiting_reason_code="")
        .values_list("ticket__waiting_reason_code", flat=True)
        .distinct()
    )
    wait_reason_filters = []
    labels = dict(WaitingReasonCode.choices)
    for code in sorted({c for c in wait_codes if c}):
        wait_reason_filters.append(
            {
                "code": code,
                "label": labels.get(code, code),
                "url": url_for(queue=QUEUE_ALL, wait=code, status="open"),
                "active": wait_filter == code,
            }
        )

    list_title = {
        QUEUE_OPEN: _("Açıq iş sifarişləri"),
        QUEUE_MATERIAL: _("Material gözləyənlər"),
        QUEUE_MINE: _("Mənə təyin olunanlar"),
        QUEUE_ALL: _("Bütün iş sifarişləri"),
    }.get(queue, _("İş sifarişləri"))

    note = {
        QUEUE_OPEN: _("Açıq, təyin olunmuş və icradakı iş sifarişləri."),
        QUEUE_MATERIAL: _("Material tələbi, alış və ya açıq verilişi olan iş sifarişləri."),
        QUEUE_MINE: _("Sizə təyin olunmuş açıq iş sifarişləri."),
        QUEUE_ALL: _("İcazəniz daxilindəki bütün iş sifarişləri."),
    }.get(queue, "")

    return {
        "queue": queue,
        "q": q,
        "status_filter": status_filter,
        "wait_filter": wait_filter,
        "work_orders": work_orders,
        "work_order_page": page,
        "work_order_total": page.paginator.count,
        "selected_work_order": selected,
        "detail_open": detail_open and selected is not None,
        "can_create_wo": can_create_standalone_work_order(user),
        "list_title": list_title,
        "queue_note": note,
        "wait_reason_filters": wait_reason_filters,
        "open_count": counts["open_count"],
        "material_count": counts["material_count"],
        "mine_count": counts["mine_count"],
        "all_count": counts["all_count"],
        "queue_url_open": url_for(queue=QUEUE_OPEN, wait="", status="", page="", wo="", detail=""),
        "queue_url_material": url_for(queue=QUEUE_MATERIAL, wait="", status="", page="", wo="", detail=""),
        "queue_url_mine": url_for(queue=QUEUE_MINE, wait="", status="", page="", wo="", detail=""),
        "queue_url_all": url_for(queue=QUEUE_ALL, wait="", status="", page="", wo="", detail=""),
        "wo_create_url": reverse("erp:work_order_create"),
        "maintenance_plans_url": reverse("erp:maintenance_plans"),
        "status_choices": [
            {"value": "", "label": _("Hamısı")},
            {"value": "open", "label": _("Açıq (aktiv)")},
            *[{"value": s.value, "label": s.label} for s in WorkOrderStatus],
        ],
    }

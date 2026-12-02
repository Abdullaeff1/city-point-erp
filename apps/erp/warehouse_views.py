"""Warehouse / inventory operator UI (Phase 4.4.2.2 + multi-warehouse SKU)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from apps.accounts.mixins import PermissionRequiredMixin, StaffRequiredMixin
from apps.core.services import DomainError
from apps.procurement.models import POLine, POStatus
from apps.rbac.services import require_permission, user_has_permission
from apps.warehouse.access import can_mutate_warehouse
from apps.warehouse.models import (
    IssueStatus,
    SKU,
    SKUWarehouse,
    Stock,
    StockMovement,
    Warehouse,
    WarehouseIssue,
)
from apps.warehouse.services import (
    adjust_stock,
    can_confirm_warehouse_issue,
    confirm_issue,
    create_sku,
    find_similar_skus,
    is_low_stock,
    link_sku_warehouse,
    low_stock_alerts,
    set_sku_warehouse_reorder,
    sku_has_stock_movements,
    suggest_next_sku_code,
    update_sku,
    warehouse_balance_rows,
)
from apps.warehouse.units import DEFAULT_SKU_UNIT, sku_unit_choices, sku_unit_payload


PAGE_SIZE = 50
MOVEMENT_PAGE_SIZE = 40
WAREHOUSE_VIEWS = ("products", "low", "incoming")


def _warehouse_list_redirect_params(request, *, extra: dict | None = None) -> str:
    params = {}
    for key in ("view", "warehouse", "q", "page", "sel_sku", "sel_wh", "mov_page"):
        val = (request.GET.get(key) or "").strip()
        if val:
            params[key] = val
    if extra:
        params.update({k: str(v) for k, v in extra.items() if v is not None and str(v) != ""})
    return urlencode(params)


def _stock_totals_for_links(links: list[SKUWarehouse]) -> dict[tuple[int, int], tuple[Decimal, Decimal]]:
    """Map (sku_id, warehouse_id) → (on_hand, reserved) for the given links."""
    if not links:
        return {}
    sku_ids = {link.sku_id for link in links}
    wh_ids = {link.warehouse_id for link in links}
    totals: dict[tuple[int, int], tuple[Decimal, Decimal]] = {
        (link.sku_id, link.warehouse_id): (Decimal("0"), Decimal("0")) for link in links
    }
    for row in (
        Stock.objects.filter(sku_id__in=sku_ids, warehouse_id__in=wh_ids)
        .values("sku_id", "warehouse_id")
        .annotate(qty=Sum("quantity"), reserved=Sum("reserved_quantity"))
    ):
        key = (row["sku_id"], row["warehouse_id"])
        if key in totals:
            totals[key] = (
                row["qty"] or Decimal("0"),
                row["reserved"] or Decimal("0"),
            )
    return totals


def _build_balance_row(link: SKUWarehouse, qty: Decimal, reserved: Decimal) -> dict:
    available = max(qty - reserved, Decimal("0"))
    return {
        "kind": "balance",
        "link": link,
        "sku": link.sku,
        "warehouse": link.warehouse,
        "quantity": qty,
        "reserved_quantity": reserved,
        "available_quantity": available,
        "reorder_level": link.reorder_level,
        "is_low": is_low_stock(quantity=qty, reorder_level=link.reorder_level),
        "unit": link.sku.unit,
        "row_key": f"{link.sku_id}:{link.warehouse_id}",
    }


def _outstanding_po_rows() -> tuple[list[dict], int]:
    """
    Eligible PO lines with remaining qty. Destination warehouse is chosen at receipt,
    so rows are never scoped to a single warehouse.
    Count = distinct purchase orders.
    """
    lines = (
        POLine.objects.filter(po__status__in=(POStatus.SENT, POStatus.PARTIAL))
        .select_related("po", "sku", "po__supplier_party")
        .order_by("po__code", "id")
    )
    rows: list[dict] = []
    po_ids: set[int] = set()
    for line in lines:
        ordered = line.qty or Decimal("0")
        received = line.received_qty or Decimal("0")
        remaining = ordered - received
        if remaining <= 0:
            continue
        sku = line.sku
        unit = sku.unit if sku else ""
        name = (sku.name if sku else "") or line.description
        code = sku.code if sku else line.po.code
        rows.append(
            {
                "kind": "incoming",
                "po": line.po,
                "line": line,
                "sku": sku,
                "name": name,
                "code": code,
                "unit": unit,
                "ordered_qty": ordered,
                "received_qty": received,
                "remaining_qty": remaining,
                "destination_label": _("Anbar qəbul zamanı seçilir"),
                "row_key": f"po:{line.po_id}:{line.pk}",
            }
        )
        po_ids.add(line.po_id)
    return rows, len(po_ids)


def _parse_create_warehouse_bindings(request) -> list[dict]:
    """Read checked warehouses + per-warehouse minimums from the create/edit form."""
    raw_ids = request.POST.getlist("warehouse_ids")
    bindings = []
    for raw in raw_ids:
        if not str(raw).isdigit():
            continue
        wh_id = int(raw)
        bindings.append(
            {
                "warehouse_id": wh_id,
                "reorder_level": request.POST.get(f"reorder_{wh_id}", "0") or "0",
            }
        )
    return bindings


class WarehouseListView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/warehouse.html"
    permission_required = "warehouse.view"
    permission_denied_message = "Anbara baxış icazəniz yoxdur."

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        request = self.request
        q = (request.GET.get("q") or "").strip()
        warehouse_id = (request.GET.get("warehouse") or "").strip()
        view = (request.GET.get("view") or "products").strip().lower()
        if view not in WAREHOUSE_VIEWS:
            # Legacy ?low=1 maps to the low-stock summary control.
            view = "low" if request.GET.get("low") == "1" else "products"
        page_num = request.GET.get("page") or "1"
        mov_page = request.GET.get("mov_page") or "1"
        sel_sku = (request.GET.get("sel_sku") or "").strip()
        sel_wh = (request.GET.get("sel_wh") or "").strip()
        sel_po_line = (request.GET.get("sel_line") or "").strip()

        warehouses = list(Warehouse.objects.order_by("code"))
        wh_filter = int(warehouse_id) if warehouse_id.isdigit() else None

        link_qs = SKUWarehouse.objects.select_related("sku", "warehouse").order_by(
            "sku__code", "warehouse__code"
        )
        if wh_filter is not None:
            link_qs = link_qs.filter(warehouse_id=wh_filter)

        # Card counts follow warehouse scope only (search does not shrink the cards).
        scoped_links = list(link_qs)
        scoped_totals = _stock_totals_for_links(scoped_links)
        product_rows = [
            _build_balance_row(link, *scoped_totals[(link.sku_id, link.warehouse_id)])
            for link in scoped_links
        ]
        low_rows = [row for row in product_rows if row["is_low"]]
        # Prefer service alerts so disabled mins / zero stock rules stay identical.
        alerts = low_stock_alerts(warehouse_id=wh_filter, q="")
        low_stock_count = len(alerts)
        if low_stock_count != len(low_rows):
            # Rebuild low list from alerts when annotation drift is impossible but keep order.
            alert_keys = {(a["sku"].pk, a["warehouse"].pk) for a in alerts}
            low_rows = [row for row in product_rows if (row["sku"].pk, row["warehouse"].pk) in alert_keys]
            low_stock_count = len(low_rows)

        incoming_rows, incoming_po_count = _outstanding_po_rows()

        if view == "low":
            list_rows = list(low_rows)
        elif view == "incoming":
            list_rows = list(incoming_rows)
        else:
            list_rows = list(product_rows)

        if q:
            q_lower = q.casefold()
            if view == "incoming":
                list_rows = [
                    row
                    for row in list_rows
                    if q_lower in (row.get("name") or "").casefold()
                    or q_lower in (row.get("code") or "").casefold()
                    or q_lower in row["po"].code.casefold()
                ]
            else:
                list_rows = [
                    row
                    for row in list_rows
                    if q_lower in row["sku"].code.casefold()
                    or q_lower in row["sku"].name.casefold()
                ]

        pager = Paginator(list_rows, PAGE_SIZE)
        rows_page = pager.get_page(page_num)
        page_rows = list(rows_page)

        selected = None
        if view == "incoming":
            if sel_po_line.isdigit():
                selected = next(
                    (r for r in list_rows if str(r["line"].pk) == sel_po_line),
                    None,
                )
            if selected is None and page_rows:
                selected = page_rows[0]
        else:
            if sel_sku:
                selected = next(
                    (
                        r
                        for r in list_rows
                        if r["sku"].code == sel_sku
                        and (not sel_wh.isdigit() or str(r["warehouse"].pk) == sel_wh)
                    ),
                    None,
                )
            if selected is None and page_rows:
                selected = page_rows[0]

        other_balances: list[dict] = []
        if selected and selected.get("kind") == "balance":
            other_links = list(
                SKUWarehouse.objects.select_related("sku", "warehouse")
                .filter(sku_id=selected["sku"].pk)
                .exclude(warehouse_id=selected["warehouse"].pk)
                .order_by("warehouse__code")
            )
            other_totals = _stock_totals_for_links(other_links)
            other_balances = [
                _build_balance_row(link, *other_totals[(link.sku_id, link.warehouse_id)])
                for link in other_links
            ]

        movement_qs = StockMovement.objects.select_related(
            "sku", "warehouse", "work_order"
        ).order_by("-created_at")
        if q:
            movement_qs = movement_qs.filter(
                Q(sku__code__icontains=q) | Q(reference__icontains=q) | Q(notes__icontains=q)
            )
        if wh_filter is not None:
            movement_qs = movement_qs.filter(warehouse_id=wh_filter)
        mov_pager = Paginator(movement_qs, MOVEMENT_PAGE_SIZE)

        can_edit = can_mutate_warehouse(request.user)
        ctx.update(
            {
                "q": q,
                "warehouse_id": warehouse_id,
                "view": view,
                "warehouses": warehouses,
                "product_count": len(product_rows),
                "low_stock_count": low_stock_count,
                "incoming_po_count": incoming_po_count,
                "incoming_covers_all_warehouses": True,
                "rows_page": rows_page,
                "selected_row": selected,
                "other_balances": other_balances,
                "movements_page": mov_pager.get_page(mov_page),
                "open_issues": WarehouseIssue.objects.filter(status=IssueStatus.OPEN)
                .select_related("work_order", "warehouse")
                .prefetch_related("lines__sku"),
                "can_confirm_issue": can_confirm_warehouse_issue(request.user),
                "can_edit_warehouse": can_edit,
                "can_create_pr": user_has_permission(request.user, "procurement.edit") and can_edit,
                "submit_token": uuid.uuid4().hex,
                "sku_catalog_empty": not SKU.objects.exists(),
                "balance_links_empty": not product_rows and view != "incoming",
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        from apps.procurement.services import ProcurementService

        require_permission(
            request.user,
            "warehouse.edit",
            message=_("Anbar əməliyyatı icazəniz yoxdur."),
        )
        if not can_mutate_warehouse(request.user):
            raise PermissionDenied(_("Anbar əməliyyatı icazəniz yoxdur."))

        action = request.POST.get("action")
        token = (request.POST.get("submit_token") or "").strip()
        session_key = f"wh_action_{action}"
        def _back_to_list(**extra):
            qs = _warehouse_list_redirect_params(request, extra=extra or None)
            url = reverse("erp:warehouse")
            return redirect(f"{url}?{qs}" if qs else url)

        if token and request.session.get(session_key) == token:
            messages.info(request, _("Bu forma artıq göndərilib."))
            return _back_to_list()

        try:
            if action == "create_pr":
                require_permission(
                    request.user,
                    "procurement.edit",
                    message=_("Satınalma sorğusu yaratmaq icazəniz yoxdur."),
                )
                link_id = request.POST.get("sku_warehouse_id")
                stock_id = request.POST.get("stock_id")
                if link_id:
                    link = get_object_or_404(
                        SKUWarehouse.objects.select_related("sku", "warehouse"),
                        pk=link_id,
                    )
                    pr = ProcurementService.create_pr_from_low_stock(
                        sku_warehouse=link, requested_by=request.user
                    )
                    sel_extra = {"sel_sku": link.sku.code, "sel_wh": link.warehouse_id, "view": "low"}
                else:
                    stock = get_object_or_404(Stock, pk=stock_id)
                    pr = ProcurementService.create_pr_from_low_stock(
                        stock=stock, requested_by=request.user
                    )
                    sel_extra = {
                        "sel_sku": stock.sku.code,
                        "sel_wh": stock.warehouse_id,
                        "view": "low",
                    }
                messages.success(request, _("PR yaradıldı: %(code)s") % {"code": pr.code})
                if token:
                    request.session[session_key] = token
                    request.session.modified = True
                return _back_to_list(**sel_extra)
            elif action == "confirm_issue":
                if not can_confirm_warehouse_issue(request.user):
                    raise PermissionDenied(_("Anbar çıxışını yalnız anbar təsdiqləyir."))
                issue = get_object_or_404(WarehouseIssue, pk=request.POST.get("issue_id"))
                posted = []
                missing = False
                for line in issue.lines.all():
                    raw_qty = request.POST.get(f"issued_qty_{line.pk}")
                    if raw_qty is None or str(raw_qty).strip() == "":
                        missing = True
                        break
                    posted.append(
                        {
                            "id": line.pk,
                            "issued_qty": str(raw_qty).replace(",", "."),
                            "unit_cost": str(
                                request.POST.get(f"unit_cost_{line.pk}") or "0"
                            ).replace(",", "."),
                        }
                    )
                if missing:
                    messages.error(request, _("Hər sətir üçün faktiki miqdar yazılmalıdır."))
                    return _back_to_list()
                confirm_issue(issue, actor=request.user, lines=posted)
                messages.success(
                    request, _("%(code)s üzrə çıxış təsdiqləndi.") % {"code": issue.code}
                )
            elif action == "create_sku":
                sku = create_sku(
                    code=request.POST.get("code", ""),
                    name=request.POST.get("name", ""),
                    unit=request.POST.get("unit") or DEFAULT_SKU_UNIT,
                    reorder_level=request.POST.get("reorder_level") or 0,
                    warehouses=_parse_create_warehouse_bindings(request),
                    actor=request.user,
                )
                messages.success(request, _("Məhsul yaradıldı: %(code)s") % {"code": sku.code})
                if token:
                    request.session[session_key] = token
                    request.session.modified = True
                return redirect("erp:warehouse_sku_detail", code=sku.code)
            elif action == "adjust_stock":
                sku = get_object_or_404(SKU, pk=request.POST.get("sku_id"))
                warehouse = get_object_or_404(Warehouse, pk=request.POST.get("warehouse_id"))
                adjust_stock(
                    sku=sku,
                    warehouse=warehouse,
                    new_quantity=request.POST.get("quantity"),
                    reason=request.POST.get("reason", ""),
                    actor=request.user,
                )
                messages.success(
                    request,
                    _("Stok düzəldildi: %(sku)s @ %(wh)s")
                    % {"sku": sku.code, "wh": warehouse.code},
                )
                if token:
                    request.session[session_key] = token
                    request.session.modified = True
                return _back_to_list(sel_sku=sku.code, sel_wh=warehouse.pk)
            else:
                messages.error(request, _("Naməlum əməliyyat."))
        except (DomainError, ValueError) as exc:
            messages.error(request, str(exc))
            return _back_to_list()

        if token:
            request.session[session_key] = token
            request.session.modified = True
        return _back_to_list()


class WarehouseSkuDetailView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/warehouse_sku_detail.html"
    permission_required = "warehouse.view"
    permission_denied_message = "Anbara baxış icazəniz yoxdur."

    def get_sku(self):
        return get_object_or_404(SKU, code=self.kwargs["code"])

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        sku = self.get_sku()
        mov_page = self.request.GET.get("page") or "1"
        balance_rows = warehouse_balance_rows(sku=sku)
        linked_ids = {row["warehouse"].pk for row in balance_rows}
        movements = (
            StockMovement.objects.filter(sku=sku)
            .select_related("warehouse", "work_order")
            .order_by("-created_at")
        )
        pager = Paginator(movements, MOVEMENT_PAGE_SIZE)
        ctx.update(
            {
                "sku": sku,
                "balance_rows": balance_rows,
                "movements_page": pager.get_page(mov_page),
                "warehouses": Warehouse.objects.order_by("code"),
                "unlinked_warehouses": Warehouse.objects.exclude(pk__in=linked_ids).order_by(
                    "code"
                ),
                "can_edit_warehouse": can_mutate_warehouse(self.request.user),
                "submit_token": uuid.uuid4().hex,
                "sku_unit_choices": sku_unit_choices(),
                "sku_unit_payload": sku_unit_payload(),
                "default_sku_unit": DEFAULT_SKU_UNIT,
                "unit_locked": sku_has_stock_movements(sku),
                "total_on_hand": sum((r["quantity"] for r in balance_rows), Decimal("0")),
                "is_low": any(r["is_low"] for r in balance_rows),
                "low_count": sum(1 for r in balance_rows if r["is_low"]),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        require_permission(
            request.user,
            "warehouse.edit",
            message=_("Anbar əməliyyatı icazəniz yoxdur."),
        )
        if not can_mutate_warehouse(request.user):
            raise PermissionDenied(_("Anbar əməliyyatı icazəniz yoxdur."))
        sku = self.get_sku()
        action = request.POST.get("action")
        token = (request.POST.get("submit_token") or "").strip()
        session_key = f"wh_sku_{sku.pk}_{action}"
        if token and request.session.get(session_key) == token:
            messages.info(request, _("Bu forma artıq göndərilib."))
            return redirect("erp:warehouse_sku_detail", code=sku.code)
        try:
            if action == "update_sku":
                unit_arg = request.POST.get("unit")
                if sku_has_stock_movements(sku):
                    unit_arg = None  # ignore posted unit when locked
                # One txn: name/unit + all warehouse mins + audits; errors after exit.
                with transaction.atomic():
                    update_sku(
                        sku,
                        name=request.POST.get("name", ""),
                        unit=unit_arg if unit_arg is not None else None,
                        actor=request.user,
                    )
                    for link in sku.warehouse_links.select_related("warehouse").order_by(
                        "warehouse__code"
                    ):
                        raw = request.POST.get(f"reorder_{link.warehouse_id}")
                        if raw is None:
                            continue
                        set_sku_warehouse_reorder(
                            link=link, reorder_level=raw, actor=request.user
                        )
                messages.success(request, _("Məhsul yeniləndi."))
            elif action == "link_warehouse":
                warehouse = get_object_or_404(Warehouse, pk=request.POST.get("warehouse_id"))
                link_sku_warehouse(
                    sku=sku,
                    warehouse=warehouse,
                    reorder_level=request.POST.get("reorder_level") or "0",
                    actor=request.user,
                )
                messages.success(
                    request,
                    _("Anbar bağlandı: %(wh)s") % {"wh": warehouse.name or warehouse.code},
                )
            elif action == "adjust_stock":
                warehouse = get_object_or_404(Warehouse, pk=request.POST.get("warehouse_id"))
                if not SKUWarehouse.objects.filter(sku=sku, warehouse=warehouse).exists():
                    raise DomainError(
                        _("Əvvəlcə məhsulu bu anbara bağlayın, sonra qalıq daxil edin.")
                    )
                adjust_stock(
                    sku=sku,
                    warehouse=warehouse,
                    new_quantity=request.POST.get("quantity"),
                    reason=request.POST.get("reason", ""),
                    actor=request.user,
                )
                messages.success(request, _("Stok düzəldildi."))
            else:
                messages.error(request, _("Naməlum əməliyyat."))
        except (DomainError, ValueError) as exc:
            messages.error(request, str(exc))
            return redirect("erp:warehouse_sku_detail", code=sku.code)
        if token:
            request.session[session_key] = token
            request.session.modified = True
        return redirect("erp:warehouse_sku_detail", code=sku.code)


class WarehouseSkuCreateView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/warehouse_sku_form.html"
    permission_required = "warehouse.edit"
    permission_denied_message = "Məhsul yaratmaq icazəniz yoxdur."

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not can_mutate_warehouse(request.user):
            raise PermissionDenied(_("Məhsul yaratmaq icazəniz yoxdur."))
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        posted_wh = set(self.request.POST.getlist("warehouse_ids"))
        warehouses = []
        for wh in Warehouse.objects.order_by("code"):
            warehouses.append(
                {
                    "obj": wh,
                    "checked": str(wh.pk) in posted_wh if posted_wh else False,
                    "reorder": self.request.POST.get(f"reorder_{wh.pk}", "0"),
                }
            )
        ctx.update(
            {
                "mode": "create",
                "submit_token": uuid.uuid4().hex,
                "sku_unit_choices": sku_unit_choices(),
                "sku_unit_payload": sku_unit_payload(),
                "default_sku_unit": DEFAULT_SKU_UNIT,
                "suggested_code": suggest_next_sku_code(),
                "warehouses": warehouses,
                "similar_url": reverse("erp:warehouse_sku_similar"),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not can_mutate_warehouse(request.user):
            raise PermissionDenied(_("Məhsul yaratmaq icazəniz yoxdur."))
        token = (request.POST.get("submit_token") or "").strip()
        session_key = "wh_sku_create"
        if token and request.session.get(session_key) == token:
            last = request.session.get("wh_sku_create_code")
            if last:
                messages.info(request, _("Bu forma artıq göndərilib."))
                return redirect("erp:warehouse_sku_detail", code=last)
        try:
            sku = create_sku(
                code=request.POST.get("code", ""),
                name=request.POST.get("name", ""),
                unit=request.POST.get("unit") or DEFAULT_SKU_UNIT,
                reorder_level=request.POST.get("reorder_level") or 0,
                warehouses=_parse_create_warehouse_bindings(request),
                actor=request.user,
            )
        except DomainError as exc:
            messages.error(request, str(exc))
            return self.render_to_response(self.get_context_data())
        if token:
            request.session[session_key] = token
            request.session["wh_sku_create_code"] = sku.code
            request.session.modified = True
        messages.success(request, _("Məhsul yaradıldı: %(code)s") % {"code": sku.code})
        return redirect("erp:warehouse_sku_detail", code=sku.code)


class WarehouseSkuSimilarView(PermissionRequiredMixin, StaffRequiredMixin, View):
    """JSON: similar catalog names while typing on the create form."""

    permission_required = "warehouse.view"

    def get(self, request, *args, **kwargs):
        q = (request.GET.get("q") or "").strip()
        rows = []
        for sku in find_similar_skus(name=q, limit=8):
            rows.append(
                {
                    "code": sku.code,
                    "name": sku.name,
                    "unit": sku.unit,
                    "url": reverse("erp:warehouse_sku_detail", kwargs={"code": sku.code}),
                }
            )
        return JsonResponse({"results": rows})

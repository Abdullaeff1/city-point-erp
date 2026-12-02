"""Procurement operator UI — PR / Supplier / PO / RFQ (Phase 4.4.2.3)."""

from __future__ import annotations

import uuid
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.generic import TemplateView

from apps.accounts.mixins import PermissionRequiredMixin, StaffRequiredMixin
from apps.core.services import DomainError
from apps.rbac.services import require_permission, user_has_permission
from apps.procurement.models import (
    ComparisonCoverage,
    POLine,
    POStatus,
    PRLineAward,
    PRSource,
    PRStatus,
    PurchaseOrder,
    PurchaseRequest,
    QuoteLineResponseStatus,
    RFQ,
    RFQDispatchChannel,
    RFQInvitation,
    RFQQuote,
)
from apps.procurement.services import ProcurementService
from apps.parties.models import Party, PartyStatus
from apps.warehouse.models import SKU, Warehouse


PAGE_SIZE = 40


def _can_edit(user) -> bool:
    from apps.accounts.models import Role

    if getattr(user, "role", None) == Role.MANAGEMENT:
        return False
    return user_has_permission(user, "procurement.edit")


def _can_approve(user) -> bool:
    return user_has_permission(user, "procurement.approve")


def _can_escalate_pr(user) -> bool:
    """Supply may queue a PR for Management; Management decides on the hub."""
    return _can_edit(user)


def _pending_pr_process(pr: PurchaseRequest):
    from django.contrib.contenttypes.models import ContentType

    from apps.procurement.services import WF_PROCUREMENT_PR
    from apps.workflows.models import ApprovalRequest, ApprovalStatus

    ct = ContentType.objects.get_for_model(PurchaseRequest)
    return list(
        ApprovalRequest.objects.filter(
            workflow_code=WF_PROCUREMENT_PR,
            status=ApprovalStatus.PENDING,
            entity_type=ct,
            entity_id=pr.pk,
        ).order_by("id")
    )


def _latest_pr_process_decision(pr: PurchaseRequest):
    """Most recent decided process approval (for reject reason on supply UI)."""
    from django.contrib.contenttypes.models import ContentType

    from apps.procurement.services import WF_PROCUREMENT_PR
    from apps.workflows.models import ApprovalRequest, ApprovalStatus

    ct = ContentType.objects.get_for_model(PurchaseRequest)
    return (
        ApprovalRequest.objects.filter(
            workflow_code=WF_PROCUREMENT_PR,
            entity_type=ct,
            entity_id=pr.pk,
        )
        .exclude(status=ApprovalStatus.PENDING)
        .order_by("-decided_at", "-id")
        .first()
    )


def _pr_ids_with_pending_process(pr_ids) -> set[int]:
    from django.contrib.contenttypes.models import ContentType

    from apps.procurement.services import WF_PROCUREMENT_PR
    from apps.workflows.models import ApprovalRequest, ApprovalStatus

    if not pr_ids:
        return set()
    ct = ContentType.objects.get_for_model(PurchaseRequest)
    return set(
        ApprovalRequest.objects.filter(
            workflow_code=WF_PROCUREMENT_PR,
            status=ApprovalStatus.PENDING,
            entity_type=ct,
            entity_id__in=pr_ids,
        ).values_list("entity_id", flat=True)
    )


def _pr_allows_po(pr: PurchaseRequest) -> bool:
    """Priced/draft PO and RFQ while PR is submitted, approved, or ordered (not rejected)."""
    return pr.status in {PRStatus.SUBMITTED, PRStatus.APPROVED, PRStatus.ORDERED}


def _pending_commitments_for_pr(pr: PurchaseRequest):
    from django.contrib.contenttypes.models import ContentType

    from apps.procurement.services import WF_PROCUREMENT_COMMITMENT
    from apps.workflows.models import ApprovalRequest, ApprovalStatus

    ct = ContentType.objects.get_for_model(PurchaseRequest)
    return list(
        ApprovalRequest.objects.filter(
            workflow_code=WF_PROCUREMENT_COMMITMENT,
            status=ApprovalStatus.PENDING,
            entity_type=ct,
            entity_id=pr.pk,
        ).order_by("-id")[:5]
    )


class ProcurementListView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/procurement.html"
    permission_required = "procurement.view"
    permission_denied_message = "Satınalmaya baxış icazəniz yoxdur."

    def get_context_data(self, **kwargs):
        from apps.erp.procurement_desk import build_procurement_desk_context

        ctx = super().get_context_data(**kwargs)
        request = self.request
        q = (request.GET.get("q") or "").strip()
        queue = (request.GET.get("queue") or "all").strip().lower()
        pr_code = (request.GET.get("pr") or "").strip()
        po_status = (request.GET.get("po_status") or "").strip().lower()
        page = request.GET.get("page") or "1"
        can_edit = _can_edit(request.user)
        desk = build_procurement_desk_context(
            q=q,
            queue=queue,
            pr_code=pr_code,
            page=page,
            can_edit=can_edit,
            po_status=po_status,
        )
        ctx.update(desk)
        ctx.update(
            {
                "warehouses": Warehouse.objects.order_by("code"),
                "suppliers": ProcurementService.supplier_queryset().filter(status=PartyStatus.ACTIVE),
                "can_edit_procurement": can_edit,
                "can_approve_procurement": _can_approve(request.user),
                "submit_token": uuid.uuid4().hex,
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        from apps.maintenance.costs import sync_procurement_cost

        action = request.POST.get("action")
        token = (request.POST.get("submit_token") or "").strip()
        session_key = f"proc_{action}"
        # Durable receipt idempotency is handled by operation_key in the service layer.
        if action != "receive_po" and token and request.session.get(session_key) == token:
            messages.info(request, _("Bu forma artıq göndərilib."))
            return redirect("erp:procurement")

        try:
            if action == "approve_pr":
                if not _can_escalate_pr(request.user):
                    raise PermissionDenied(_("Satınalmanı Rəhbərliyə göndərmək icazəniz yoxdur."))
                pr = get_object_or_404(PurchaseRequest, pk=request.POST.get("pr_id"))
                try:
                    ProcurementService.approve_pr(pr, actor=request.user)
                except DomainError as exc:
                    msg = str(exc)
                    if "gözlənilir" in msg.lower() or "Management" in msg:
                        messages.info(
                            request,
                            _("%(code)s Rəhbərlik növbəsinə göndərildi — %(detail)s")
                            % {"code": pr.code, "detail": msg},
                        )
                    else:
                        raise
                else:
                    messages.success(request, _("%(code)s təsdiqləndi") % {"code": pr.code})
            elif action == "create_po":
                require_permission(
                    request.user, "procurement.edit", message=_("PO yaratmaq icazəniz yoxdur.")
                )
                raise DomainError(ProcurementService.DIRECT_PO_RETIRED_MSG)
            elif action == "set_line_price":
                require_permission(
                    request.user,
                    "procurement.edit",
                    message=_("Satınalma qiyməti dəyişmək icazəniz yoxdur."),
                )
                line = get_object_or_404(
                    POLine.objects.select_related("po__pr"), pk=request.POST.get("line_id")
                )
                raw = str(request.POST.get("unit_price") or "0").strip().replace(" ", "").replace(",", ".")
                try:
                    price = Decimal(raw)
                except InvalidOperation:
                    messages.error(request, _("Qiymət rəqəm olmalıdır."))
                    return redirect("erp:procurement")
                ProcurementService.set_po_line_unit_price(
                    line, unit_price=price, actor=request.user
                )
                if line.po.pr_id and line.po.pr.work_order_id:
                    sync_procurement_cost(line.po.pr.work_order)
                messages.success(request, _("Satınalma qiyməti saxlanıldı."))
            elif action == "receive_po":
                require_permission(
                    request.user, "procurement.edit", message=_("PO qəbulu icazəniz yoxdur.")
                )
                po = get_object_or_404(PurchaseOrder, pk=request.POST.get("po_id"))
                wh = Warehouse.objects.filter(pk=request.POST.get("warehouse_id") or None).first()
                if wh is None:
                    wh = Warehouse.objects.first()
                if not wh:
                    messages.error(request, _("Anbar yoxdur"))
                else:
                    receive_mode = (request.POST.get("receive_mode") or "full").strip().lower()
                    operation_key = (request.POST.get("operation_key") or "").strip() or uuid.uuid4().hex
                    line_qtys = {}
                    for line in po.lines.all():
                        raw = request.POST.get(f"recv_qty_{line.pk}")
                        if raw is not None and str(raw).strip() != "":
                            line_qtys[line.pk] = str(raw).replace(",", ".")
                    if receive_mode == "partial":
                        result = ProcurementService.receive_po(
                            po,
                            warehouse=wh,
                            actor=request.user,
                            line_qtys=line_qtys,
                            operation_key=operation_key,
                            receive_mode="partial",
                        )
                    else:
                        result = ProcurementService.receive_po(
                            po,
                            warehouse=wh,
                            actor=request.user,
                            line_qtys=None,
                            operation_key=operation_key,
                            receive_mode="full",
                        )
                    result.refresh_from_db()
                    if getattr(result, "receipt_replayed", False):
                        messages.info(request, _("Bu qəbul artıq qeydə alınıb."))
                    else:
                        messages.success(
                            request,
                            _("%(code)s qəbul edildi (%(status)s)")
                            % {"code": result.code, "status": result.status},
                        )
            elif action == "create_rfq":
                require_permission(
                    request.user, "procurement.edit", message=_("RFQ yaratmaq icazəniz yoxdur.")
                )
                pr = get_object_or_404(PurchaseRequest, pk=request.POST.get("pr_id"))
                rfq = ProcurementService.create_rfq_from_pr(pr, actor=request.user)
                messages.success(request, _("RFQ: %(code)s") % {"code": rfq.code})
                if token:
                    request.session[session_key] = token
                    request.session.modified = True
                return redirect("erp:procurement_rfq_detail", code=rfq.code)
            else:
                messages.error(request, _("Naməlum əməliyyat."))
        except DomainError as exc:
            messages.info(request, str(exc))
        except (ValueError, PermissionDenied) as exc:
            messages.error(request, str(exc))

        if token:
            request.session[session_key] = token
            request.session.modified = True
        return redirect("erp:procurement")


class ProcurementPRCreateView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/procurement_pr_form.html"
    permission_required = "procurement.edit"
    permission_denied_message = "Satınalma sorğusu yaratmaq icazəniz yoxdur."

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not _can_edit(request.user):
            raise PermissionDenied(_("Satınalma sorğusu yaratmaq icazəniz yoxdur."))
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["skus"] = SKU.objects.order_by("code")[:500]
        ctx["submit_token"] = uuid.uuid4().hex
        ctx["line_range"] = range(5)
        return ctx

    def post(self, request, *args, **kwargs):
        if not _can_edit(request.user):
            raise PermissionDenied(_("Satınalma sorğusu yaratmaq icazəniz yoxdur."))
        token = (request.POST.get("submit_token") or "").strip()
        if token and request.session.get("proc_manual_pr") == token:
            last = request.session.get("proc_manual_pr_code")
            if last:
                messages.info(request, _("Bu forma artıq göndərilib."))
                return redirect("erp:procurement_pr_detail", code=last)
        # Ignore any posted source — server assigns MANUAL.
        lines = []
        for i in range(12):
            desc = request.POST.get(f"line_description_{i}", "")
            qty = request.POST.get(f"line_qty_{i}", "")
            unit = request.POST.get(f"line_unit_{i}", "")
            sku_id = request.POST.get(f"line_sku_{i}") or None
            if not str(desc).strip() and not sku_id and not str(qty).strip():
                continue
            lines.append(
                {
                    "description": desc,
                    "qty": qty or "0",
                    "unit": unit,
                    "sku_id": sku_id,
                }
            )
        try:
            pr = ProcurementService.create_manual_pr(
                actor=request.user,
                title=request.POST.get("title", ""),
                notes=request.POST.get("notes", ""),
                lines=lines,
            )
        except DomainError as exc:
            messages.error(request, str(exc))
            return self.render_to_response(self.get_context_data())
        if token:
            request.session["proc_manual_pr"] = token
            request.session["proc_manual_pr_code"] = pr.code
            request.session.modified = True
        messages.success(request, _("PR yaradıldı: %(code)s") % {"code": pr.code})
        return redirect("erp:procurement_pr_detail", code=pr.code)


class ProcurementPRDetailView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/procurement_pr_detail.html"
    permission_required = "procurement.view"
    permission_denied_message = "Satınalmaya baxış icazəniz yoxdur."

    def get_pr(self):
        return get_object_or_404(
            PurchaseRequest.objects.select_related(
                "work_order", "requested_by", "source_po"
            ).prefetch_related(
                "lines__sku", "rfqs", "purchase_orders__supplier_party"
            ),
            code=self.kwargs["code"],
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        pr = self.get_pr()
        qty_progress = ProcurementService.pr_qty_progress(pr)
        has_remaining = any(row["outstanding_order"] > 0 for row in qty_progress)
        pending_process = _pending_pr_process(pr)
        process_decision = _latest_pr_process_decision(pr)
        ctx.update(
            {
                "pr": pr,
                "qty_progress": qty_progress,
                "can_edit_procurement": _can_edit(self.request.user),
                "can_approve_procurement": _can_approve(self.request.user),
                # New rule: no Supply "Rəhbərliyə göndər" for process PR.
                "can_escalate_pr": False,
                "pending_pr_process": pending_process,
                "pr_process_decision": process_decision,
                "can_issue_po": False,
                "pending_commitments": _pending_commitments_for_pr(pr),
                "suppliers": ProcurementService.supplier_queryset().filter(status=PartyStatus.ACTIVE),
                "submit_token": uuid.uuid4().hex,
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        pr = self.get_pr()
        action = request.POST.get("action")
        try:
            if action == "approve_pr":
                if not _can_escalate_pr(request.user):
                    raise PermissionDenied(_("Satınalmanı Rəhbərliyə göndərmək icazəniz yoxdur."))
                try:
                    ProcurementService.approve_pr(pr, actor=request.user)
                except DomainError as exc:
                    msg = str(exc)
                    if "gözlənilir" in msg.lower() or "Management" in msg:
                        messages.info(
                            request,
                            _("Rəhbərlik növbəsinə göndərildi — %(detail)s") % {"detail": msg},
                        )
                    else:
                        raise
                else:
                    messages.success(request, _("Təsdiqləndi."))
            elif action == "create_po":
                require_permission(
                    request.user, "procurement.edit", message=_("PO yaratmaq icazəniz yoxdur.")
                )
                raise DomainError(ProcurementService.DIRECT_PO_RETIRED_MSG)
            elif action == "create_rfq":
                require_permission(
                    request.user, "procurement.edit", message=_("RFQ yaratmaq icazəniz yoxdur.")
                )
                rfq = ProcurementService.create_rfq_from_pr(pr, actor=request.user)
                return redirect("erp:procurement_rfq_detail", code=rfq.code)
            else:
                messages.error(request, _("Naməlum əməliyyat."))
        except DomainError as exc:
            messages.info(request, str(exc))
        return redirect("erp:procurement_pr_detail", code=pr.code)


class ProcurementPODetailView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/procurement_po_detail.html"
    permission_required = "procurement.view"
    permission_denied_message = "Satınalmaya baxış icazəniz yoxdur."

    def get_po(self):
        return get_object_or_404(
            PurchaseOrder.objects.select_related(
                "supplier_party", "pr", "source_po"
            ).prefetch_related("lines__sku"),
            code=self.kwargs["code"],
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        po = self.get_po()
        can_reorder = False
        if _can_edit(self.request.user):
            try:
                ProcurementService.assert_can_reorder_po(self.request.user, po)
                can_reorder = True
            except DomainError:
                can_reorder = False
        ctx.update(
            {
                "po": po,
                "warehouses": Warehouse.objects.order_by("code"),
                "can_edit_procurement": _can_edit(self.request.user),
                "can_reorder_from_po": can_reorder,
                "submit_token": uuid.uuid4().hex,
                "operation_key": uuid.uuid4().hex,
                "can_receive": po.status in {POStatus.SENT, POStatus.PARTIAL},
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        from apps.maintenance.costs import sync_procurement_cost

        po = self.get_po()
        action = request.POST.get("action")
        try:
            if action == "set_line_price":
                require_permission(
                    request.user, "procurement.edit", message=_("Qiymət dəyişmək icazəniz yoxdur.")
                )
                line = get_object_or_404(po.lines.all(), pk=request.POST.get("line_id"))
                raw = str(request.POST.get("unit_price") or "0").strip().replace(",", ".")
                price = Decimal(raw)
                ProcurementService.set_po_line_unit_price(
                    line, unit_price=price, actor=request.user
                )
                if po.pr_id and po.pr.work_order_id:
                    sync_procurement_cost(po.pr.work_order)
                messages.success(request, _("Qiymət saxlanıldı."))
            elif action == "receive_po":
                require_permission(
                    request.user, "procurement.edit", message=_("PO qəbulu icazəniz yoxdur.")
                )
                wh = Warehouse.objects.filter(pk=request.POST.get("warehouse_id") or None).first()
                if not wh:
                    raise DomainError(_("Anbar seçilməlidir."))
                receive_mode = (request.POST.get("receive_mode") or "partial").strip().lower()
                operation_key = (request.POST.get("operation_key") or "").strip() or uuid.uuid4().hex
                line_qtys = {}
                for line in po.lines.all():
                    raw = request.POST.get(f"recv_qty_{line.pk}")
                    if raw is not None and str(raw).strip() != "":
                        line_qtys[line.pk] = str(raw).replace(",", ".")
                if receive_mode == "full":
                    result = ProcurementService.receive_po(
                        po,
                        warehouse=wh,
                        actor=request.user,
                        line_qtys=None,
                        operation_key=operation_key,
                        receive_mode="full",
                    )
                else:
                    result = ProcurementService.receive_po(
                        po,
                        warehouse=wh,
                        actor=request.user,
                        line_qtys=line_qtys,
                        operation_key=operation_key,
                        receive_mode="partial",
                    )
                if getattr(result, "receipt_replayed", False):
                    messages.info(request, _("Bu qəbul artıq qeydə alınıb."))
                else:
                    messages.success(request, _("Qəbul edildi."))
            else:
                messages.error(request, _("Naməlum əməliyyat."))
        except (DomainError, ValueError, InvalidOperation) as exc:
            messages.error(request, str(exc))
        return redirect("erp:procurement_po_detail", code=po.code)


class ProcurementPOReorderView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    """GET: əvvəlcədən doldurulmuş forma (DB yazmır). POST: yeni müstəqil PR."""

    template_name = "erp/procurement_po_reorder_form.html"
    permission_required = "procurement.edit"
    permission_denied_message = "Təkrar alış icazəniz yoxdur."

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not _can_edit(request.user):
            raise PermissionDenied(_("Təkrar alış icazəniz yoxdur."))
        return super().dispatch(request, *args, **kwargs)

    def get_po(self):
        return get_object_or_404(
            PurchaseOrder.objects.select_related("supplier_party", "pr").prefetch_related(
                "lines__sku", "lines__pr_line"
            ),
            code=self.kwargs["code"],
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        po = self.get_po()
        try:
            ProcurementService.assert_can_reorder_po(self.request.user, po)
        except DomainError as exc:
            raise PermissionDenied(str(exc)) from exc
        rows = ProcurementService.reorder_form_rows(po)
        # Keep posted values on validation error
        posted_rows = kwargs.get("posted_rows")
        if posted_rows is not None:
            rows = posted_rows
        total = Decimal("0")
        for r in rows:
            price = r.get("unit_price")
            qty = r.get("qty") or Decimal("0")
            if price is not None and str(price).strip() != "":
                try:
                    total += Decimal(str(qty)) * Decimal(str(price))
                except (InvalidOperation, TypeError, ValueError):
                    pass
        ctx.update(
            {
                "po": po,
                "rows": rows,
                "currency": "AZN",
                "line_total": total.quantize(Decimal("0.01")),
                "submit_token": uuid.uuid4().hex,
                "title_default": f"Təkrar alış — {po.code}",
                "skus": SKU.objects.order_by("code")[:500],
            }
        )
        return ctx

    def _parse_posted_lines(self, request) -> list[dict]:
        lines = []
        for i in range(40):
            prefix = f"line_{i}_"
            if f"{prefix}description" not in request.POST and f"{prefix}qty" not in request.POST:
                # allow sparse indices when rows removed client-side
                if not any(k.startswith(prefix) for k in request.POST):
                    continue
            desc = (request.POST.get(f"{prefix}description") or "").strip()
            sku_id = request.POST.get(f"{prefix}sku_id") or None
            qty = request.POST.get(f"{prefix}qty") or ""
            unit = request.POST.get(f"{prefix}unit") or "pcs"
            price_raw = request.POST.get(f"{prefix}unit_price")
            if not desc and not sku_id and not str(qty).strip():
                continue
            row = {
                "description": desc,
                "sku_id": sku_id,
                "qty": qty or "0",
                "unit": unit,
                "source_po_line_id": request.POST.get(f"{prefix}source_po_line_id") or None,
            }
            if price_raw is not None and str(price_raw).strip() != "":
                row["unit_price"] = str(price_raw).replace(",", ".")
            else:
                row["unit_price"] = None
            lines.append(row)
        return lines

    def post(self, request, *args, **kwargs):
        if not _can_edit(request.user):
            raise PermissionDenied(_("Təkrar alış icazəniz yoxdur."))
        po = self.get_po()
        token = (request.POST.get("submit_token") or "").strip()
        session_key = f"proc_po_reorder_{po.code}"
        if token and request.session.get(session_key) == token:
            last = request.session.get(f"{session_key}_pr")
            if last:
                messages.info(request, _("Bu forma artıq göndərilib."))
                return redirect("erp:procurement_pr_detail", code=last)
        lines = self._parse_posted_lines(request)
        try:
            pr = ProcurementService.reorder_from_po(
                po,
                actor=request.user,
                lines=lines,
                title=request.POST.get("title") or "",
                notes=request.POST.get("notes") or "",
            )
        except DomainError as exc:
            messages.error(request, str(exc))
            posted_rows = []
            for ln in lines:
                posted_rows.append(
                    {
                        "source_po_line_id": ln.get("source_po_line_id"),
                        "sku_id": ln.get("sku_id"),
                        "sku_code": "",
                        "description": ln.get("description") or "",
                        "qty": ln.get("qty") or "",
                        "unit": ln.get("unit") or "pcs",
                        "unit_price": ln.get("unit_price"),
                        "last_unit_price": ln.get("unit_price"),
                        "price_known": ln.get("unit_price") is not None,
                        "issues": [],
                        "needs_fix": False,
                    }
                )
            return self.render_to_response(
                self.get_context_data(posted_rows=posted_rows)
            )
        if token:
            request.session[session_key] = token
            request.session[f"{session_key}_pr"] = pr.code
            request.session.modified = True
        messages.success(
            request,
            _("Təkrar alış yaradıldı: %(code)s (mənbə %(src)s)")
            % {"code": pr.code, "src": po.code},
        )
        return redirect("erp:procurement_pr_detail", code=pr.code)


class ProcurementSupplierListView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/procurement_suppliers.html"
    permission_required = "procurement.view"
    permission_denied_message = "Satınalmaya baxış icazəniz yoxdur."

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        q = (self.request.GET.get("q") or "").strip()
        qs = ProcurementService.supplier_queryset()
        if q:
            qs = qs.filter(
                Q(legal_name__icontains=q)
                | Q(brand_name__icontains=q)
                | Q(tax_id__icontains=q)
                | Q(contact_email__icontains=q)
            )
        raw_status = self.request.GET.get("status")
        status = PartyStatus.ACTIVE if raw_status is None else raw_status.strip()
        if status == "":
            status = PartyStatus.ACTIVE
        if status != "all" and status in {c.value for c in PartyStatus}:
            qs = qs.filter(status=status)
        elif status != "all":
            status = PartyStatus.ACTIVE
            qs = qs.filter(status=status)
        page = Paginator(qs, PAGE_SIZE).get_page(self.request.GET.get("page") or "1")
        ctx.update(
            {
                "q": q,
                "status": status,
                "suppliers_page": page,
                "can_edit_procurement": _can_edit(self.request.user),
                "statuses": PartyStatus.choices,
            }
        )
        return ctx


class ProcurementSupplierFormView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/procurement_supplier_form.html"
    permission_required = "procurement.edit"
    permission_denied_message = "Podratçı idarəetməsi icazəniz yoxdur."

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not _can_edit(request.user):
            raise PermissionDenied(_("Podratçı idarəetməsi icazəniz yoxdur."))
        return super().dispatch(request, *args, **kwargs)

    def get_party(self):
        pk = self.kwargs.get("pk")
        if not pk:
            return None
        return get_object_or_404(ProcurementService.supplier_queryset(), pk=pk)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        party = self.get_party()
        ctx.update(
            {
                "party": party,
                "mode": "edit" if party else "create",
                "statuses": PartyStatus.choices,
                "submit_token": uuid.uuid4().hex,
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        party = self.get_party()
        token = (request.POST.get("submit_token") or "").strip()
        session_key = f"proc_supplier_{party.pk if party else 'new'}"
        if token and request.session.get(session_key) == token:
            messages.info(request, _("Bu forma artıq göndərilib."))
            if party:
                return redirect("erp:procurement_supplier_detail", pk=party.pk)
            return redirect("erp:procurement_suppliers")
        try:
            party = ProcurementService.create_or_update_supplier(
                actor=request.user,
                party=party,
                legal_name=request.POST.get("legal_name", ""),
                brand_name=request.POST.get("brand_name", ""),
                tax_id=request.POST.get("tax_id", ""),
                contact_email=request.POST.get("contact_email", ""),
                contact_phone=request.POST.get("contact_phone", ""),
                notes=request.POST.get("notes", ""),
                status=request.POST.get("status") or PartyStatus.ACTIVE,
            )
        except DomainError as exc:
            messages.error(request, str(exc))
            return self.render_to_response(self.get_context_data())
        if token:
            request.session[session_key] = token
            request.session.modified = True
        messages.success(request, _("Podratçı saxlanıldı."))
        return redirect("erp:procurement_supplier_detail", pk=party.pk)


class ProcurementSupplierDetailView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/procurement_supplier_detail.html"
    permission_required = "procurement.view"
    permission_denied_message = "Satınalmaya baxış icazəniz yoxdur."

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        party = get_object_or_404(ProcurementService.supplier_queryset(), pk=self.kwargs["pk"])
        pos = PurchaseOrder.objects.filter(supplier_party=party).select_related("pr").order_by("-id")[:50]
        ctx.update(
            {
                "party": party,
                "purchase_orders": pos,
                "can_edit_procurement": _can_edit(self.request.user),
            }
        )
        return ctx


class ProcurementRFQDetailView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    template_name = "erp/procurement_rfq_detail.html"
    permission_required = "procurement.view"
    permission_denied_message = "Satınalmaya baxış icazəniz yoxdur."

    def get_rfq(self):
        return get_object_or_404(
            RFQ.objects.select_related("pr").prefetch_related(
                "quotes__supplier_party",
                "quotes__lines",
                "invitations__supplier_party",
                "invitations__lines",
            ),
            code=self.kwargs["code"],
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        rfq = self.get_rfq()
        quotes = list(rfq.quotes.select_related("supplier_party").order_by("unit_price", "id"))
        pr_lines = list(rfq.pr.lines.select_related("sku").order_by("id")) if rfq.pr_id else []
        qty_progress = ProcurementService.pr_qty_progress(rfq.pr) if rfq.pr_id else []
        remaining_total_qty = sum(
            (row["outstanding_order"] for row in qty_progress), Decimal("0")
        )
        comparison_raw = (
            ProcurementService.build_line_comparison(rfq)
            if rfq.pr_id
            else {"rows": [], "suppliers": []}
        )
        comparison_suppliers = comparison_raw.get("suppliers") or []
        comparison_rows = []
        for row in comparison_raw.get("rows") or []:
            cells_ordered = []
            for s in comparison_suppliers:
                cell = row.cells.get(s["id"])
                cells_ordered.append({"supplier_id": s["id"], "cell": cell})
            comparison_rows.append(
                {
                    "pr_line": row.pr_line,
                    "remaining_qty": row.remaining_qty,
                    "cells_ordered": cells_ordered,
                }
            )
        comparison = {"rows": comparison_rows, "suppliers": comparison_suppliers}
        active_awards = []
        if rfq.pr_id:
            active_awards = list(
                PRLineAward.objects.filter(pr=rfq.pr, is_active=True)
                .select_related("pr_line", "supplier_party", "quote_line", "po_line")
                .order_by("pr_line_id")
            )
        invitations = list(
            RFQInvitation.objects.filter(rfq=rfq)
            .select_related("supplier_party")
            .prefetch_related("lines__pr_line")
            .order_by("-is_active", "-created_at")
        )
        has_unissued_awards = any(a.po_line_id is None for a in active_awards)
        can_award = (
            _can_edit(self.request.user)
            and rfq.pr_id is not None
            and _pr_allows_po(rfq.pr)
            and remaining_total_qty > 0
        )
        po_outcomes = self.request.session.pop(f"rfq_po_outcomes_{rfq.code}", None)
        ctx.update(
            {
                "rfq": rfq,
                "quotes": quotes,
                "pr_lines": pr_lines,
                "qty_progress": qty_progress,
                "remaining_total_qty": remaining_total_qty,
                "suppliers": ProcurementService.supplier_queryset().filter(
                    status=PartyStatus.ACTIVE
                ),
                "can_edit_procurement": _can_edit(self.request.user),
                "can_award_lines": can_award,
                "pending_commitments": (
                    _pending_commitments_for_pr(rfq.pr) if rfq.pr_id else []
                ),
                "line_comparison": comparison,
                "invitations": invitations,
                "active_awards": active_awards,
                "has_unissued_awards": has_unissued_awards,
                "po_outcomes": po_outcomes,
                "dispatch_channels": RFQDispatchChannel.choices,
                "coverage_labels": {
                    ComparisonCoverage.NOT_INVITED: _("Dəvət olunmayıb"),
                    ComparisonCoverage.INVITED_UNANSWERED: _("Cavabsız"),
                    ComparisonCoverage.QUOTED: _("Təklif edilib"),
                },
                "submit_token": uuid.uuid4().hex,
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        rfq = self.get_rfq()
        action = request.POST.get("action")
        try:
            if action in {"add_quote", "select_quote"}:
                # Legacy whole-RFQ price path retired — refuse without writing quotes/POs.
                require_permission(
                    request.user,
                    "procurement.edit",
                    message=_("Satınalma redaktəsi icazəniz yoxdur."),
                )
                raise DomainError(_(ProcurementService.HEADER_QUOTE_RETIRED_MSG))
            elif action == "invite_supplier":
                require_permission(
                    request.user, "procurement.edit", message=_("Dəvət icazəniz yoxdur.")
                )
                supplier = get_object_or_404(Party, pk=request.POST.get("supplier_party_id"))
                line_ids = request.POST.getlist("invite_line_id")
                line_specs = []
                for lid in line_ids:
                    qty_raw = request.POST.get(f"invite_qty_{lid}", "").strip()
                    spec = {"pr_line_id": int(lid)}
                    if qty_raw:
                        spec["qty"] = qty_raw
                    line_specs.append(spec)
                channel = request.POST.get("dispatch_channel") or RFQDispatchChannel.DRAFT
                dispatch_ref = (request.POST.get("dispatch_ref") or "").strip()
                mark = request.POST.get("mark_dispatched") == "1"
                inv = ProcurementService.invite_supplier_to_rfq(
                    rfq,
                    supplier_party=supplier,
                    line_specs=line_specs,
                    actor=request.user,
                    dispatch_channel=channel,
                    dispatch_ref=dispatch_ref,
                    mark_dispatched=mark,
                )
                messages.success(
                    request,
                    _("Dəvət yaradıldı (#%(id)s)%(disp)s")
                    % {
                        "id": inv.pk,
                        "disp": _(" · göndərilib") if inv.is_dispatched else "",
                    },
                )
            elif action == "add_line_quote":
                require_permission(
                    request.user, "procurement.edit", message=_("Təklif əlavə etmək icazəniz yoxdur.")
                )
                supplier = get_object_or_404(Party, pk=request.POST.get("supplier_party_id"))
                line_ids = request.POST.getlist("quote_line_id")
                responses = []
                for lid in line_ids:
                    status = (
                        request.POST.get(f"response_status_{lid}")
                        or QuoteLineResponseStatus.QUOTED
                    )
                    resp = {"pr_line_id": int(lid), "response_status": status}
                    if status == QuoteLineResponseStatus.QUOTED:
                        resp["unit_price"] = request.POST.get(f"unit_price_{lid}", "")
                        qty = request.POST.get(f"qty_{lid}", "").strip()
                        if qty:
                            resp["qty"] = qty
                        vat = request.POST.get(f"vat_rate_{lid}", "").strip()
                        if vat:
                            resp["vat_rate"] = vat
                        resp["price_includes_vat"] = (
                            request.POST.get(f"price_includes_vat_{lid}") == "1"
                        )
                    responses.append(resp)
                ProcurementService.add_rfq_quote_lines(
                    rfq,
                    supplier_party=supplier,
                    line_responses=responses,
                    actor=request.user,
                    supplier_reference=request.POST.get("supplier_reference", ""),
                    notes=request.POST.get("notes", ""),
                    lead_time_days=request.POST.get("lead_time_days") or 0,
                )
                messages.success(request, _("Sətir təklifi əlavə olundu."))
            elif action == "award_lines":
                require_permission(
                    request.user, "procurement.edit", message=_("Mükafat icazəniz yoxdur.")
                )
                if not rfq.pr_id:
                    raise DomainError(_("RFQ PR-ə bağlı deyil."))
                pairs = request.POST.getlist("award_pair")
                selections = []
                for pair in pairs:
                    # format: pr_line_id:quote_line_id
                    parts = str(pair).split(":")
                    if len(parts) != 2:
                        continue
                    pr_line_id, quote_line_id = int(parts[0]), int(parts[1])
                    qty_raw = (
                        request.POST.get(f"award_qty_{pr_line_id}_{quote_line_id}")
                        or request.POST.get(f"award_qty_{pr_line_id}")
                        or ""
                    ).strip()
                    reason_cell = (
                        request.POST.get(f"award_reason_{pr_line_id}_{quote_line_id}")
                        or ""
                    ).strip()
                    sel = {
                        "pr_line_id": pr_line_id,
                        "quote_line_id": quote_line_id,
                        "reason": reason_cell,
                    }
                    if qty_raw:
                        sel["qty"] = qty_raw
                    selections.append(sel)
                awards = ProcurementService.award_pr_lines(
                    rfq.pr,
                    selections,
                    actor=request.user,
                    reason=request.POST.get("award_reason", ""),
                )
                messages.success(
                    request, _("Mükafatlandı: %(n)s sətir") % {"n": len(awards)}
                )
            elif action == "release_award":
                require_permission(
                    request.user, "procurement.edit", message=_("Mükafat icazəniz yoxdur.")
                )
                from django.db import transaction as db_transaction

                from apps.procurement.models import PRLineAward

                award_id = int(request.POST.get("award_id") or 0)
                with db_transaction.atomic():
                    award = (
                        PRLineAward.objects.select_for_update()
                        .filter(
                            pk=award_id,
                            pr_id=rfq.pr_id,
                            is_active=True,
                            po_line__isnull=True,
                        )
                        .first()
                    )
                    if award is None:
                        raise DomainError(_("Buraxılacaq aktiv mükafat tapılmadı."))
                    award.is_active = False
                    award.save(update_fields=["is_active"])
                messages.success(request, _("Mükafat buraxıldı (tarixçə saxlanıldı)."))
            elif action == "create_pos_from_awards":
                require_permission(
                    request.user, "procurement.edit", message=_("PO yaratmaq icazəniz yoxdur.")
                )
                if not rfq.pr_id:
                    raise DomainError(_("RFQ PR-ə bağlı deyil."))
                outcomes = ProcurementService.create_pos_from_awards(
                    rfq.pr, actor=request.user
                )
                serializable = []
                for o in outcomes:
                    serializable.append(
                        {
                            "supplier_id": o.supplier_id,
                            "supplier_name": o.supplier_name,
                            "status": o.status,
                            "message": o.message,
                            "po_code": o.po.code if o.po else "",
                        }
                    )
                    if o.status == "issued" and o.po:
                        messages.success(
                            request,
                            _("%(sup)s: PO %(code)s")
                            % {"sup": o.supplier_name, "code": o.po.code},
                        )
                    elif o.status == "awaiting_financial_approval":
                        messages.info(
                            request,
                            _("%(sup)s: maliyyə təsdiqi gözlənilir — %(msg)s")
                            % {"sup": o.supplier_name, "msg": o.message},
                        )
                    elif o.status == "failed":
                        messages.error(
                            request,
                            _("%(sup)s: %(msg)s")
                            % {"sup": o.supplier_name or "—", "msg": o.message},
                        )
                request.session[f"rfq_po_outcomes_{rfq.code}"] = serializable
            else:
                messages.error(request, _("Naməlum əməliyyat."))
        except DomainError as exc:
            messages.info(request, str(exc))
        return redirect("erp:procurement_rfq_detail", code=rfq.code)


def _annotate_procurement_approval_links(rows):
    """Attach PR/RFQ deep links for Supply RO / ready queues (no decide actions)."""
    from apps.procurement.models import RFQQuote
    from apps.procurement.services import WF_PROCUREMENT_COMMITMENT, WF_PROCUREMENT_PR

    for req in rows:
        payload = req.payload or {}
        code = payload.get("code") or ""
        req.view_url = (
            reverse("erp:procurement_pr_detail", kwargs={"code": code})
            if code
            else reverse("erp:procurement")
        )
        req.view_label = _("PR-ə bax")
        req.kind_label = (
            _("Satınalma öhdəlik")
            if req.workflow_code == WF_PROCUREMENT_COMMITMENT
            else _("Satınalma PR")
        )
        if req.workflow_code == WF_PROCUREMENT_COMMITMENT and payload.get("quote_id"):
            quote = (
                RFQQuote.objects.select_related("rfq")
                .filter(pk=payload.get("quote_id"))
                .first()
            )
            if quote and quote.rfq_id:
                req.view_url = reverse(
                    "erp:procurement_rfq_detail", kwargs={"code": quote.rfq.code}
                )
                req.view_label = _("Təklifə bax")
        bits = [code or f"#{req.entity_id}"]
        if payload.get("amount") not in (None, ""):
            bits.append(f"{payload.get('amount')} {payload.get('currency') or 'AZN'}")
        if payload.get("unit_price"):
            bits.append(f"qiymət {payload.get('unit_price')}")
        if payload.get("supplier_id"):
            bits.append(f"podratçı #{payload.get('supplier_id')}")
        req.detail_bits = " · ".join(bits)
    return rows


class ProcurementPendingApprovalsView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    """Supply read-only inbox of pending PR / commitment approvals (no decide)."""

    template_name = "erp/procurement_pending_approvals.html"
    permission_required = "procurement.view"
    permission_denied_message = "Satınalmaya baxış icazəniz yoxdur."

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        kind = (self.request.GET.get("kind") or "all").strip().lower()
        if kind not in {"all", "pr", "commitment"}:
            kind = "all"
        rows = ProcurementService.list_pending_procurement_approvals(kind=kind)
        _annotate_procurement_approval_links(rows)
        ctx.update(
            {
                "pending": rows,
                "pending_total": len(rows),
                "kind": kind,
                "can_decide": False,
                "page_title": _("Rəhbər təsdiqini gözləyən alışlar"),
            }
        )
        return ctx


class ProcurementReadyToIssueView(PermissionRequiredMixin, StaffRequiredMixin, TemplateView):
    """Issuable Management commitments — same selector as the Supply dashboard card."""

    template_name = "erp/procurement_ready_to_issue.html"
    permission_required = "procurement.view"
    permission_denied_message = "Satınalmaya baxış icazəniz yoxdur."

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        rows = ProcurementService.list_issuable_commitments()
        _annotate_procurement_approval_links(rows)
        ctx.update(
            {
                "ready": rows,
                "ready_total": len(rows),
                "ready_ids": [r.pk for r in rows],
                "page_title": _("Təsdiqlənib sifarişə hazır olan alışlar"),
                "can_edit_procurement": _can_edit(self.request.user),
            }
        )
        return ctx

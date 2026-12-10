"""Finance portal views — A.4–A.7 accountant workspace."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from apps.accounts.mixins import FinancePortalMixin
from apps.accounting.models import (
    Account,
    AccountLifecycle,
    AccountingPeriod,
    JournalEntry,
)
from apps.accounting.services import (
    AccountingService,
    ensure_period,
    import_coa_from_xlsx,
    seed_minimal_coa,
    trial_balance,
)
from apps.billing.models import (
    Charge,
    ChargeSource,
    Invoice,
    InvoiceStatus,
    Payment,
    SupplierInvoice,
    SupplierInvoiceStatus,
    SupplierPayment,
)
from apps.billing.evidence_models import EvidenceStatus, InvoicePaymentEvidence
from apps.billing.evidence_services import (
    OPEN_EVIDENCE_STATUSES,
    link_evidence_to_payment,
    official_documents_for,
    set_evidence_status,
    share_invoice_document,
    upload_official_invoice_document,
)
from apps.billing.policy import in_invoice_window
from apps.billing.services import (
    apply_penalty_charge,
    ar_aging_buckets,
    confirm_invoice,
    generate_invoice_from_charges,
    invoice_balance,
    invoice_vat_summary,
    mark_overdue_invoices,
    record_incoming_payment_verified,
    record_payment,
    void_invoice,
)
from apps.documents.models import Document, DocumentVersion
from apps.finance.ap_services import (
    WF_SUPPLIER_PAYMENT,
    SupplierInvoiceService,
    line_match_snapshot,
    authorizable_payable_amount,
    open_payment_authorization_amount,
    payable_balance,
    payable_recon_snapshot,
    posted_ap_balance,
    supplier_invoice_gross,
    supplier_payment_queue_invoice_ids,
)
from apps.finance.approved_purchases import (
    FOCUS_INVOICE,
    FOCUS_RECEIPT,
    STATUS_ALL,
    STATUS_DONE,
    STATUS_OPEN,
    build_purchases,
    filter_purchases,
    get_purchase,
    normalize_focus,
    normalize_status,
    purchases_for_invoice,
    queue_counts,
)
from apps.finance.dashboard import build_dashboard
from apps.parties.models import Party, PartyStatus
from apps.procurement.models import POLine
from apps.core.services import DomainError
from apps.crm import lease_app_portal
from apps.crm.models import LeaseApplication
from apps.erp.views import (
    BuildingEquipmentListView as ErpBuildingEquipmentListView,
)
from apps.erp.views import (
    BuildingInventoryListView as ErpBuildingInventoryListView,
)
from apps.finance.access import (
    can_approve_payment,
    can_close_period,
    can_mutate_finance,
    can_reopen_period,
)
from apps.finance.creditors import (
    build_creditor_detail,
    build_creditor_register,
    confirm_official,
    parse_optional_decimal4,
    parse_period,
    source_vs_ap_discrepancy,
)
from apps.finance.debtors import build_debtors_register
from apps.finance.subaccounts import (
    ALLOWED_PARENTS,
    EXAMPLE_SUBACCOUNTS,
    SubaccountService,
    account_code_as_of,
    ensure_ar_parent_accounts,
)
from apps.billing.models import SupplierContract
from apps.finance.reports import (
    aging_xlsx_response,
    invoices_xlsx_response,
    trial_balance_xlsx_response,
)
from apps.leases.lease_ops import generate_monthly_lease_charges
from apps.workflows.models import ApprovalRequest, ApprovalStatus
from apps.workflows.services import ApprovalService

WF_PAYMENT = "finance.payment"


def _qaima_fields_from_post(post) -> dict:
    """Parse e-qaimə source fields; blank decimal → None (missing), not zero."""
    fields = {
        "qaima_series": (post.get("qaima_series") or "").strip(),
        "qaima_number": (post.get("qaima_number") or "").strip(),
        "qaima_akt_type": (post.get("qaima_akt_type") or "").strip(),
        "source_status": (post.get("source_status") or "").strip(),
        "main_note": (post.get("main_note") or "").strip(),
        "extra_note": (post.get("extra_note") or "").strip(),
        "advance_series": (post.get("advance_series") or "").strip(),
        "advance_number": (post.get("advance_number") or "").strip(),
        "work_label": (post.get("work_label") or "").strip(),
        "work_category": (post.get("work_category") or "").strip(),
    }
    for key in ("source_net", "source_vat", "source_gross"):
        raw = post.get(key)
        # Only set when key present in POST (create always sends; update may)
        if key in post:
            fields[key] = parse_optional_decimal4(raw)
    return fields


class HomeView(FinancePortalMixin, TemplateView):
    template_name = "finance/home.html"

    def get_context_data(self, **kwargs):
        from apps.comms.links import user_notifications

        ctx = super().get_context_data(**kwargs)
        dash = build_dashboard()
        ctx.update(dash)
        ctx["recent_notifications"] = user_notifications(
            self.request.user, namespace="finance", limit=5
        )
        ctx.update(
            {
                "in_invoice_window": in_invoice_window(),
                "unbilled_count": Charge.objects.filter(invoice__isnull=True).count(),
                "can_mutate": can_mutate_finance(self.request.user),
                "can_approve": can_approve_payment(self.request.user),
            }
        )
        return ctx


class ChargesView(FinancePortalMixin, TemplateView):
    template_name = "finance/charges.html"

    def get_context_data(self, **kwargs):
        from apps.maintenance.billing import pending_cost_decision_queryset

        ctx = super().get_context_data(**kwargs)
        focus = (self.request.GET.get("focus") or "").strip()
        ctx["focus"] = focus
        ctx["pending_wo_decisions"] = list(pending_cost_decision_queryset()[:50])
        ctx["wo_unbilled_charges"] = list(
            Charge.objects.filter(source=ChargeSource.WORK_ORDER, invoice__isnull=True)
            .select_related("party", "work_order", "space")
            .order_by("-created_at")[:50]
        )
        charges_qs = Charge.objects.select_related(
            "party", "lease", "space", "invoice", "work_order"
        )
        if focus == "wo_unbilled":
            charges_qs = charges_qs.filter(
                source=ChargeSource.WORK_ORDER, invoice__isnull=True
            )
        ctx["charges"] = charges_qs[:200]
        parties = {}
        for c in Charge.objects.filter(invoice__isnull=True).select_related("party"):
            parties.setdefault(
                c.party_id, {"party": c.party, "ids": [], "total": Decimal("0")}
            )
            parties[c.party_id]["ids"].append(c.pk)
            parties[c.party_id]["total"] += c.amount or Decimal("0")
        ctx["party_groups"] = list(parties.values())
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        ctx["in_invoice_window"] = in_invoice_window()
        return ctx

    def post(self, request, *args, **kwargs):
        if not can_mutate_finance(request.user):
            messages.error(request, _("İcazə yoxdur."))
            return redirect("finance:charges")
        action = request.POST.get("action")
        try:
            if action == "generate_lease_charges":
                if not in_invoice_window() and request.POST.get("force") != "1":
                    messages.warning(
                        request,
                        _("Invoice pəncərəsi ayın 1–5-i (A.5). Force ilə davam edə bilərsiniz."),
                    )
                stats = generate_monthly_lease_charges()
                messages.success(request, _("İcarə charge: %(stats)s") % {"stats": stats})
            elif action == "invoice_party":
                party = get_object_or_404(Party, pk=request.POST.get("party_id"))
                # Phase 4.3 / 11: depozit kirayə/xidmət ilə eyni fakturada ola bilməz.
                non_deposit = list(
                    Charge.objects.filter(party=party, invoice__isnull=True)
                    .exclude(source=ChargeSource.DEPOSIT)
                    .order_by("pk")
                    .values_list("pk", flat=True)[:100]
                )
                deposit_only = list(
                    Charge.objects.filter(
                        party=party,
                        invoice__isnull=True,
                        source=ChargeSource.DEPOSIT,
                    )
                    .order_by("pk")
                    .values_list("pk", flat=True)[:100]
                )
                ids = non_deposit or deposit_only
                if not ids:
                    messages.warning(request, _("Fakturasız charge yoxdur."))
                else:
                    inv = generate_invoice_from_charges(party, ids)
                    if non_deposit and deposit_only:
                        messages.info(
                            request,
                            _("Depozit ayrıca qaldı — növbəti fakturada kəsilə bilər."),
                        )
                    messages.success(
                        request, _("Draft faktura: %(code)s") % {"code": inv.code}
                    )
                    return redirect("finance:invoice_detail", code=inv.code)
        except (ValueError, DomainError) as exc:
            messages.error(request, str(exc))
        return redirect("finance:charges")


class InvoicesView(FinancePortalMixin, TemplateView):
    template_name = "finance/invoices.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        mark_overdue_invoices()
        status = self.request.GET.get("status", "")
        qs = Invoice.objects.select_related("party", "lease").order_by("-issue_date", "-id")
        if status:
            qs = qs.filter(status=status)
        ctx["invoices"] = qs[:200]
        ctx["status_filter"] = status
        ctx["statuses"] = InvoiceStatus.choices
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        return ctx


class InvoiceExportView(FinancePortalMixin, View):
    def get(self, request, *args, **kwargs):
        qs = Invoice.objects.select_related("party").order_by("-issue_date")[:2000]
        return invoices_xlsx_response(qs)


class InvoiceDetailView(FinancePortalMixin, TemplateView):
    template_name = "finance/invoice_detail.html"

    def get_invoice(self):
        return get_object_or_404(
            Invoice.objects.select_related("party", "lease").prefetch_related(
                "lines", "payments", "charges"
            ),
            code=self.kwargs["code"],
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        inv = self.get_invoice()
        pending = ApprovalRequest.objects.filter(
            workflow_code=WF_PAYMENT,
            status=ApprovalStatus.PENDING,
            payload__invoice_id=inv.pk,
        ).first()
        ctx["invoice"] = inv
        ctx["balance"] = invoice_balance(inv)
        ctx["vat_summary"] = invoice_vat_summary(inv)
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        ctx["can_approve"] = can_approve_payment(self.request.user)
        ctx["pending_payment"] = pending
        official_docs = []
        for doc in official_documents_for(inv).select_related("portal_shared_version"):
            doc.version_rows = list(doc.versions.order_by("-created_at", "-id"))
            official_docs.append(doc)
        ctx["official_documents"] = official_docs
        ctx["payment_evidence"] = inv.payment_evidence.select_related(
            "document", "payment", "uploaded_by"
        )
        ctx["open_evidence_count"] = inv.payment_evidence.filter(
            status__in=OPEN_EVIDENCE_STATUSES
        ).count()
        return ctx

    def post(self, request, *args, **kwargs):
        inv = self.get_invoice()
        action = request.POST.get("action")
        try:
            if action == "upload_official":
                upload = request.FILES.get("file")
                if not upload:
                    raise DomainError(_("Fayl seçin."))
                upload_official_invoice_document(
                    inv, upload, request.user, share=request.POST.get("share") == "1"
                )
                messages.success(request, _("Rəsmi faktura sənədi yükləndi."))
            elif action == "share_version":
                doc = get_object_or_404(Document, pk=request.POST.get("document_id"), invoice=inv)
                version = get_object_or_404(
                    DocumentVersion, pk=request.POST.get("version_id"), document=doc
                )
                share_invoice_document(doc, version, request.user)
                messages.success(
                    request,
                    _("Versiya %(v)s rezidentə paylaşıldı.") % {"v": version.version_label},
                )
            elif action == "confirm":
                if not can_mutate_finance(request.user):
                    raise DomainError(_("İcazə yoxdur."))
                confirm_invoice(inv, actor=request.user)
                messages.success(request, _("Faktura təsdiqləndi (ISSUED)."))
            elif action == "request_pay":
                if not can_mutate_finance(request.user):
                    raise DomainError(_("İcazə yoxdur."))
                if inv.status not in (InvoiceStatus.ISSUED, InvoiceStatus.OVERDUE):
                    raise DomainError(_("Yalnız təsdiqlənmiş faktura."))
                raw = request.POST.get("amount") or "0"
                amount = Decimal(raw)
                if amount <= 0:
                    raise DomainError(_("Məbləğ müsbət olmalıdır."))
                exists = ApprovalRequest.objects.filter(
                    workflow_code=WF_PAYMENT,
                    status=ApprovalStatus.PENDING,
                    payload__invoice_id=inv.pk,
                ).exists()
                if exists:
                    raise DomainError(_("Gözləyən ödəniş sorğusu artıq var."))
                ApprovalService.request(
                    workflow_code=WF_PAYMENT,
                    requested_by=request.user,
                    entity=inv,
                    payload={
                        "invoice_id": inv.pk,
                        "invoice_code": inv.code,
                        "amount": str(amount),
                        "method": request.POST.get("method") or "bank",
                        "reference": request.POST.get("reference") or "",
                    },
                )
                messages.success(request, _("Ödəniş rəhbərliyə göndərildi."))
            elif action == "approve_pay":
                if not can_approve_payment(request.user):
                    raise DomainError(_("Yalnız rəhbərlik təsdiq edə bilər."))
                req = get_object_or_404(
                    ApprovalRequest,
                    pk=request.POST.get("approval_id"),
                    workflow_code=WF_PAYMENT,
                    status=ApprovalStatus.PENDING,
                )
                payload = req.payload or {}
                if int(payload.get("invoice_id") or 0) != inv.pk:
                    raise DomainError(_("Approval bu fakturaya aid deyil."))
                ApprovalService.decide(req, approved=True, decided_by=request.user)
                req.refresh_from_db()
                record_payment(
                    invoice=inv,
                    amount=Decimal(payload.get("amount") or 0),
                    method=payload.get("method") or "bank",
                    reference=payload.get("reference") or "",
                    approval_request=req,
                )
                messages.success(request, _("Ödəniş təsdiqləndi və qeydə alındı."))
            elif action == "reject_pay":
                if not can_approve_payment(request.user):
                    raise DomainError(_("Yalnız rəhbərlik rədd edə bilər."))
                req = get_object_or_404(
                    ApprovalRequest,
                    pk=request.POST.get("approval_id"),
                    workflow_code=WF_PAYMENT,
                    status=ApprovalStatus.PENDING,
                )
                ApprovalService.decide(
                    req,
                    approved=False,
                    decided_by=request.user,
                    comment=request.POST.get("comment") or "",
                )
                messages.info(request, _("Ödəniş rədd edildi."))
            elif action == "void":
                if not can_mutate_finance(request.user):
                    raise DomainError(_("İcazə yoxdur."))
                void_invoice(inv, actor=request.user)
                messages.success(request, _("Faktura ləğv edildi."))
            elif action == "penalty":
                if not can_mutate_finance(request.user):
                    raise DomainError(_("İcazə yoxdur."))
                apply_penalty_charge(
                    inv,
                    amount=request.POST.get("penalty_amount") or 0,
                    description=request.POST.get("penalty_desc") or "",
                )
                messages.success(request, _("Cərimə charge yaradıldı."))
        except (DomainError, InvalidOperation, ValueError, ValidationError) as exc:
            messages.error(
                request,
                "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc),
            )
        return redirect("finance:invoice_detail", code=inv.code)


class PaymentsView(FinancePortalMixin, TemplateView):
    """Confirmed payments list, or pending approval inspect (?pending=1).

    Accountant may inspect pending requests; approve/reject remains Management-only
    (A.7) — typically via ERP. POST approve on this portal still gated by can_approve.
    """

    template_name = "finance/payments.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        pending_only = self.request.GET.get("pending") == "1"
        ctx["pending_only"] = pending_only
        ctx["pending"] = ApprovalRequest.objects.filter(
            workflow_code=WF_PAYMENT, status=ApprovalStatus.PENDING
        ).select_related("requested_by")[:50]
        ctx["payments"] = (
            Payment.objects.none()
            if pending_only
            else Payment.objects.select_related("invoice", "invoice__party")[:200]
        )
        ctx["can_approve"] = can_approve_payment(self.request.user)
        return ctx

    def post(self, request, *args, **kwargs):
        if not can_approve_payment(request.user):
            messages.error(request, _("Yalnız rəhbərlik təsdiq edə bilər."))
            return redirect("finance:payments")
        action = request.POST.get("action")
        req = get_object_or_404(
            ApprovalRequest,
            pk=request.POST.get("approval_id"),
            workflow_code=WF_PAYMENT,
            status=ApprovalStatus.PENDING,
        )
        try:
            if action == "approve_pay":
                ApprovalService.decide(req, approved=True, decided_by=request.user)
                req.refresh_from_db()
                payload = req.payload or {}
                inv = get_object_or_404(Invoice, pk=payload.get("invoice_id"))
                record_payment(
                    invoice=inv,
                    amount=Decimal(payload.get("amount") or 0),
                    method=payload.get("method") or "bank",
                    reference=payload.get("reference") or "",
                    approval_request=req,
                )
                messages.success(request, _("Ödəniş təsdiqləndi."))
            elif action == "reject_pay":
                ApprovalService.decide(
                    req, approved=False, decided_by=request.user, comment=request.POST.get("comment") or ""
                )
                messages.info(request, _("Ödəniş rədd edildi."))
        except (DomainError, InvalidOperation, ValueError) as exc:
            messages.error(request, str(exc))
        return redirect("finance:payments")


class PaymentEvidenceQueueView(FinancePortalMixin, TemplateView):
    """«Yoxlama gözləyən ödəniş sənədləri» — resident evidence awaiting Finance review.

    Evidence is only a claim. Finance records verified cash (or links an existing Payment);
    uploading never moves the invoice balance.
    """

    template_name = "finance/payment_evidence.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        status = (self.request.GET.get("status") or "").strip()
        qs = InvoicePaymentEvidence.objects.select_related(
            "invoice", "invoice__party", "company", "document", "payment", "uploaded_by"
        )
        valid = {code for code, _label in EvidenceStatus.choices}
        if status in valid:
            qs = qs.filter(status=status)
        elif status != "all":
            qs = qs.filter(status__in=OPEN_EVIDENCE_STATUSES)
            status = ""
        rows = []
        for ev in qs.order_by("created_at", "id")[:200]:
            ev.balance = invoice_balance(ev.invoice)
            ev.invoice_payments = list(ev.invoice.payments.all())
            rows.append(ev)
        ctx.update(
            {
                "evidence_rows": rows,
                "status_filter": status,
                "statuses": EvidenceStatus.choices,
                "can_mutate": can_mutate_finance(self.request.user),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        evidence = get_object_or_404(InvoicePaymentEvidence, pk=request.POST.get("evidence_id"))
        try:
            if action == "link_payment":
                payment = get_object_or_404(
                    Payment, pk=request.POST.get("payment_id"), invoice_id=evidence.invoice_id
                )
                link_evidence_to_payment(evidence, payment, request.user)
                messages.success(request, _("Sübut mövcud ödənişə bağlandı."))
            elif action == "record_payment":
                payment = record_incoming_payment_verified(
                    invoice=evidence.invoice,
                    amount=Decimal(request.POST.get("amount") or "0"),
                    actor=request.user,
                    method=request.POST.get("method") or "bank",
                    reference=request.POST.get("reference") or "",
                    evidence=evidence,
                )
                messages.success(
                    request,
                    _("Ödəniş təsdiqləndi və qeydə alındı: %(amount)s") % {"amount": payment.amount},
                )
            elif action == "clarify":
                set_evidence_status(
                    evidence,
                    EvidenceStatus.NEEDS_CLARIFICATION,
                    request.user,
                    note=request.POST.get("note") or "",
                )
                messages.info(request, _("Dəqiqləşdirmə tələb olundu."))
            elif action == "cancel":
                set_evidence_status(
                    evidence,
                    EvidenceStatus.CANCELLED,
                    request.user,
                    note=request.POST.get("note") or "",
                )
                messages.info(request, _("Sübut ləğv edildi."))
            else:
                messages.error(request, _("Naməlum əməliyyat."))
        except (DomainError, InvalidOperation, ValueError, ValidationError) as exc:
            messages.error(
                request,
                "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc),
            )
        return redirect("finance:payment_evidence")


class FinanceDocumentDownloadView(FinancePortalMixin, View):
    """ACL-gated download for Finance (accountants have no ERP shell access)."""

    def get(self, request, pk):
        from django.core.exceptions import PermissionDenied
        from django.http import FileResponse, Http404

        from apps.documents.access import user_can_download_document

        # Finance shell serves only invoice-bound documents (official invoice / payment evidence).
        document = get_object_or_404(Document, pk=pk, invoice__isnull=False)
        if not user_can_download_document(request.user, document):
            raise PermissionDenied(_("Bu sənədin məxfilik səviyyəsinə görə endirmə icazəniz yoxdur."))
        file_field = document.file
        version_id = request.GET.get("version")
        if version_id:
            version = get_object_or_404(DocumentVersion, pk=version_id, document=document)
            file_field = version.file or document.file
        if not file_field:
            raise Http404()
        try:
            handle = file_field.open("rb")
        except Exception as exc:  # noqa: BLE001
            raise Http404() from exc
        filename = (getattr(file_field, "name", "") or "document.bin").rsplit("/", 1)[-1]
        return FileResponse(handle, as_attachment=False, filename=filename)


class AgingView(FinancePortalMixin, TemplateView):
    template_name = "finance/aging.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        buckets = ar_aging_buckets()
        ctx["buckets"] = buckets
        ctx["totals"] = {
            k: sum((r["balance"] for r in rows), Decimal("0")) for k, rows in buckets.items()
        }
        return ctx


class AgingExportView(FinancePortalMixin, View):
    def get(self, request, *args, **kwargs):
        return aging_xlsx_response(ar_aging_buckets())


class AccountsView(FinancePortalMixin, TemplateView):
    """Vahid Hesablar — CoA hierarchy + 214/217 subhesab idarəetməsi."""

    template_name = "finance/accounts.html"

    def get_context_data(self, **kwargs):
        from apps.finance.coa_tree import build_account_tree
        from apps.finance.subaccounts import ALLOWED_PARENTS, EXAMPLE_SUBACCOUNTS

        seed_minimal_coa()
        ctx = super().get_context_data(**kwargs)
        parents = list(Account.objects.filter(code__in=ALLOWED_PARENTS.keys()).order_by("code"))
        ctx["rows"] = build_account_tree(include_inactive=True)
        ctx["parents"] = parents
        ctx["parents_missing"] = [
            code for code in ALLOWED_PARENTS if not any(p.code == code for p in parents)
        ]
        ctx["examples"] = EXAMPLE_SUBACCOUNTS
        ctx["allowed_parents"] = ALLOWED_PARENTS
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        ctx["AccountLifecycle"] = AccountLifecycle
        ctx["preselect_parent"] = (self.request.GET.get("parent") or "").strip()
        return ctx

    def post(self, request, *args, **kwargs):
        from apps.finance.subaccounts import (
            SubaccountService,
            ensure_ar_parent_accounts,
        )

        if not can_mutate_finance(request.user):
            messages.error(request, _("İcazə yoxdur."))
            return redirect("finance:accounts")
        action = (request.POST.get("action") or "").strip()
        try:
            if action == "import_coa":
                upload = request.FILES.get("coa_file")
                if not upload:
                    messages.error(request, _("Fayl seçin (xlsx)."))
                    return redirect("finance:accounts")
                stats = import_coa_from_xlsx(upload.read())
                messages.success(request, _("CoA import: %(stats)s") % {"stats": stats})
            elif action == "ensure_parents":
                result = ensure_ar_parent_accounts(actor=request.user)
                if result["created"]:
                    messages.success(
                        request,
                        _("Valideyn hesablar yaradıldı: %(c)s")
                        % {"c": ", ".join(result["created"])},
                    )
                else:
                    messages.info(request, _("Valideyn hesablar artıq mövcuddur."))
                for conflict in result.get("conflicts") or []:
                    messages.warning(
                        request,
                        _(
                            "Konflikt: %(code)s mövcud ad «%(actual)s» "
                            "(gözlənilən «%(expected)s») — toxunulmayıb."
                        )
                        % {
                            "code": conflict["code"],
                            "actual": conflict["actual_name"],
                            "expected": conflict["expected_name"],
                        },
                    )
            elif action == "create_draft":
                SubaccountService.create_draft(
                    parent_code=request.POST.get("parent_code") or "",
                    code=request.POST.get("code") or "",
                    name=request.POST.get("name") or "",
                    actor=request.user,
                )
                messages.success(request, _("Draft subhesab yaradıldı."))
            elif action == "activate":
                acct = get_object_or_404(Account, pk=request.POST.get("account_id"))
                SubaccountService.activate(acct, actor=request.user)
                messages.success(
                    request, _("Subhesab aktivləşdirildi: %(c)s") % {"c": acct.code}
                )
            elif action == "request_renumber":
                acct = get_object_or_404(Account, pk=request.POST.get("account_id"))
                SubaccountService.request_renumber(
                    acct,
                    proposed_code=request.POST.get("proposed_code") or "",
                    proposed_name=request.POST.get("proposed_name") or "",
                    actor=request.user,
                )
                messages.success(
                    request,
                    _("Kod dəyişikliyi Management təsdiqinə göndərildi."),
                )
            else:
                # Legacy CoA form without action field
                upload = request.FILES.get("coa_file")
                if upload:
                    stats = import_coa_from_xlsx(upload.read())
                    messages.success(
                        request, _("CoA import: %(stats)s") % {"stats": stats}
                    )
                else:
                    messages.error(request, _("Naməlum əməliyyat."))
        except DomainError as exc:
            messages.error(request, str(exc))
        except ValidationError as exc:
            messages.error(
                request,
                "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
            )
        except Exception as exc:  # noqa: BLE001
            messages.error(request, str(exc))
        return redirect("finance:accounts")


class JournalsView(FinancePortalMixin, TemplateView):
    template_name = "finance/journals.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = timezone.localdate()
        qs = JournalEntry.objects.prefetch_related("lines__account").order_by(
            "-entry_date", "-id"
        )
        posted_filter = self.request.GET.get("posted", "")
        source_filter = (self.request.GET.get("source") or "").strip()
        if posted_filter == "0":
            qs = qs.filter(posted=False)
        elif posted_filter == "1":
            qs = qs.filter(posted=True)
        if source_filter:
            qs = qs.filter(source=source_filter)
        ctx["entries"] = qs[:100]
        ctx["posted_filter"] = posted_filter
        ctx["source_filter"] = source_filter
        ctx["unposted_count"] = JournalEntry.objects.filter(posted=False).count()
        ctx["unposted_today"] = JournalEntry.objects.filter(
            posted=False, entry_date=today
        ).count()
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        return ctx

    def post(self, request, *args, **kwargs):
        if not can_mutate_finance(request.user):
            messages.error(request, _("İcazə yoxdur."))
            return redirect("finance:journals")
        if request.POST.get("action") == "post_gl":
            entry = get_object_or_404(JournalEntry, pk=request.POST.get("entry_id"))
            try:
                AccountingService.post_to_gl(entry, actor=request.user)
                messages.success(request, _("Baş kitaba yazıldı: %(code)s") % {"code": entry.code})
            except DomainError as exc:
                messages.error(request, str(exc))
            return redirect("finance:journal_detail", code=entry.code)
        return redirect("finance:journals")


class JournalDetailView(FinancePortalMixin, TemplateView):
    """Inspect JE lines, period, and durable billing source link."""

    template_name = "finance/journal_detail.html"

    def get_entry(self):
        return get_object_or_404(
            JournalEntry.objects.prefetch_related("lines__account"),
            code=self.kwargs["code"],
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        entry = self.get_entry()
        period = ensure_period(entry.entry_date.year, entry.entry_date.month)
        source_invoice = None
        source_payment = None
        source_supplier_invoice = None
        ref = entry.source_ref or ""
        if entry.source == "billing.invoice" and ref.startswith("invoice:"):
            try:
                source_invoice = Invoice.objects.select_related("party").get(
                    pk=int(ref.split(":", 1)[1])
                )
            except (Invoice.DoesNotExist, ValueError, TypeError):
                source_invoice = None
        elif entry.source == "billing.payment" and ref.startswith("payment:"):
            try:
                source_payment = Payment.objects.select_related(
                    "invoice", "invoice__party", "party"
                ).get(pk=int(ref.split(":", 1)[1]))
            except (Payment.DoesNotExist, ValueError, TypeError):
                source_payment = None
        elif entry.source == "billing.supplier_invoice" and ref.startswith(
            "supplier_invoice:"
        ):
            try:
                source_supplier_invoice = SupplierInvoice.objects.select_related(
                    "supplier_party"
                ).get(pk=int(ref.split(":", 1)[1]))
            except (SupplierInvoice.DoesNotExist, ValueError, TypeError):
                source_supplier_invoice = None
        elif entry.source == "billing.supplier_payment" and ref.startswith(
            "supplier_payment:"
        ):
            try:
                sp = SupplierPayment.objects.select_related(
                    "supplier_invoice", "supplier_invoice__supplier_party"
                ).get(pk=int(ref.split(":", 1)[1]))
                source_supplier_invoice = sp.supplier_invoice
            except (SupplierPayment.DoesNotExist, ValueError, TypeError):
                source_supplier_invoice = None
        lines = list(entry.lines.all())
        total_d = sum((ln.debit or Decimal("0") for ln in lines), Decimal("0"))
        total_c = sum((ln.credit or Decimal("0") for ln in lines), Decimal("0"))
        # Historical JE view: code as of entry date (survives renumber)
        line_rows = [
            {
                "line": ln,
                "display_code": account_code_as_of(ln.account, entry.entry_date),
                "account_name": ln.account.name,
            }
            for ln in lines
        ]
        ctx.update(
            {
                "entry": entry,
                "period": period,
                "source_invoice": source_invoice,
                "source_payment": source_payment,
                "source_supplier_invoice": source_supplier_invoice,
                "line_rows": line_rows,
                "total_debit": total_d,
                "total_credit": total_c,
                "can_mutate": can_mutate_finance(self.request.user),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        entry = self.get_entry()
        if not can_mutate_finance(request.user):
            messages.error(request, _("İcazə yoxdur."))
            return redirect("finance:journal_detail", code=entry.code)
        if request.POST.get("action") == "post_gl":
            try:
                AccountingService.post_to_gl(entry, actor=request.user)
                messages.success(request, _("Baş kitaba yazıldı: %(code)s") % {"code": entry.code})
            except DomainError as exc:
                messages.error(request, str(exc))
        return redirect("finance:journal_detail", code=entry.code)


class JournalCreateView(FinancePortalMixin, TemplateView):
    template_name = "finance/journal_form.html"

    def get_context_data(self, **kwargs):
        seed_minimal_coa()
        ctx = super().get_context_data(**kwargs)
        ctx["accounts"] = Account.objects.filter(is_active=True)
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        return ctx

    def post(self, request, *args, **kwargs):
        if not can_mutate_finance(request.user):
            messages.error(request, _("İcazə yoxdur."))
            return redirect("finance:journals")
        memo = request.POST.get("memo") or ""
        codes = request.POST.getlist("account_code")
        debits = request.POST.getlist("debit")
        credits = request.POST.getlist("credit")
        lines = []
        for i, code in enumerate(codes):
            if not code:
                continue
            try:
                d = Decimal(debits[i] or 0)
                c = Decimal(credits[i] or 0)
            except (InvalidOperation, IndexError):
                continue
            if d == 0 and c == 0:
                continue
            lines.append({"account_code": code, "debit": d, "credit": c})
        try:
            # Manual JE still draft until post_to_gl
            entry = AccountingService.post_journal(
                lines=lines, memo=memo, source="manual", actor=request.user, posted=False
            )
            messages.success(request, _("Jurnal (draft): %(code)s") % {"code": entry.code})
            return redirect("finance:journals")
        except DomainError as exc:
            messages.error(request, str(exc))
            return redirect("finance:journal_create")


class TrialBalanceView(FinancePortalMixin, TemplateView):
    template_name = "finance/trial_balance.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = timezone.localdate()
        as_of = None
        try:
            year = int(self.request.GET.get("year") or today.year)
            month = int(self.request.GET.get("month") or 0)
            raw_as_of = (self.request.GET.get("as_of") or "").strip()
            if raw_as_of:
                as_of = date.fromisoformat(raw_as_of)
        except ValueError:
            year, month, as_of = today.year, 0, None
        rows = trial_balance(year=year, month=month or None, as_of=as_of)
        ctx["rows"] = rows
        ctx["year"] = year
        ctx["month"] = month
        ctx["as_of"] = as_of.isoformat() if as_of else ""
        ctx["total_debit"] = sum((r["debit"] for r in rows), Decimal("0"))
        ctx["total_credit"] = sum((r["credit"] for r in rows), Decimal("0"))
        ctx["total_opening"] = sum((r.get("opening_balance") or 0 for r in rows), Decimal("0"))
        ctx["total_closing"] = sum((r.get("closing_balance") or r["balance"] for r in rows), Decimal("0"))
        return ctx


class TrialBalanceExportView(FinancePortalMixin, View):
    def get(self, request, *args, **kwargs):
        today = timezone.localdate()
        as_of = None
        try:
            year = int(request.GET.get("year") or today.year)
            month = int(request.GET.get("month") or 0)
            raw_as_of = (request.GET.get("as_of") or "").strip()
            if raw_as_of:
                as_of = date.fromisoformat(raw_as_of)
        except ValueError:
            year, month, as_of = today.year, 0, None
        return trial_balance_xlsx_response(
            trial_balance(year=year, month=month or None, as_of=as_of)
        )


class PeriodsView(FinancePortalMixin, TemplateView):
    template_name = "finance/periods.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = timezone.localdate()
        for offset in range(0, 6):
            y, m = today.year, today.month - offset
            while m <= 0:
                m += 12
                y -= 1
            AccountingPeriod.objects.get_or_create(year=y, month=m)
        ctx["periods"] = AccountingPeriod.objects.all()[:24]
        ctx["can_close"] = can_close_period(self.request.user)
        ctx["can_reopen"] = can_reopen_period(self.request.user)
        return ctx

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        try:
            year = int(request.POST.get("year"))
            month = int(request.POST.get("month"))
        except (TypeError, ValueError):
            messages.error(request, _("Yanlış dövr."))
            return redirect("finance:periods")
        try:
            if action == "close":
                if not can_close_period(request.user):
                    raise DomainError(_("İcazə yoxdur."))
                AccountingService.close_period(year=year, month=month, actor=request.user)
                messages.success(request, _("Dövr bağlandı."))
            elif action == "reopen":
                if not can_reopen_period(request.user):
                    raise DomainError(_("İcazə yoxdur."))
                AccountingService.reopen_period(year=year, month=month, actor=request.user)
                messages.success(request, _("Dövr yenidən açıldı."))
        except DomainError as exc:
            messages.error(request, str(exc))
        return redirect("finance:periods")


class BuildingEquipmentListView(FinancePortalMixin, ErpBuildingEquipmentListView):
    """Avadanlıq — maliyyə shell (ERP chrome dəyişməsin)."""

    template_name = "finance/building_assets.html"
    list_url_name = "finance:building_equipment"


class BuildingInventoryListView(FinancePortalMixin, ErpBuildingInventoryListView):
    """İnventar — maliyyə shell."""

    template_name = "finance/building_assets.html"
    list_url_name = "finance:building_inventory"


class PayablesView(FinancePortalMixin, TemplateView):
    """Supplier invoices + AP payment queues (pending / settle / unposted / posted)."""

    template_name = "finance/payables.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        status = self.request.GET.get("status", "")
        queue = (self.request.GET.get("queue") or "").strip()
        qs = SupplierInvoice.objects.select_related("supplier_party", "journal_entry").order_by(
            "-invoice_date", "-id"
        )
        if status:
            qs = qs.filter(status=status)

        payment_rows = None
        if queue in ("pending_approval", "awaiting_settle"):
            ids = supplier_payment_queue_invoice_ids(queue=queue)
            qs = qs.filter(pk__in=ids) if ids else qs.none()
        elif queue == "unposted_settle":
            payment_rows = (
                SupplierPayment.objects.filter(journal_entry__posted=False)
                .select_related(
                    "supplier_invoice",
                    "supplier_invoice__supplier_party",
                    "journal_entry",
                )
                .order_by("-paid_at", "-id")[:200]
            )
            qs = SupplierInvoice.objects.none()
        elif queue == "posted_settle":
            payment_rows = (
                SupplierPayment.objects.filter(journal_entry__posted=True)
                .select_related(
                    "supplier_invoice",
                    "supplier_invoice__supplier_party",
                    "journal_entry",
                )
                .order_by("-paid_at", "-id")[:200]
            )
            qs = SupplierInvoice.objects.none()

        pending_n = ApprovalRequest.objects.filter(
            workflow_code=WF_SUPPLIER_PAYMENT, status=ApprovalStatus.PENDING
        ).count()
        awaiting_n = len(supplier_payment_queue_invoice_ids(queue="awaiting_settle"))
        unposted_n = SupplierPayment.objects.filter(journal_entry__posted=False).count()
        posted_n = SupplierPayment.objects.filter(journal_entry__posted=True).count()

        ctx["invoices"] = qs[:200]
        ctx["payment_rows"] = payment_rows
        ctx["status_filter"] = status
        ctx["queue_filter"] = queue
        ctx["statuses"] = SupplierInvoiceStatus.choices
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        ctx["queue_counts"] = {
            "pending_approval": pending_n,
            "awaiting_settle": awaiting_n,
            "unposted_settle": unposted_n,
            "posted_settle": posted_n,
        }
        return ctx


class PayableCreateView(FinancePortalMixin, TemplateView):
    template_name = "finance/payable_form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        from django.db.models import Q

        ctx["suppliers"] = (
            Party.objects.filter(
                Q(status=PartyStatus.ACTIVE)
                | Q(purchase_orders__lines__received_qty__gt=0)
            )
            .distinct()
            .order_by("legal_name")[:500]
        )
        po_lines = POLine.objects.select_related("po", "po__supplier_party").filter(
            received_qty__gt=0
        )
        # Context from "Təsdiqlənmiş alışlar": keep the exact supplier + PO.
        supplier_raw = (self.request.GET.get("supplier_party") or "").strip()
        po_code = (self.request.GET.get("po") or "").strip()
        preselect_supplier = int(supplier_raw) if supplier_raw.isdigit() else None
        if preselect_supplier:
            po_lines = po_lines.filter(po__supplier_party_id=preselect_supplier)
        if po_code:
            po_lines = po_lines.filter(po__code=po_code)
        ctx["po_lines"] = po_lines.order_by("-po_id", "id")[:300]
        ctx["preselect_supplier"] = preselect_supplier
        ctx["preselect_po"] = po_code
        from_code = (self.request.GET.get("from") or "").strip()
        ctx["from_purchase"] = from_code if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", from_code) else ""
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        ctx["contracts"] = SupplierContract.objects.order_by("supplier_party__legal_name", "code")[
            :500
        ]
        return ctx

    def post(self, request, *args, **kwargs):
        if not can_mutate_finance(request.user):
            messages.error(request, _("İcazə yoxdur."))
            return redirect("finance:payables")
        try:
            party = get_object_or_404(Party, pk=request.POST.get("supplier_party"))
            selected = {str(x) for x in request.POST.getlist("selected_po_line")}
            all_ids = request.POST.getlist("row_po_line_id")
            qtys = request.POST.getlist("qty_invoiced")
            prices = request.POST.getlist("unit_price")
            lines = []
            for i, plid in enumerate(all_ids):
                if not plid or str(plid) not in selected:
                    continue
                po_line = POLine.objects.select_related("po").get(pk=plid)
                qty = Decimal(qtys[i] or 0)
                price = Decimal(prices[i] or po_line.unit_price or 0)
                if qty <= 0:
                    continue
                lines.append(
                    {
                        "po_line": po_line,
                        "qty_invoiced": qty,
                        "unit_price": price,
                        "description": po_line.description,
                    }
                )
            raw_date = (request.POST.get("invoice_date") or "").strip()
            inv_date = timezone.localdate()
            if raw_date:
                inv_date = date.fromisoformat(raw_date)
            qaima_fields = _qaima_fields_from_post(request.POST)
            notes = (request.POST.get("notes") or "").strip() or qaima_fields.get(
                "main_note"
            ) or ""
            contract = None
            cid = (request.POST.get("contract_id") or "").strip()
            if cid.isdigit():
                contract = SupplierContract.objects.filter(
                    pk=int(cid), supplier_party=party
                ).first()
            inv = SupplierInvoiceService.create_draft(
                supplier_party=party,
                supplier_invoice_no=request.POST.get("supplier_invoice_no") or "",
                invoice_date=inv_date,
                currency=request.POST.get("currency") or "AZN",
                notes=notes,
                lines=lines,
                actor=request.user,
                qaima_fields=qaima_fields,
                contract=contract,
            )
            messages.success(request, _("Podratçı fakturası yaradıldı: %(code)s") % {"code": inv.code})
            return redirect("finance:payable_detail", code=inv.code)
        except (DomainError, InvalidOperation, ValueError, POLine.DoesNotExist) as exc:
            messages.error(request, str(exc))
            return redirect("finance:payable_create")


class PayableDetailView(FinancePortalMixin, TemplateView):
    template_name = "finance/payable_detail.html"

    def get_invoice(self):
        return get_object_or_404(
            SupplierInvoice.objects.select_related(
                "supplier_party", "journal_entry"
            ).prefetch_related("lines__po_line__po"),
            code=self.kwargs["code"],
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        inv = self.get_invoice()
        line_rows = []
        for ln in inv.lines.all():
            snap = line_match_snapshot(ln)
            line_rows.append({"line": ln, **snap})
        block = None
        if inv.status == SupplierInvoiceStatus.MATCHED:
            block = SupplierInvoiceService.recognition_block_reason(inv)
        pending_pay = ApprovalRequest.objects.filter(
            workflow_code=WF_SUPPLIER_PAYMENT,
            status=ApprovalStatus.PENDING,
            payload__supplier_invoice_id=inv.pk,
        ).first()
        approved_awaiting = [
            req
            for req in ApprovalRequest.objects.filter(
                workflow_code=WF_SUPPLIER_PAYMENT,
                status=ApprovalStatus.APPROVED,
                payload__supplier_invoice_id=inv.pk,
            ).order_by("pk")
            if not (req.payload or {}).get("supplier_payment_id")
        ]
        ctx.update(
            {
                "invoice": inv,
                "line_rows": line_rows,
                "can_mutate": can_mutate_finance(self.request.user),
                "can_edit_qaima": SupplierInvoiceService.can_edit_qaima_source(inv),
                "recognition_block": block,
                "gross": supplier_invoice_gross(inv),
                "payable_balance": payable_balance(inv),
                "posted_ap_balance": posted_ap_balance(inv),
                "recon": payable_recon_snapshot(inv),
                "source_discrepancy": source_vs_ap_discrepancy(inv),
                "authorizable_amount": authorizable_payable_amount(inv),
                "open_auth_amount": open_payment_authorization_amount(inv),
                "supplier_payments": inv.payments.select_related("journal_entry").all(),
                "pending_supplier_payment": pending_pay,
                "approved_awaiting_settle": approved_awaiting,
                "commitment_pay_headroom": SupplierInvoiceService.commitment_payment_headroom(
                    inv
                ),
                "linked_purchases": purchases_for_invoice(inv),
                "contracts": SupplierContract.objects.filter(
                    supplier_party_id=inv.supplier_party_id
                ).order_by("code"),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        inv = self.get_invoice()
        if not can_mutate_finance(request.user):
            messages.error(request, _("İcazə yoxdur."))
            return redirect("finance:payable_detail", code=inv.code)
        action = request.POST.get("action")
        try:
            if action == "save_qaima_source":
                qaima_fields = _qaima_fields_from_post(request.POST)
                cid = (request.POST.get("contract_id") or "").strip()
                clear_contract = cid == ""
                contract = None
                if cid.isdigit():
                    contract = SupplierContract.objects.filter(
                        pk=int(cid), supplier_party_id=inv.supplier_party_id
                    ).first()
                    clear_contract = False
                SupplierInvoiceService.update_qaima_source(
                    inv,
                    actor=request.user,
                    contract=contract,
                    clear_contract=clear_contract,
                    qaima_fields=qaima_fields,
                )
                messages.success(request, _("Qaimə mənbə məlumatları yadda saxlandı."))
            elif action == "validate":
                out = SupplierInvoiceService.validate_and_match_or_hold(inv, actor=request.user)
                if out.status == SupplierInvoiceStatus.HOLD:
                    messages.warning(request, out.hold_reason or _("HOLD."))
                else:
                    messages.success(request, _("MATCHED — miqdar rezerv olundu."))
            elif action == "revalidate":
                out = SupplierInvoiceService.revalidate_hold(inv, actor=request.user)
                if out.status == SupplierInvoiceStatus.HOLD:
                    messages.warning(request, out.hold_reason or _("Hələ HOLD."))
                else:
                    messages.success(request, _("Yenidən yoxlama: MATCHED."))
            elif action == "recognize":
                out = SupplierInvoiceService.recognize_payable(inv, actor=request.user)
                messages.success(
                    request,
                    _("AP tanındı (unposted JE): %(code)s")
                    % {"code": out.journal_entry.code if out.journal_entry_id else "—"},
                )
            elif action == "request_pay":
                SupplierInvoiceService.request_supplier_payment(
                    inv,
                    amount=request.POST.get("amount") or 0,
                    actor=request.user,
                    method=request.POST.get("method") or "bank",
                    reference=request.POST.get("reference") or "",
                )
                messages.success(request, _("Podratçı ödəniş sorğusu rəhbərliyə göndərildi."))
            elif action == "settle_under_commitment":
                raw_date = (request.POST.get("paid_at") or "").strip()
                paid_at = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
                pay = SupplierInvoiceService.settle_under_commitment(
                    inv,
                    amount=request.POST.get("amount") or 0,
                    actor=request.user,
                    method=request.POST.get("method") or "bank",
                    reference=request.POST.get("reference") or "",
                    paid_at=paid_at,
                )
                messages.success(
                    request,
                    _(
                        "Öhdəlik üzrə ödəniş qeydə alındı: %(amt)s · ref %(ref)s · JE %(je)s."
                    )
                    % {
                        "amt": pay.amount,
                        "ref": pay.reference or "—",
                        "je": pay.journal_entry.code if pay.journal_entry_id else "—",
                    },
                )
            elif action == "settle_pay":
                req = get_object_or_404(
                    ApprovalRequest,
                    pk=request.POST.get("approval_id"),
                    workflow_code=WF_SUPPLIER_PAYMENT,
                    status=ApprovalStatus.APPROVED,
                )
                raw_date = (request.POST.get("paid_at") or "").strip()
                paid_at = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
                pay = SupplierInvoiceService.record_supplier_payment(
                    invoice=inv,
                    amount=request.POST.get("amount") or (req.payload or {}).get("amount") or 0,
                    approval_request=req,
                    method=request.POST.get("method") or (req.payload or {}).get("method") or "bank",
                    reference=request.POST.get("reference") or "",
                    paid_at=paid_at,
                )
                messages.success(
                    request,
                    _(
                        "Settlement qeydə alındı: %(amt)s · ref %(ref)s · JE %(je)s (unposted)."
                    )
                    % {
                        "amt": pay.amount,
                        "ref": pay.reference or "—",
                        "je": pay.journal_entry.code if pay.journal_entry_id else "—",
                    },
                )
            elif action == "cancel_pay_auth":
                req = get_object_or_404(
                    ApprovalRequest,
                    pk=request.POST.get("approval_id"),
                    workflow_code=WF_SUPPLIER_PAYMENT,
                )
                SupplierInvoiceService.cancel_payment_authorization(
                    req,
                    actor=request.user,
                    reason=request.POST.get("reason") or "",
                )
                messages.info(request, _("Ödəniş icazəsi ləğv edildi — rezerv buraxıldı."))
            elif action == "void":
                SupplierInvoiceService.void_supplier_invoice(inv, actor=request.user)
                messages.success(request, _("Void — rezerv buraxıldı (uyğun olduqda)."))
            else:
                messages.error(request, _("Naməlum əməliyyat."))
        except (DomainError, ValueError) as exc:
            messages.error(request, str(exc))
        return redirect("finance:payable_detail", code=inv.code)


class ApprovedPurchasesView(FinancePortalMixin, TemplateView):
    """Təsdiqlənmiş alışlar — open work by default; completed purchases searchable."""

    template_name = "finance/approved_purchases.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        status = normalize_status(self.request.GET.get("status"))
        focus = normalize_focus(self.request.GET.get("focus"))
        q = (self.request.GET.get("q") or "").strip()
        purchases = build_purchases()
        ctx.update(
            {
                "purchases": filter_purchases(
                    purchases, status=status, q=q, focus=focus
                ),
                "status_filter": status,
                "focus_filter": focus,
                "q": q,
                "counts": queue_counts(purchases),
                "STATUS_OPEN": STATUS_OPEN,
                "STATUS_DONE": STATUS_DONE,
                "STATUS_ALL": STATUS_ALL,
                "FOCUS_INVOICE": FOCUS_INVOICE,
                "FOCUS_RECEIPT": FOCUS_RECEIPT,
                "can_mutate": can_mutate_finance(self.request.user),
            }
        )
        return ctx


class ApprovedPurchaseDetailView(FinancePortalMixin, TemplateView):
    template_name = "finance/approved_purchase_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        purchase = get_purchase(self.kwargs["code"])
        if purchase is None:
            raise Http404
        ctx["purchase"] = purchase
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        return ctx


class FinanceNotificationsView(FinancePortalMixin, TemplateView):
    """Accountant in-app notifications. Opening the page does not mark anything read."""

    template_name = "finance/notifications.html"

    def get_context_data(self, **kwargs):
        from apps.comms.links import user_notifications

        ctx = super().get_context_data(**kwargs)
        # Targets are resolved in the Finance namespace only — a notification without
        # a Finance-local page is shown unlinked instead of opening /erp/.
        notes = user_notifications(self.request.user, namespace="finance", limit=200)
        ctx["notifications"] = notes
        return ctx

    def post(self, request, *args, **kwargs):
        from apps.comms.models import Notification

        qs = Notification.objects.filter(user=request.user, is_read=False)
        if request.POST.get("action") == "mark_read":
            note_id = (request.POST.get("id") or "").strip()
            if note_id.isdigit():
                qs = qs.filter(pk=int(note_id))
            elif request.POST.get("all") != "1":
                qs = qs.none()
            qs.update(is_read=True)
        return redirect("finance:notifications")


class ResidentsView(FinancePortalMixin, TemplateView):
    """Read-only resident companies + lease terms for the accountant."""

    template_name = "finance/residents.html"

    def get_context_data(self, **kwargs):
        from apps.finance.residents import build_resident_rows, resident_company_queryset

        ctx = super().get_context_data(**kwargs)
        q = (self.request.GET.get("q") or "").strip()
        former = self.request.GET.get("scope") == "former"
        rows, matched = build_resident_rows(q=q, former=former)
        ctx.update(
            {
                "q": q,
                "rows": rows,
                "former": former,
                "resident_count": matched,
                "resident_total": resident_company_queryset(former=former).count(),
                "former_total": resident_company_queryset(former=True).count(),
            }
        )
        return ctx


class ResidentDetailView(FinancePortalMixin, TemplateView):
    """Company card — leases + one-time rent AR subaccount assignment."""

    template_name = "finance/resident_detail.html"

    def get_company(self):
        from apps.residents.models import ResidentCompany

        return get_object_or_404(
            ResidentCompany.objects.select_related(
                "party", "rent_ar_account", "rent_ar_account__parent"
            ),
            slug=self.kwargs["slug"],
            is_internal=False,
        )

    def get_context_data(self, **kwargs):
        from apps.finance.rent_ar import eligible_rent_ar_accounts
        from apps.finance.residents import build_resident_row

        ctx = super().get_context_data(**kwargs)
        company = self.get_company()
        ctx["row"] = build_resident_row(company)
        ctx["company"] = company
        ctx["rent_ar_choices"] = eligible_rent_ar_accounts()
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        return ctx

    def post(self, request, *args, **kwargs):
        from apps.finance.rent_ar import RentArAssignmentService

        company = self.get_company()
        if not can_mutate_finance(request.user):
            messages.error(request, _("Yalnız mühasib icarə subhesabı təyin edə bilər."))
            return redirect("finance:resident_detail", slug=company.slug)
        if request.POST.get("action") != "assign_rent_ar":
            messages.error(request, _("Naməlum əməliyyat."))
            return redirect("finance:resident_detail", slug=company.slug)
        try:
            acct = get_object_or_404(Account, pk=request.POST.get("account_id"))
            RentArAssignmentService.assign(company, account=acct, actor=request.user)
            messages.success(
                request,
                _("İcarə subhesabı saxlanıldı: %(c)s") % {"c": acct.code},
            )
        except DomainError as exc:
            messages.error(request, str(exc))
        return redirect("finance:resident_detail", slug=company.slug)


class CreditorsView(FinancePortalMixin, TemplateView):
    """Kreditorlar register — Faktiki / Rəsmi + reporting period."""

    template_name = "finance/creditors.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        view = (self.request.GET.get("view") or "faktiki").strip().lower()
        if view not in ("faktiki", "resmi"):
            view = "faktiki"
        period = (self.request.GET.get("period") or "").strip()
        data = build_creditor_register(period=period or None, view=view)
        ctx.update(data)
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        return ctx


class CreditorDetailView(FinancePortalMixin, TemplateView):
    """Qaimələr for one creditor — preserves filter and period."""

    template_name = "finance/creditor_qaimeler.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        party = get_object_or_404(Party, pk=self.kwargs["party_id"])
        view = (self.request.GET.get("view") or "faktiki").strip().lower()
        if view not in ("faktiki", "resmi"):
            view = "faktiki"
        period = (self.request.GET.get("period") or "").strip()
        data = build_creditor_detail(party, period=period or None, view=view)
        ctx.update(data)
        ctx["party"] = party
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        return ctx


class CreditorOfficialConfirmView(FinancePortalMixin, View):
    """POST-only rəsmi confirmation — accountant mutate ACL + CSRF."""

    def post(self, request, *args, **kwargs):
        from apps.billing.models import SupplierInvoice

        inv = get_object_or_404(SupplierInvoice, code=self.kwargs["code"])
        next_url = (
            request.POST.get("next")
            or request.GET.get("next")
            or reverse("finance:creditor_detail", kwargs={"party_id": inv.supplier_party_id})
        )
        if not can_mutate_finance(request.user):
            messages.error(request, _("Rəsmi təsdiq yalnız mühasib tərəfindən edilə bilər."))
            return redirect(next_url)
        try:
            _inv, created = confirm_official(inv, actor=request.user)
            if created:
                messages.success(request, _("Qaimə rəsmi kimi təsdiqləndi."))
            else:
                messages.info(request, _("Qaimə artıq rəsmi təsdiqlənib."))
        except DomainError as exc:
            messages.error(request, str(exc))
        return redirect(next_url)

    def get(self, request, *args, **kwargs):
        return redirect("finance:creditors")


class DebtorsView(FinancePortalMixin, TemplateView):
    """Debitorlar — aylıq icarədar reyestrı (İcarə = RENT only)."""

    template_name = "finance/debtors.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        period = (self.request.GET.get("period") or "").strip()
        data = build_debtors_register(period=period or None)
        ctx.update(data)
        ctx["can_mutate"] = can_mutate_finance(self.request.user)
        return ctx


class SubaccountsView(FinancePortalMixin, View):
    """Legacy URL — redirect to unified Hesablar page."""

    def get(self, request, *args, **kwargs):
        parent = (request.GET.get("parent") or "").strip()
        url = reverse("finance:accounts")
        if parent:
            url = f"{url}?parent={parent}"
        return redirect(url)

    def post(self, request, *args, **kwargs):
        return redirect("finance:accounts")

# ---------------------------------------------------------------------------
# Müqavilə müraciətləri — Finance-owned pages over the same LeaseApplication rows
# ---------------------------------------------------------------------------

LEASE_APP_LIST_NAME = "finance:lease_applications"
LEASE_APP_DETAIL_NAME = "finance:lease_application_detail"


class _LeaseApplicationFinanceAccessMixin(FinancePortalMixin):
    """Finance shell + the CRM read gate the accountant already had (crm.view)."""

    def dispatch(self, request, *args, **kwargs):
        from django.core.exceptions import PermissionDenied

        from apps.crm.access import can_review_lease_application, can_view_crm

        if request.user.is_authenticated and request.user.can_access_finance_portal():
            if not (can_view_crm(request.user) and can_review_lease_application(request.user)):
                raise PermissionDenied(_("Müqavilə müraciətlərinə baxış icazəniz yoxdur."))
        return super().dispatch(request, *args, **kwargs)


class LeaseApplicationsView(_LeaseApplicationFinanceAccessMixin, ListView):
    """Same list, filters and columns as the CRM page — rendered in the Finance shell."""

    template_name = "finance/lease_applications.html"
    context_object_name = "applications"
    paginate_by = lease_app_portal.LIST_PAGE_SIZE

    def get_queryset(self):
        return lease_app_portal.lease_application_queryset(self.request.user, self.request.GET)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        list_url = reverse(LEASE_APP_LIST_NAME)
        ctx.update(lease_app_portal.lease_application_list_context(self.request, list_url=list_url))
        ctx["pager_qs"] = lease_app_portal.pager_querystring(self.request)
        full_path = self.request.get_full_path()
        for app in ctx["applications"]:
            app.portal_detail_url = lease_app_portal.detail_url_with_from(
                reverse(LEASE_APP_DETAIL_NAME, kwargs={"pk": app.pk}), full_path
            )
        return ctx


class LeaseApplicationDetailView(_LeaseApplicationFinanceAccessMixin, DetailView):
    """Application detail + accountant review actions; CRM-only actions are refused."""

    model = LeaseApplication
    template_name = "finance/lease_application_detail.html"
    context_object_name = "application"

    def _lease_url(self, app) -> str:
        """Finance has no lease page; the resident card carries the lease terms."""
        if not app.lease_id:
            return ""
        company = getattr(getattr(app.lease, "party", None), "legacy_resident_company", None)
        if company is None or company.is_internal or not company.slug:
            return ""
        return reverse("finance:resident_detail", kwargs={"slug": company.slug})

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        app = self.object
        # Finance never renders the sales form (mutate_ui=False), whatever the role flags.
        ctx.update(lease_app_portal.detail_context(self.request.user, app, mutate_ui=False))
        ctx["offer_url"] = ""  # CRM offer pages are CRM-shell only — no Finance-local view
        ctx["lease_url"] = self._lease_url(app)
        ctx["list_url"] = lease_app_portal.safe_return_to_list(
            self.request, reverse(LEASE_APP_LIST_NAME)
        )
        return ctx

    def post(self, request, *args, **kwargs):
        app = self.get_object()
        app = lease_app_portal.apply_lease_application_action(
            request, app, allowed_actions=lease_app_portal.REVIEW_ACTIONS
        )
        url = reverse(LEASE_APP_DETAIL_NAME, kwargs={"pk": app.pk})
        list_path = reverse(LEASE_APP_LIST_NAME)
        back = lease_app_portal.safe_return_to_list(request, list_path)
        if back != list_path:
            url = lease_app_portal.detail_url_with_from(url, back)
        return redirect(url)

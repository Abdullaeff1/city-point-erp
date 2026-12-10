from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class ChargeSource(models.TextChoices):
    RENT = "rent", _("Rent")
    SERVICE_CHARGE = "service_charge", _("Service charge")
    PARKING = "parking", _("Parking")
    UTILITY = "utility", _("Utility")
    WORK_ORDER = "work_order", _("Work order")
    ADDITIONAL = "additional", _("Additional")
    PENALTY = "penalty", _("Penalty")
    DEPOSIT = "deposit", _("Deposit")


class InvoiceStatus(models.TextChoices):
    DRAFT = "draft", _("Draft")
    ISSUED = "issued", _("Issued")
    PAID = "paid", _("Paid")
    VOID = "void", _("Void")
    OVERDUE = "overdue", _("Overdue")


class Charge(models.Model):
    party = models.ForeignKey(
        "parties.Party",
        on_delete=models.PROTECT,
        related_name="charges",
    )
    lease = models.ForeignKey(
        "leases.Lease",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="charges",
    )
    space = models.ForeignKey(
        "property.Space",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="charges",
    )
    source = models.CharField(max_length=32, choices=ChargeSource.choices, default=ChargeSource.RENT)
    description = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=8, default="AZN")
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    invoice = models.ForeignKey(
        "billing.Invoice",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="charges",
    )
    work_order = models.ForeignKey(
        "maintenance.WorkOrder",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="charges",
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.description} ({self.amount})"


class Invoice(models.Model):
    code = models.CharField(max_length=32, unique=True)
    party = models.ForeignKey(
        "parties.Party",
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    lease = models.ForeignKey(
        "leases.Lease",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="invoices",
    )
    status = models.CharField(
        max_length=16,
        choices=InvoiceStatus.choices,
        default=InvoiceStatus.DRAFT,
    )
    issue_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    currency = models.CharField(max_length=8, default="AZN")
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    notes = models.TextField(blank=True)
    # When set, earlier periods before this date still keep issued charges/receipts
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_from_status = models.CharField(max_length=16, choices=InvoiceStatus.choices, blank=True, default="")

    class Meta:
        ordering = ["-issue_date", "-id"]

    def __str__(self):
        return self.code


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    charge = models.ForeignKey(
        Charge,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="invoice_lines",
    )
    description = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    def __str__(self):
        return f"{self.invoice_id}:{self.description}"


class Payment(models.Model):
    """Cash application — matched to invoice + Party (bank reconciliation)."""

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    party = models.ForeignKey(
        "parties.Party",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=8, default="AZN")
    paid_at = models.DateField(default=timezone.localdate)
    method = models.CharField(max_length=32, blank=True, default="bank")
    reference = models.CharField(max_length=64, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-paid_at", "-id"]

    def __str__(self):
        return f"PAY-{self.pk}:{self.amount}"


# Supplier AP invoices (finance-owned; matched to procurement PO lines).
from apps.billing.supplier_models import (  # noqa: E402
    SupplierContract,
    SupplierInvoice,
    SupplierInvoiceLine,
    SupplierInvoiceStatus,
    SupplierPayment,
)

from apps.billing.evidence_models import EvidenceStatus, InvoicePaymentEvidence  # noqa: E402

__all__ = [
    "EvidenceStatus",
    "InvoicePaymentEvidence",
    "ChargeSource",
    "InvoiceStatus",
    "Charge",
    "Invoice",
    "InvoiceLine",
    "Payment",
    "SupplierContract",
    "SupplierInvoice",
    "SupplierInvoiceLine",
    "SupplierInvoiceStatus",
    "SupplierPayment",
]

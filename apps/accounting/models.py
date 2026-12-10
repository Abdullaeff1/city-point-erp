from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class AccountType(models.TextChoices):
    ASSET = "asset", _("Asset")
    LIABILITY = "liability", _("Liability")
    EQUITY = "equity", _("Equity")
    REVENUE = "revenue", _("Revenue")
    EXPENSE = "expense", _("Expense")


class AccountLifecycle(models.TextChoices):
    DRAFT = "draft", _("Draft")
    ACTIVE = "active", _("Active")


class Account(models.Model):
    code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=200)
    account_type = models.CharField(max_length=16, choices=AccountType.choices)
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="children",
    )
    is_active = models.BooleanField(default=True)
    # Subaccount lifecycle (parents / imported CoA rows default to active)
    lifecycle_status = models.CharField(
        max_length=16,
        choices=AccountLifecycle.choices,
        default=AccountLifecycle.ACTIVE,
    )
    proposed_code = models.CharField(max_length=32, blank=True)
    proposed_name = models.CharField(max_length=200, blank=True)
    renumber_approval = models.ForeignKey(
        "workflows.ApprovalRequest",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="account_renumber_targets",
    )

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} {self.name}"

    def save(self, *args, **kwargs):
        # Renumber apply sets _allow_code_change; admin/API must not bypass.
        if self.pk and not getattr(self, "_allow_code_change", False):
            from apps.finance.subaccounts import guard_active_account_code_change

            guard_active_account_code_change(self, self.code)
        super().save(*args, **kwargs)


class AccountCodeHistory(models.Model):
    """Preserves codes used on posted/closed-period reports after renumbering."""

    account = models.ForeignKey(
        Account, on_delete=models.CASCADE, related_name="code_history"
    )
    code = models.CharField(max_length=32, db_index=True)
    valid_from = models.DateTimeField()
    valid_to = models.DateTimeField(null=True, blank=True)
    changed_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="account_code_changes",
    )
    approval_request = models.ForeignKey(
        "workflows.ApprovalRequest",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="account_code_history",
    )

    class Meta:
        ordering = ["-valid_from", "-id"]

    def __str__(self):
        return f"{self.code}@{self.account_id}"


class JournalEntry(models.Model):
    code = models.CharField(max_length=32, unique=True)
    entry_date = models.DateField(default=timezone.localdate)
    memo = models.CharField(max_length=255, blank=True)
    source = models.CharField(max_length=32, blank=True)
    # Idempotency key: e.g. invoice:12 / payment:34 / reverse:JE-1001
    source_ref = models.CharField(max_length=64, blank=True, db_index=True)
    posted = models.BooleanField(default=False)
    reversed_entry = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reversals",
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-entry_date", "-id"]
        verbose_name_plural = "journal entries"
        constraints = [
            models.UniqueConstraint(
                fields=["source", "source_ref"],
                condition=~models.Q(source_ref=""),
                name="uniq_journal_source_ref",
            )
        ]

    def __str__(self):
        return self.code


class JournalLine(models.Model):
    entry = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="journal_lines")
    debit = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    credit = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    memo = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f"{self.entry_id}:{self.account_id}"


class AccountingPeriod(models.Model):
    """Monthly GL period — closed periods reject new journals (A.6)."""

    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    is_closed = models.BooleanField(default=False)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="closed_accounting_periods",
    )

    class Meta:
        unique_together = ("year", "month")
        ordering = ["-year", "-month"]

    def __str__(self):
        return f"{self.year}-{self.month:02d}"

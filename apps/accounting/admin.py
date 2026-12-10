from django.contrib import admin
from django.core.exceptions import ValidationError

from apps.accounting.models import (
    Account,
    AccountCodeHistory,
    AccountingPeriod,
    JournalEntry,
    JournalLine,
)
from apps.finance.subaccounts import guard_active_account_code_change


class JournalLineInline(admin.TabularInline):
    model = JournalLine
    extra = 0


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "name",
        "account_type",
        "parent",
        "lifecycle_status",
        "is_active",
    )
    list_filter = ("account_type", "is_active", "lifecycle_status")
    search_fields = ("code", "name")
    readonly_fields = ("proposed_code", "proposed_name", "renumber_approval")

    def save_model(self, request, obj, form, change):
        if change and "code" in form.changed_data:
            try:
                guard_active_account_code_change(obj, obj.code)
            except ValidationError as exc:
                raise ValidationError(exc.messages) from exc
        super().save_model(request, obj, form, change)


@admin.register(AccountCodeHistory)
class AccountCodeHistoryAdmin(admin.ModelAdmin):
    list_display = ("account", "code", "valid_from", "valid_to", "changed_by")
    search_fields = ("code", "account__code")
    readonly_fields = (
        "account",
        "code",
        "valid_from",
        "valid_to",
        "changed_by",
        "approval_request",
    )


@admin.register(JournalEntry)
class JournalEntryAdmin(admin.ModelAdmin):
    list_display = ("code", "entry_date", "memo", "source", "posted", "created_at")
    list_filter = ("posted", "source")
    search_fields = ("code", "memo")
    inlines = [JournalLineInline]


@admin.register(JournalLine)
class JournalLineAdmin(admin.ModelAdmin):
    list_display = ("entry", "account", "debit", "credit", "memo")


@admin.register(AccountingPeriod)
class AccountingPeriodAdmin(admin.ModelAdmin):
    list_display = ("year", "month", "is_closed", "closed_at", "closed_by")
    list_filter = ("is_closed", "year")

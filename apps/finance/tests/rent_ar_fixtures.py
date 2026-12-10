"""Test helper: rezident kartına 214 altında aktiv icarə AR subhesabı təyin edir."""

from __future__ import annotations

from apps.accounting.models import Account, AccountLifecycle
from apps.accounting.services import seed_minimal_coa
from apps.finance.subaccounts import ensure_ar_parent_accounts


def assign_test_rent_ar(company, code: str = "214.90"):
    """Şirkətə (varsa əvvəlki) test subhesabını bağlayır; təkrar çağırış təhlükəsizdir."""
    seed_minimal_coa()
    ensure_ar_parent_accounts()
    parent = Account.objects.get(code="214")
    acct, _ = Account.objects.get_or_create(
        code=code,
        defaults={
            "name": "Test icarə AR",
            "account_type": parent.account_type,
            "parent": parent,
            "is_active": True,
            "lifecycle_status": AccountLifecycle.ACTIVE,
        },
    )
    company.rent_ar_account = acct
    company.save(update_fields=["rent_ar_account"])
    return acct

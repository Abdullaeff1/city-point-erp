"""Rezident → 214 altında icarə AR subhesabı (bir dəfə seçilir, account_id ilə sabit)."""

from __future__ import annotations

from django.urls import reverse
from django.utils.translation import gettext as _

from apps.accounting.models import Account, AccountLifecycle
from apps.audit.services import log_action
from apps.core.services import DomainError, Service
from apps.finance.access import can_mutate_finance
from apps.finance.subaccounts import ALLOWED_PARENTS
from apps.parties.models import Party
from apps.residents.models import ResidentCompany

RENT_AR_PARENT = "214"


def eligible_rent_ar_accounts():
    """Aktiv postinq subhesabları — yalnız 214 altında."""
    return (
        Account.objects.filter(
            parent__code=RENT_AR_PARENT,
            is_active=True,
            lifecycle_status=AccountLifecycle.ACTIVE,
        )
        .select_related("parent")
        .order_by("code")
    )


def company_for_party(party: Party | None) -> ResidentCompany | None:
    if party is None:
        return None
    company = getattr(party, "legacy_resident_company", None)
    if company is not None:
        return company
    return ResidentCompany.objects.filter(party__pk=party.pk).first()


def resident_assign_url(company: ResidentCompany) -> str:
    return reverse("finance:resident_detail", kwargs={"slug": company.slug})


def resolve_rent_ar_account_for_party(party: Party) -> Account:
    """İcarə debitor sətri üçün hesab — rezidentdə təyinat məcburidir."""
    from apps.accounting.coa import code_for

    company = company_for_party(party)
    if company is None:
        # Rezident kartı olmayan party (köhnə/test) — qlobal AR; 110-a «səssiz» fallback deyil,
        # çünki bu axın resident assignment tələb etmir.
        acct = Account.objects.filter(code=code_for("ar")).first()
        if acct is None:
            raise DomainError(_("AR hesabı (CoA) tapılmadı."))
        return acct
    acct = company.rent_ar_account
    if acct is None:
        raise DomainError(
            _(
                "«%(name)s» üçün icarə subhesabı seçilməyib. "
                "Əvvəlcə təyin edin: %(url)s — sonra əməliyyatı təkrarlayın "
                "(təkrar JE yaratmır)."
            )
            % {"name": company.name, "url": resident_assign_url(company)}
        )
    if (
        not acct.is_active
        or acct.lifecycle_status != AccountLifecycle.ACTIVE
        or not acct.parent_id
        or (acct.parent and acct.parent.code != RENT_AR_PARENT)
    ):
        raise DomainError(
            _(
                "«%(name)s» icarə subhesabı (%(code)s) postinq üçün yararsızdır "
                "(passiv və ya 214 altında deyil). Yenidən seçin: %(url)s"
            )
            % {
                "name": company.name,
                "code": acct.code,
                "url": resident_assign_url(company),
            }
        )
    return acct


class RentArAssignmentService(Service):
    @classmethod
    def assign(cls, company: ResidentCompany, *, account: Account, actor) -> ResidentCompany:
        if not can_mutate_finance(actor):
            raise DomainError(_("Yalnız mühasib icarə subhesabı təyin edə bilər."))
        cls.require(account.pk, _("Hesab tələb olunur."))
        parent = account.parent
        cls.require(
            parent is not None and parent.code == RENT_AR_PARENT,
            _("Yalnız 214 altındakı aktiv subhesab seçilə bilər."),
        )
        cls.require(
            account.is_active and account.lifecycle_status == AccountLifecycle.ACTIVE,
            _("Seçilmiş subhesab aktiv olmalıdır."),
        )
        old_id = company.rent_ar_account_id
        company.rent_ar_account = account
        company.save(update_fields=["rent_ar_account"])
        log_action(
            action="finance.resident.rent_ar_assigned",
            actor=actor,
            entity=company,
            old_values={"rent_ar_account_id": old_id},
            new_values={"rent_ar_account_id": account.pk, "code": account.code},
            source="finance",
        )
        return company

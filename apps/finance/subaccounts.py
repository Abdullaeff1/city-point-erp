"""Mühasib subhesabları — 214/217 altında draft → aktivləşdirmə → Management renumber."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounting.models import Account, AccountCodeHistory, AccountLifecycle, AccountType
from apps.audit.services import log_action
from apps.core.services import DomainError, Service
from apps.finance.access import can_mutate_finance
from apps.workflows.models import ApprovalRequest, ApprovalStatus
from apps.workflows.services import ApprovalService

WF_COA_RENUMBER = "finance.coa.renumber"

ALLOWED_PARENTS = {
    "214": "İcarə üzrə qısamüddətli debitor borcları",
    "217": "Digər qısamüddətli debitor borcları",
}

# Manual examples only — never auto-created
EXAMPLE_SUBACCOUNTS = (
    ("214.1", "Yerli rezidentlər üzrə icarə", "214"),
    ("214.2", "Xarici rezidentlər üzrə icarə", "214"),
    ("217.1", "Təmir üzrə sair daxilolmalar", "217"),
    ("217.2", "Kart satışından daxilolmalar", "217"),
)

_CODE_RE = re.compile(r"^(214|217)(\.[0-9A-Za-z]+)+$")


def ensure_ar_parent_accounts(*, actor=None) -> dict:
    """Idempotent setup for parents 214/217. Does not run on ordinary GET.

    Preserves existing codes (even if name differs) — reports conflicts.
    """
    created = []
    conflicts = []
    for code, name in ALLOWED_PARENTS.items():
        existing = Account.objects.filter(code=code).first()
        if existing is None:
            Account.objects.create(
                code=code,
                name=name,
                account_type=AccountType.ASSET,
                parent=None,
                is_active=True,
                lifecycle_status=AccountLifecycle.ACTIVE,
            )
            created.append(code)
            log_action(
                action="accounting.account.parent_ensured",
                actor=actor,
                entity=Account.objects.get(code=code),
                new_values={"code": code, "name": name},
                source="finance",
            )
        elif existing.name != name:
            conflicts.append(
                {
                    "code": code,
                    "expected_name": name,
                    "actual_name": existing.name,
                }
            )
    return {"created": created, "conflicts": conflicts, "examples": EXAMPLE_SUBACCOUNTS}


def validate_subaccount_code(code: str, *, parent: Account) -> str:
    code = (code or "").strip()
    if not code:
        raise DomainError(_("Hesab kodu tələb olunur."))
    if parent.code not in ALLOWED_PARENTS:
        raise DomainError(_("Yalnız 214 və ya 217 altında subhesab yaradıla bilər."))
    if not code.startswith(f"{parent.code}."):
        raise DomainError(
            _("Kod valideyn prefiksi ilə başlamalıdır: %(p)s.") % {"p": parent.code}
        )
    if not _CODE_RE.match(code):
        raise DomainError(_("Kod formatı yanlışdır (məs. 214.1)."))
    return code


def account_code_as_of(account: Account, as_of) -> str:
    """Resolve display code for a point in time (closed-period / historical JE)."""
    from django.db.models import Q

    if isinstance(as_of, datetime):
        moment = as_of
    elif isinstance(as_of, date):
        moment = timezone.make_aware(datetime.combine(as_of, datetime.min.time()))
        # Inclusive end-of-day for date-only closed period reports
        moment = moment + timedelta(days=1) - timedelta(microseconds=1)
    else:
        return account.code
    hist = (
        AccountCodeHistory.objects.filter(account=account, valid_from__lte=moment)
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gt=moment))
        .order_by("-valid_from", "-id")
        .first()
    )
    if hist:
        return hist.code
    # Date before first history row: use earliest known code (activate backfills epoch)
    earliest = (
        AccountCodeHistory.objects.filter(account=account)
        .order_by("valid_from", "id")
        .first()
    )
    if earliest and moment < earliest.valid_from:
        return earliest.code
    return account.code


class SubaccountService(Service):
    @classmethod
    def create_draft(
        cls,
        *,
        parent_code: str,
        code: str,
        name: str,
        actor,
    ) -> Account:
        if not can_mutate_finance(actor):
            raise DomainError(_("Yalnız mühasib subhesab yarada bilər."))
        parent = Account.objects.filter(code=(parent_code or "").strip()).first()
        if parent is None or parent.code not in ALLOWED_PARENTS:
            raise DomainError(_("Valideyn hesab 214 və ya 217 olmalıdır (əvvəl setup)."))
        code = validate_subaccount_code(code, parent=parent)
        name = (name or "").strip()
        cls.require(bool(name), _("Hesab adı tələb olunur."))
        if Account.objects.filter(code=code).exists():
            raise DomainError(_("Bu kod artıq mövcuddur: %(c)s") % {"c": code})
        acct = Account.objects.create(
            code=code,
            name=name,
            account_type=AccountType.ASSET,
            parent=parent,
            is_active=False,
            lifecycle_status=AccountLifecycle.DRAFT,
        )
        log_action(
            action="accounting.account.draft_created",
            actor=actor,
            entity=acct,
            new_values={"code": code, "name": name, "parent": parent.code},
            source="finance",
        )
        return acct

    @classmethod
    @transaction.atomic
    def activate(cls, account: Account, *, actor) -> Account:
        if not can_mutate_finance(actor):
            raise DomainError(_("Yalnız mühasib ilk aktivləşdirməni edə bilər."))
        acct = Account.objects.select_for_update().get(pk=account.pk)
        cls.require(
            acct.lifecycle_status == AccountLifecycle.DRAFT,
            _("Yalnız draft subhesab aktivləşdirilə bilər."),
        )
        acct.lifecycle_status = AccountLifecycle.ACTIVE
        acct.is_active = True
        acct.save(update_fields=["lifecycle_status", "is_active"])
        # Epoch start so closed-period / backdated JEs resolve to the activation code
        epoch = timezone.make_aware(datetime(1970, 1, 1))
        AccountCodeHistory.objects.create(
            account=acct,
            code=acct.code,
            valid_from=epoch,
            valid_to=None,
            changed_by=actor if getattr(actor, "is_authenticated", False) else None,
        )
        log_action(
            action="accounting.account.activated",
            actor=actor,
            entity=acct,
            new_values={"code": acct.code},
            source="finance",
        )
        return acct

    @classmethod
    @transaction.atomic
    def request_renumber(
        cls,
        account: Account,
        *,
        proposed_code: str,
        actor,
        proposed_name: str = "",
    ) -> ApprovalRequest:
        if not can_mutate_finance(actor):
            raise DomainError(_("Yalnız mühasib kod dəyişikliyi sorğusu verə bilər."))
        acct = Account.objects.select_for_update().get(pk=account.pk)
        cls.require(
            acct.lifecycle_status == AccountLifecycle.ACTIVE,
            _("Kod dəyişikliyi yalnız aktiv subhesab üçündür."),
        )
        parent = acct.parent
        cls.require(parent is not None, _("Valideyn hesab tələb olunur."))
        proposed = validate_subaccount_code(proposed_code, parent=parent)
        cls.require(proposed != acct.code, _("Yeni kod cari koddan fərqli olmalıdır."))
        if Account.objects.filter(code=proposed).exclude(pk=acct.pk).exists():
            raise DomainError(_("Təklif olunan kod artıq mövcuddur."))
        pending = ApprovalRequest.objects.filter(
            workflow_code=WF_COA_RENUMBER,
            status=ApprovalStatus.PENDING,
            payload__account_id=acct.pk,
        ).exists()
        cls.require(not pending, _("Gözləyən kod dəyişikliyi sorğusu artıq var."))
        req = ApprovalService.request(
            workflow_code=WF_COA_RENUMBER,
            requested_by=actor,
            entity=acct,
            payload={
                "account_id": acct.pk,
                "current_code": acct.code,
                "proposed_code": proposed,
                "proposed_name": (proposed_name or "").strip() or acct.name,
                "parent_code": parent.code,
            },
        )
        acct.proposed_code = proposed
        acct.proposed_name = (proposed_name or "").strip() or acct.name
        acct.renumber_approval = req
        acct.save(
            update_fields=[
                "proposed_code",
                "proposed_name",
                "renumber_approval",
            ]
        )
        log_action(
            action="accounting.account.renumber_requested",
            actor=actor,
            entity=acct,
            new_values={
                "current_code": acct.code,
                "proposed_code": proposed,
                "approval_id": req.pk,
            },
            source="finance",
        )
        return req

    @classmethod
    @transaction.atomic
    def apply_renumber_decision(
        cls,
        approval_request,
        *,
        approved: bool,
        decided_by,
        comment: str = "",
    ) -> Account:
        """Called from Management hub after permission checks."""
        req = ApprovalRequest.objects.select_for_update().get(pk=approval_request.pk)
        cls.require(req.workflow_code == WF_COA_RENUMBER, _("Yanlış workflow."))
        payload = dict(req.payload or {})
        account_id = payload.get("account_id")
        acct = Account.objects.select_for_update().get(pk=account_id)
        expected_current = payload.get("current_code")
        proposed = payload.get("proposed_code")
        # Decide first (status transition)
        ApprovalService.decide(
            req, approved=approved, decided_by=decided_by, comment=comment
        )
        if not approved:
            acct.proposed_code = ""
            acct.proposed_name = ""
            acct.renumber_approval = None
            acct.save(
                update_fields=["proposed_code", "proposed_name", "renumber_approval"]
            )
            log_action(
                action="accounting.account.renumber_rejected",
                actor=decided_by,
                entity=acct,
                new_values={"code": acct.code, "proposed": proposed},
                source="finance",
            )
            return acct

        # Stale: current code moved since request
        if acct.code != expected_current:
            raise DomainError(
                _(
                    "Sorğu köhnəlib: cari kod %(cur)s, gözlənilən %(exp)s — kod dəyişmədi."
                )
                % {"cur": acct.code, "exp": expected_current}
            )
        parent = acct.parent
        if parent is None or parent.code not in ALLOWED_PARENTS:
            raise DomainError(_("Valideyn hesab etibarsızdır."))
        proposed = validate_subaccount_code(proposed, parent=parent)
        if Account.objects.filter(code=proposed).exclude(pk=acct.pk).exists():
            raise DomainError(_("Təsdiq anında kod artıq mövcuddur: %(c)s") % {"c": proposed})

        now = timezone.now()
        open_hist = (
            AccountCodeHistory.objects.select_for_update()
            .filter(account=acct, valid_to__isnull=True)
            .order_by("-valid_from")
            .first()
        )
        if open_hist:
            open_hist.valid_to = now
            open_hist.save(update_fields=["valid_to"])
        else:
            AccountCodeHistory.objects.create(
                account=acct,
                code=acct.code,
                valid_from=getattr(req, "created_at", None) or now,
                valid_to=now,
                changed_by=None,
            )

        old_code = acct.code
        new_name = (payload.get("proposed_name") or acct.name).strip() or acct.name
        acct.code = proposed
        acct.name = new_name
        acct.proposed_code = ""
        acct.proposed_name = ""
        acct.renumber_approval = None
        acct._allow_code_change = True
        acct.save(
            update_fields=[
                "code",
                "name",
                "proposed_code",
                "proposed_name",
                "renumber_approval",
            ]
        )
        AccountCodeHistory.objects.create(
            account=acct,
            code=proposed,
            valid_from=now,
            valid_to=None,
            changed_by=decided_by if getattr(decided_by, "is_authenticated", False) else None,
            approval_request=req,
        )
        log_action(
            action="accounting.account.renumbered",
            actor=decided_by,
            entity=acct,
            old_values={"code": old_code},
            new_values={"code": proposed, "approval_id": req.pk},
            source="finance",
        )
        return acct


def guard_active_account_code_change(account: Account, new_code: str) -> None:
    """Block direct code edits on active subaccounts outside approval apply."""
    if not account.pk:
        return
    if account.lifecycle_status != AccountLifecycle.ACTIVE:
        return
    if account.parent_id is None:
        return
    if account.parent and account.parent.code not in ALLOWED_PARENTS:
        return
    try:
        old = Account.objects.filter(pk=account.pk).values_list("code", flat=True).first()
    except Exception:  # noqa: BLE001
        return
    if old and new_code != old:
        raise ValidationError(
            _(
                "Aktiv subhesab kodu birbaşa dəyişdirilə bilməz — "
                "Management təsdiqli renumber sorğusu tələb olunur."
            )
        )

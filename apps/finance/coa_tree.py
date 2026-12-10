"""Vahid Hesablar cədvəli — parent altında uşaqlar, hər səviyyədə rəqəmsal sıra."""

from __future__ import annotations

from apps.accounting.models import Account, AccountLifecycle
from apps.finance.subaccounts import ALLOWED_PARENTS


def code_sort_key(code: str) -> tuple:
    """214.2 before 214.10 — segment-wise numeric where possible; codes stay text."""
    parts: list[tuple] = []
    for seg in (code or "").split("."):
        if seg.isdigit():
            parts.append((0, int(seg)))
        else:
            parts.append((1, seg))
    return tuple(parts)


def build_account_tree(*, include_inactive: bool = True) -> list[dict]:
    """DFS rows: each child once under its stored parent; roots sorted numerically."""
    qs = Account.objects.select_related("parent", "renumber_approval").all()
    if not include_inactive:
        qs = qs.filter(is_active=True)
    accounts = list(qs)
    by_parent: dict[int | None, list[Account]] = {}
    for acct in accounts:
        by_parent.setdefault(acct.parent_id, []).append(acct)
    for children in by_parent.values():
        children.sort(key=lambda a: code_sort_key(a.code))

    id_set = {a.pk for a in accounts}
    roots = [
        a
        for a in by_parent.get(None, [])
    ]
    # Orphan with missing parent still shows as root
    for acct in accounts:
        if acct.parent_id and acct.parent_id not in id_set:
            roots.append(acct)
    roots = sorted(set(roots), key=lambda a: code_sort_key(a.code))

    rows: list[dict] = []

    def walk(node: Account, depth: int) -> None:
        is_sub = node.parent_id is not None and (
            node.parent and node.parent.code in ALLOWED_PARENTS
        )
        eligible_parent = (
            node.code in ALLOWED_PARENTS
            and node.lifecycle_status == AccountLifecycle.ACTIVE
        )
        rows.append(
            {
                "account": node,
                "code": node.code,
                "name": node.name,
                "depth": depth,
                "is_parent_row": depth == 0 or eligible_parent,
                "is_subaccount": bool(is_sub) or (
                    node.parent_id is not None and depth > 0
                ),
                "eligible_for_child": node.code in ALLOWED_PARENTS,
                "lifecycle": node.lifecycle_status,
                "is_active": node.is_active,
                "proposed_code": node.proposed_code or "",
                "pending_approval": bool(node.proposed_code),
                "account_type": node.account_type,
            }
        )
        for child in by_parent.get(node.pk, []):
            walk(child, depth + 1)

    for root in roots:
        walk(root, 0)
    return rows

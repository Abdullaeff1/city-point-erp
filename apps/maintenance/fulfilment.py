"""Work-order material fulfilment: stock issue + WO-linked PR planning."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils.translation import gettext as _

from apps.core.services import DomainError
from apps.maintenance.models import WorkOrder, WorkOrderMaterialLine, WorkOrderStatus
from apps.procurement.models import POStatus, PRLine, PRStatus
from apps.warehouse.models import IssueStatus, SKU, Stock, Warehouse, WarehouseIssueLine
from apps.warehouse.services import on_hand_quantity, request_issue_line, reserved_quantity


ZERO = Decimal("0")


class StaleFulfilmentPlan(DomainError):
    """Stock or coverage changed after the operator previewed the plan."""

    def __init__(self, message: str, *, snapshot: dict | None = None):
        super().__init__(message)
        self.snapshot = snapshot or {}


@dataclass
class WarehouseAvailability:
    warehouse: Warehouse
    on_hand: Decimal
    reserved_total: Decimal
    reserved_for_wo: Decimal
    available: Decimal  # free for new reservations (excludes all reserves)


@dataclass
class MaterialFulfilmentSnapshot:
    line: WorkOrderMaterialLine
    required: Decimal
    issued: Decimal
    pending_issue: Decimal
    on_order: Decimal
    uncovered: Decimal
    unit: str
    warehouses: list[WarehouseAvailability] = field(default_factory=list)
    other_available: list[WarehouseAvailability] = field(default_factory=list)
    linked_issues: list = field(default_factory=list)
    linked_prs: list = field(default_factory=list)
    proposed_issue_by_wh: dict[int, Decimal] = field(default_factory=dict)
    proposed_purchase: Decimal = ZERO
    action: str = "none"  # issue | purchase | split | covered | none
    action_label: str = ""
    fingerprint: str = ""

    def to_plan_dict(self) -> dict:
        return {
            "line_id": self.line.pk,
            "sku_id": self.line.sku_id,
            "required": str(self.required),
            "issued": str(self.issued),
            "pending_issue": str(self.pending_issue),
            "on_order": str(self.on_order),
            "uncovered": str(self.uncovered),
            "available": {
                str(w.warehouse.pk): str(w.available) for w in self.warehouses
            },
            "proposed_issue_by_wh": {str(k): str(v) for k, v in self.proposed_issue_by_wh.items()},
            "proposed_purchase": str(self.proposed_purchase),
            "action": self.action,
        }


def _dec(value) -> Decimal:
    if value is None:
        return ZERO
    return Decimal(str(value))


def _q3(value: Decimal) -> Decimal:
    return _dec(value).quantize(Decimal("0.001"))


def add_material_requirement(
    wo: WorkOrder,
    *,
    sku: SKU,
    required_qty,
    actor=None,
    notes: str = "",
) -> WorkOrderMaterialLine:
    qty = _q3(required_qty)
    if qty <= 0:
        raise DomainError(_("Tələb olunan miqdar sıfırdan böyük olmalıdır."))
    if wo.status in {WorkOrderStatus.COMPLETED, WorkOrderStatus.CANCELLED}:
        raise DomainError(_("Tamamlanmış və ya ləğv edilmiş iş sifarişinə material əlavə edilə bilməz."))
    existing = WorkOrderMaterialLine.objects.filter(work_order=wo, sku=sku).first()
    if existing:
        existing.required_qty = qty
        if notes:
            existing.notes = notes[:255]
        existing.save(update_fields=["required_qty", "notes"] if notes else ["required_qty"])
        return existing
    return WorkOrderMaterialLine.objects.create(
        work_order=wo,
        sku=sku,
        required_qty=qty,
        notes=(notes or "")[:255],
    )


def _issued_qty(*, wo, sku, material_line: WorkOrderMaterialLine | None = None) -> Decimal:
    qs = WarehouseIssueLine.objects.filter(
        issue__work_order=wo,
        sku=sku,
        issued_qty__isnull=False,
    )
    if material_line is not None:
        qs = qs.filter(
            models_Q_fulfilment(material_line)
        )
    total = qs.aggregate(s=Sum("issued_qty"))["s"]
    return _dec(total)


def models_Q_fulfilment(material_line: WorkOrderMaterialLine):
    from django.db.models import Q

    # Prefer linked rows; also count legacy same-SKU rows on this WO without a link.
    return Q(fulfilment_material_line=material_line) | Q(
        fulfilment_material_line__isnull=True, sku_id=material_line.sku_id
    )


def _pending_issue_qty(*, wo, sku, material_line: WorkOrderMaterialLine | None = None) -> Decimal:
    qs = WarehouseIssueLine.objects.filter(
        issue__work_order=wo,
        sku=sku,
        issue__status=IssueStatus.OPEN,
    )
    if material_line is not None:
        qs = qs.filter(models_Q_fulfilment(material_line))
    total = qs.aggregate(s=Sum("requested_qty"))["s"]
    return _dec(total)


def _pending_issue_by_warehouse(*, wo, sku, material_line: WorkOrderMaterialLine) -> dict[int, Decimal]:
    rows = (
        WarehouseIssueLine.objects.filter(
            issue__work_order=wo,
            sku=sku,
            issue__status=IssueStatus.OPEN,
        )
        .filter(models_Q_fulfilment(material_line))
        .values("issue__warehouse_id")
        .annotate(s=Sum("requested_qty"))
    )
    return {int(r["issue__warehouse_id"]): _dec(r["s"]) for r in rows}


def _on_order_qty(*, wo, sku, material_line: WorkOrderMaterialLine) -> Decimal:
    """Outstanding purchase coverage for this requirement (not yet received)."""
    from django.db.models import Q

    pr_lines = (
        PRLine.objects.filter(pr__work_order=wo, sku=sku)
        .exclude(pr__status=PRStatus.REJECTED)
        .filter(Q(fulfilment_material_line=material_line) | Q(fulfilment_material_line__isnull=True))
        .select_related("pr")
        .prefetch_related("po_lines__po")
    )
    total = ZERO
    for pr_line in pr_lines:
        active_pols = [
            pol
            for pol in pr_line.po_lines.all()
            if pol.po.status not in {POStatus.CANCELLED}
        ]
        if active_pols:
            for pol in active_pols:
                remaining = _dec(pol.qty) - _dec(pol.received_qty)
                if remaining > 0:
                    total += remaining
        else:
            # PR accepted / waiting for PO — full line still covers demand.
            if pr_line.pr.status != PRStatus.REJECTED:
                total += _dec(pr_line.qty)
    return _q3(total)


def _warehouse_rows(*, wo, sku, material_line: WorkOrderMaterialLine) -> list[WarehouseAvailability]:
    pending_by_wh = _pending_issue_by_warehouse(wo=wo, sku=sku, material_line=material_line)
    rows = []
    for wh in Warehouse.objects.order_by("code"):
        on_hand = on_hand_quantity(sku=sku, warehouse=wh)
        reserved = reserved_quantity(sku=sku, warehouse=wh)
        reserved_for_wo = pending_by_wh.get(wh.pk, ZERO)
        available = max(on_hand - reserved, ZERO)
        rows.append(
            WarehouseAvailability(
                warehouse=wh,
                on_hand=on_hand,
                reserved_total=reserved,
                reserved_for_wo=reserved_for_wo,
                available=available,
            )
        )
    return rows


def _propose_default(
    uncovered: Decimal,
    warehouses: list[WarehouseAvailability],
    *,
    preferred_warehouse_id: int | None = None,
) -> tuple[dict[int, Decimal], Decimal]:
    """Greedy allocation: preferred warehouse first, then others by availability."""
    if uncovered <= 0:
        return {}, ZERO
    remaining = uncovered
    allocations: dict[int, Decimal] = {}
    ordered = list(warehouses)
    if preferred_warehouse_id:
        ordered.sort(key=lambda w: (0 if w.warehouse.pk == preferred_warehouse_id else 1, -w.available))
    else:
        ordered.sort(key=lambda w: -w.available)
    for row in ordered:
        if remaining <= 0:
            break
        take = min(row.available, remaining)
        if take > 0:
            allocations[row.warehouse.pk] = _q3(take)
            remaining = _q3(remaining - take)
    return allocations, _q3(remaining)


def _action_for(allocations: dict[int, Decimal], purchase: Decimal, uncovered: Decimal) -> tuple[str, str]:
    issue_total = sum(allocations.values(), ZERO)
    if uncovered <= 0 and issue_total <= 0 and purchase <= 0:
        return "covered", _("Artıq örtülüb")
    if issue_total > 0 and purchase <= 0:
        return "issue", _("Anbardan veriliş hazırla")
    if issue_total <= 0 and purchase > 0:
        return "purchase", _("Alış tələbi yarat")
    if issue_total > 0 and purchase > 0:
        return "split", _("Veriliş və alış hazırla")
    return "none", _("Əməliyyat yoxdur")


def build_material_snapshot(
    line: WorkOrderMaterialLine,
    *,
    preferred_warehouse_id: int | None = None,
    override_allocations: dict[int, Decimal] | None = None,
    override_purchase: Decimal | None = None,
) -> MaterialFulfilmentSnapshot:
    wo = line.work_order
    sku = line.sku
    required = _q3(line.required_qty)
    issued = _q3(_issued_qty(wo=wo, sku=sku, material_line=line))
    pending = _q3(_pending_issue_qty(wo=wo, sku=sku, material_line=line))
    on_order = _q3(_on_order_qty(wo=wo, sku=sku, material_line=line))
    covered = issued + pending + on_order
    uncovered = max(required - covered, ZERO)
    warehouses = _warehouse_rows(wo=wo, sku=sku, material_line=line)

    if override_allocations is not None:
        allocations = {int(k): _q3(v) for k, v in override_allocations.items() if _q3(v) > 0}
        # Validate against available
        avail_map = {w.warehouse.pk: w.available for w in warehouses}
        for wh_id, qty in list(allocations.items()):
            if qty > avail_map.get(wh_id, ZERO):
                raise DomainError(
                    _("Seçilmiş anbarda kifayət qədər sərbəst qalıq yoxdur.")
                )
        purchase = (
            _q3(override_purchase)
            if override_purchase is not None
            else max(uncovered - sum(allocations.values(), ZERO), ZERO)
        )
    else:
        allocations, purchase = _propose_default(
            uncovered, warehouses, preferred_warehouse_id=preferred_warehouse_id
        )
        if override_purchase is not None:
            purchase = _q3(override_purchase)

    other = [w for w in warehouses if w.available > 0 and w.warehouse.pk not in allocations]
    # Prefer showing alternatives when purchase > 0
    action, label = _action_for(allocations, purchase, uncovered)
    if uncovered <= 0:
        action, label = "covered", _("Artıq örtülüb")
        allocations, purchase = {}, ZERO

    snap = MaterialFulfilmentSnapshot(
        line=line,
        required=required,
        issued=issued,
        pending_issue=pending,
        on_order=on_order,
        uncovered=uncovered,
        unit=line.unit,
        warehouses=warehouses,
        other_available=other,
        linked_issues=list(
            WarehouseIssueLine.objects.filter(issue__work_order=wo, sku=sku)
            .filter(models_Q_fulfilment(line))
            .select_related("issue", "issue__warehouse", "sku")
            .order_by("-issue__created_at", "id")[:20]
        ),
        linked_prs=list(
            PRLine.objects.filter(pr__work_order=wo, sku=sku)
            .filter(models_Q_fulfilment(line))
            .select_related("pr")
            .order_by("-pr__created_at", "id")[:20]
        ),
        proposed_issue_by_wh=allocations,
        proposed_purchase=purchase,
        action=action,
        action_label=label,
    )
    snap.fingerprint = _fingerprint(snap)
    return snap


def _fingerprint(snap: MaterialFulfilmentSnapshot) -> str:
    payload = snap.to_plan_dict()
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def build_work_order_fulfilment(
    wo: WorkOrder,
    *,
    preferred_warehouse_id: int | None = None,
) -> list[MaterialFulfilmentSnapshot]:
    lines = (
        WorkOrderMaterialLine.objects.filter(work_order=wo)
        .select_related("sku", "work_order")
        .order_by("id")
    )
    return [
        build_material_snapshot(line, preferred_warehouse_id=preferred_warehouse_id)
        for line in lines
    ]


def _parse_allocations_from_post(raw_map: dict) -> dict[int, Decimal]:
    out = {}
    for key, val in (raw_map or {}).items():
        if not str(key).isdigit():
            continue
        qty = _q3(val or 0)
        if qty > 0:
            out[int(key)] = qty
    return out


@transaction.atomic
def commit_fulfilment_plan(
    wo: WorkOrder,
    *,
    actor,
    line_plans: list[dict],
    allow_stale: bool = False,
) -> dict:
    """
    Commit issue reservations and/or one WO-linked PR for selected material lines.

    line_plans: [{
        "line_id": int,
        "allocations": {warehouse_id: qty},  # optional if use_default
        "purchase_qty": Decimal,             # optional if use_default
        "use_default": bool,
        "preferred_warehouse_id": int|None,
        "fingerprint": str,
    }, ...]
    """
    from apps.procurement.services import ProcurementService
    from apps.warehouse.access import can_mutate_warehouse

    if wo.status in {WorkOrderStatus.COMPLETED, WorkOrderStatus.CANCELLED}:
        raise DomainError(_("Bu iş sifarişi üçün material planı tətbiq edilə bilməz."))
    if not can_mutate_warehouse(actor):
        raise DomainError(_("Anbar material çıxarışı icazəniz yoxdur."))
    if not line_plans:
        raise DomainError(_("Plan üçün material seçilməyib."))

    material_ids = [int(p["line_id"]) for p in line_plans]
    locked_lines = list(
        WorkOrderMaterialLine.objects.select_for_update()
        .filter(work_order=wo, pk__in=material_ids)
        .select_related("sku", "work_order")
        .order_by("id")
    )
    if len(locked_lines) != len(set(material_ids)):
        raise DomainError(_("Material sətri tapılmadı."))
    by_id = {line.pk: line for line in locked_lines}

    prepared: list[tuple[WorkOrderMaterialLine, dict[int, Decimal], Decimal, MaterialFulfilmentSnapshot]] = []
    for plan in line_plans:
        line = by_id[int(plan["line_id"])]
        preferred = plan.get("preferred_warehouse_id")
        preferred_id = int(preferred) if str(preferred or "").isdigit() else None
        current = build_material_snapshot(line, preferred_warehouse_id=preferred_id)

        if plan.get("use_default"):
            allocations = dict(current.proposed_issue_by_wh)
            purchase_qty = current.proposed_purchase
            snap = current
        else:
            allocations = _parse_allocations_from_post(plan.get("allocations") or {})
            purchase_qty = _q3(plan.get("purchase_qty") or 0)
            expected = (plan.get("fingerprint") or "").strip()
            issue_total = sum(allocations.values(), ZERO)
            # Never silently enlarge the purchase beyond current uncovered remainder.
            max_purchase = max(current.uncovered - issue_total, ZERO)
            if purchase_qty > max_purchase:
                if not allow_stale and expected and expected != current.fingerprint:
                    raise StaleFulfilmentPlan(
                        _("Stok və ya örtük dəyişib. Yenilənmiş planı yoxlayın."),
                        snapshot=current.to_plan_dict(),
                    )
                purchase_qty = max_purchase
            for wh_id, qty in allocations.items():
                avail = next(
                    (w.available for w in current.warehouses if w.warehouse.pk == wh_id),
                    ZERO,
                )
                if qty > avail:
                    raise StaleFulfilmentPlan(
                        _(
                            "%(sku)s üçün %(wh)s anbarında sərbəst qalıq %(avail)s-dir (plan: %(qty)s)."
                        )
                        % {
                            "sku": line.sku.code,
                            "wh": next(
                                (
                                    w.warehouse.code
                                    for w in current.warehouses
                                    if w.warehouse.pk == wh_id
                                ),
                                wh_id,
                            ),
                            "avail": avail,
                            "qty": qty,
                        },
                        snapshot=current.to_plan_dict(),
                    )
            if expected and expected != current.fingerprint and not allow_stale:
                # Intent still fits current uncovered/availability — continue with capped purchase.
                if issue_total + purchase_qty > current.uncovered + Decimal("0.001"):
                    raise StaleFulfilmentPlan(
                        _("Stok və ya örtük dəyişib. Yenilənmiş planı yoxlayın."),
                        snapshot=current.to_plan_dict(),
                    )
            snap = build_material_snapshot(
                line,
                override_allocations=allocations,
                override_purchase=purchase_qty,
            )

        if sum(allocations.values(), ZERO) <= 0 and purchase_qty <= 0:
            continue
        prepared.append((line, allocations, purchase_qty, snap))

    if not prepared:
        raise DomainError(_("Tətbiq ediləcək veriliş və ya alış yoxdur."))

    created_issues = []
    purchase_lines = []
    for line, allocations, purchase_qty, snap in prepared:
        for wh_id, qty in allocations.items():
            if qty <= 0:
                continue
            warehouse = Warehouse.objects.select_for_update().get(pk=wh_id)
            stock = (
                Stock.objects.select_for_update()
                .filter(sku=line.sku, warehouse=warehouse)
                .first()
            )
            available = stock.available_quantity if stock else ZERO
            if available < qty:
                raise StaleFulfilmentPlan(
                    _(
                        "%(sku)s üçün %(wh)s anbarında sərbəst qalıq %(avail)s-dir (plan: %(qty)s)."
                    )
                    % {
                        "sku": line.sku.code,
                        "wh": warehouse.code,
                        "avail": available,
                        "qty": qty,
                    },
                    snapshot=snap.to_plan_dict(),
                )
            issue = request_issue_line(
                work_order=wo,
                warehouse=warehouse,
                sku=line.sku,
                quantity=qty,
                actor=actor,
                material_line=line,
            )
            created_issues.append(issue)
        if purchase_qty > 0:
            purchase_lines.append(
                {
                    "sku": line.sku,
                    "qty": purchase_qty,
                    "material_line": line,
                    "description": f"{line.sku.code} — {line.sku.name}",
                }
            )

    pr = None
    if purchase_lines:
        pr = ProcurementService.create_pr_for_work_order_materials(
            wo, actor=actor, lines=purchase_lines
        )

    return {
        "issues": created_issues,
        "pr": pr,
        "snapshots": [s.to_plan_dict() for *_, s in prepared],
    }

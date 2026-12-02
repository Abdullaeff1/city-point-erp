from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from apps.audit.services import log_action
from apps.core.services import DomainError
from django.db import IntegrityError
from django.db.models import Q, Sum

from apps.warehouse.models import (
    IssueStatus,
    SKU,
    SKUWarehouse,
    Stock,
    StockMovement,
    StockMovementType,
    Warehouse,
    WarehouseIssue,
    WarehouseIssueLine,
)
from apps.warehouse.units import DEFAULT_SKU_UNIT, normalize_sku_unit


SIGNED_DELTAS = {
    StockMovementType.RECEIPT: Decimal("1"),
    StockMovementType.RETURN: Decimal("1"),
    StockMovementType.ISSUE: Decimal("-1"),
    StockMovementType.TRANSFER: Decimal("-1"),
    StockMovementType.ADJUSTMENT: Decimal("1"),
}


@transaction.atomic
def apply_movement(
    *,
    sku,
    warehouse,
    movement_type,
    quantity,
    bin=None,
    reference="",
    work_order=None,
    notes="",
) -> StockMovement:
    qty = Decimal(quantity)
    if qty < 0:
        raise ValueError("quantity must be non-negative")

    movement = StockMovement.objects.create(
        sku=sku,
        warehouse=warehouse,
        movement_type=movement_type,
        quantity=qty,
        reference=reference or "",
        work_order=work_order,
        notes=notes or "",
    )

    # Goods receipt must expose the SKU in the warehouse workspace (SKUWarehouse rows).
    if movement_type == StockMovementType.RECEIPT:
        ensure_sku_warehouse(sku=sku, warehouse=warehouse)

    stock, _ = Stock.objects.select_for_update().get_or_create(
        sku=sku,
        warehouse=warehouse,
        bin=bin,
        defaults={"quantity": Decimal("0"), "reserved_quantity": Decimal("0")},
    )
    if movement_type == StockMovementType.RESERVATION:
        available = (stock.quantity or Decimal("0")) - (stock.reserved_quantity or Decimal("0"))
        if qty > available:
            raise ValueError("Insufficient available stock")
        stock.reserved_quantity = (stock.reserved_quantity or Decimal("0")) + qty
        stock.save(update_fields=["reserved_quantity"])
        return movement
    if movement_type == StockMovementType.RELEASE:
        reserved = stock.reserved_quantity or Decimal("0")
        stock.reserved_quantity = reserved - qty if reserved >= qty else Decimal("0")
        stock.save(update_fields=["reserved_quantity"])
        return movement

    sign = SIGNED_DELTAS.get(movement_type, Decimal("1"))
    if movement_type == StockMovementType.ADJUSTMENT:
        reserved = stock.reserved_quantity or Decimal("0")
        if qty < reserved:
            raise ValueError("Adjustment cannot set quantity below reserved stock")
        stock.quantity = qty
        stock.save(update_fields=["quantity"])
        return movement
    new_qty = (stock.quantity or Decimal("0")) + (sign * qty)
    if new_qty < 0:
        raise ValueError("Insufficient stock")
    stock.quantity = new_qty
    # Physical issue also frees matching reservation.
    if movement_type == StockMovementType.ISSUE and (stock.reserved_quantity or 0) > 0:
        reserved = stock.reserved_quantity or Decimal("0")
        stock.reserved_quantity = reserved - qty if reserved >= qty else Decimal("0")
        stock.save(update_fields=["quantity", "reserved_quantity"])
    else:
        stock.save(update_fields=["quantity"])
    return movement


def can_confirm_warehouse_issue(user) -> bool:
    """Phase 4.2: permission-based; Management remains RO (no warehouse.edit)."""
    from apps.warehouse.access import can_mutate_warehouse

    return can_mutate_warehouse(user)


def _as_decimal(raw, *, field_label="Miqdar") -> Decimal:
    text = str(raw if raw is not None else "").strip().replace(" ", "").replace(",", ".")
    if text == "":
        raise DomainError(f"{field_label} tələb olunur.")
    try:
        value = Decimal(text)
    except (InvalidOperation, TypeError) as exc:
        raise DomainError(f"{field_label} rəqəm olmalıdır.") from exc
    return value


SKU_CODE_PREFIX = "MLZ"


def suggest_next_sku_code(*, prefix: str = SKU_CODE_PREFIX) -> str:
    """Next unused MLZ-###### suggestion (not reserved until create commits)."""
    prefix = (prefix or SKU_CODE_PREFIX).strip().upper() or SKU_CODE_PREFIX
    needle = f"{prefix}-"
    numbers = []
    for code in SKU.objects.filter(code__startswith=needle).values_list("code", flat=True):
        tail = str(code)[len(needle) :]
        if tail.isdigit():
            numbers.append(int(tail))
    nxt = (max(numbers) + 1) if numbers else 1
    return f"{prefix}-{nxt:06d}"


def sku_has_stock_movements(sku: SKU) -> bool:
    return StockMovement.objects.filter(sku_id=sku.pk).exists()


def on_hand_quantity(*, sku, warehouse) -> Decimal:
    total = (
        Stock.objects.filter(sku=sku, warehouse=warehouse).aggregate(s=Sum("quantity"))["s"]
        or Decimal("0")
    )
    return total


def reserved_quantity(*, sku, warehouse) -> Decimal:
    total = (
        Stock.objects.filter(sku=sku, warehouse=warehouse).aggregate(s=Sum("reserved_quantity"))[
            "s"
        ]
        or Decimal("0")
    )
    return total


def _parse_warehouse_bindings(raw_bindings) -> list[tuple[Warehouse, Decimal]]:
    """Accept list of dicts/tuples with warehouse (+ id) and reorder_level."""
    if not raw_bindings:
        return []
    out: list[tuple[Warehouse, Decimal]] = []
    seen: set[int] = set()
    for row in raw_bindings:
        if isinstance(row, dict):
            wh = row.get("warehouse")
            wh_id = row.get("warehouse_id")
            reorder_raw = row.get("reorder_level", 0)
        else:
            wh, reorder_raw = row[0], row[1] if len(row) > 1 else 0
            wh_id = None
        if wh is None and wh_id is not None:
            wh = Warehouse.objects.filter(pk=wh_id).first()
        if wh is None:
            raise DomainError("Seçilmiş anbar tapılmadı.")
        if not isinstance(wh, Warehouse):
            wh = Warehouse.objects.get(pk=wh)
        if wh.pk in seen:
            raise DomainError(f"Anbar təkrarı: {wh.code}")
        seen.add(wh.pk)
        reorder = _as_decimal(reorder_raw, field_label="Minimum qalıq")
        if reorder < 0:
            raise DomainError("Minimum qalıq mənfi ola bilməz.")
        out.append((wh, reorder))
    return out


def ensure_sku_warehouse(
    *,
    sku: SKU,
    warehouse: Warehouse,
    reorder_level=None,
) -> SKUWarehouse:
    """Idempotent SKU↔warehouse association for stocked locations.

    Creates the link when missing using ``uniq_sku_warehouse_storage``.
    Existing ``reorder_level`` is never overwritten. New links default to the
    catalog legacy floor (``sku.reorder_level``) when ``reorder_level`` is omitted,
    else the provided value (migration 0006 backfill convention).
    """
    if reorder_level is None:
        legacy = getattr(sku, "reorder_level", None)
        reorder = legacy if legacy is not None else Decimal("0")
    else:
        reorder = _as_decimal(reorder_level, field_label="Minimum qalıq")
        if reorder < 0:
            raise DomainError("Minimum qalıq mənfi ola bilməz.")
    try:
        link, _created = SKUWarehouse.objects.get_or_create(
            sku=sku,
            warehouse=warehouse,
            defaults={"reorder_level": reorder},
        )
    except IntegrityError:
        link = SKUWarehouse.objects.get(sku=sku, warehouse=warehouse)
    return link


def link_sku_warehouse(
    *,
    sku: SKU,
    warehouse: Warehouse,
    reorder_level=0,
    actor=None,
) -> SKUWarehouse:
    """Attach SKU to a warehouse without creating stock or movements."""
    from apps.warehouse.access import can_mutate_warehouse

    if not can_mutate_warehouse(actor):
        raise DomainError("Anbar əlaqəsi icazəniz yoxdur.")
    reorder = _as_decimal(reorder_level, field_label="Minimum qalıq")
    if reorder < 0:
        raise DomainError("Minimum qalıq mənfi ola bilməz.")
    link, created = SKUWarehouse.objects.get_or_create(
        sku=sku,
        warehouse=warehouse,
        defaults={"reorder_level": reorder},
    )
    if not created:
        raise DomainError(
            f"Bu məhsul artıq «{warehouse.name or warehouse.code}» anbarına bağlıdır."
        )
    log_action(
        action="warehouse.sku.link_warehouse",
        actor=actor,
        entity=sku,
        new_values={
            "warehouse": warehouse.code,
            "reorder_level": str(link.reorder_level),
            "link_id": link.pk,
        },
    )
    return link


@transaction.atomic
def set_sku_warehouse_reorder(*, link: SKUWarehouse, reorder_level, actor=None) -> SKUWarehouse:
    """Update one SKU–warehouse minimum; requires an open txn for row lock (self-provided)."""
    from apps.warehouse.access import can_mutate_warehouse

    if not can_mutate_warehouse(actor):
        raise DomainError("Minimum qalıq dəyişmək icazəniz yoxdur.")
    reorder = _as_decimal(reorder_level, field_label="Minimum qalıq")
    if reorder < 0:
        raise DomainError("Minimum qalıq mənfi ola bilməz.")
    locked = SKUWarehouse.objects.select_for_update().get(pk=link.pk)
    old = str(locked.reorder_level)
    locked.reorder_level = reorder
    locked.save(update_fields=["reorder_level"])
    log_action(
        action="warehouse.sku.reorder_update",
        actor=actor,
        entity=locked.sku,
        old_values={"warehouse": locked.warehouse.code, "reorder_level": old},
        new_values={"warehouse": locked.warehouse.code, "reorder_level": str(reorder)},
    )
    return locked


def find_similar_skus(*, name: str, limit: int = 8, exclude_id=None) -> list[SKU]:
    text = (name or "").strip()
    if len(text) < 2:
        return []
    qs = SKU.objects.all().order_by("code")
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    tokens = [t for t in text.replace(",", " ").split() if len(t) >= 2][:4]
    if not tokens:
        return list(qs.filter(name__icontains=text)[:limit])
    q_obj = Q()
    for tok in tokens:
        q_obj &= Q(name__icontains=tok)
    hits = list(qs.filter(q_obj)[:limit])
    if hits:
        return hits
    return list(qs.filter(name__icontains=tokens[0])[:limit])


def is_low_stock(*, quantity: Decimal, reorder_level: Decimal) -> bool:
    return (reorder_level or Decimal("0")) > 0 and (quantity or Decimal("0")) <= reorder_level


def low_stock_alerts(*, warehouse_id=None, q: str = "") -> list[dict]:
    """
    Per SKU–warehouse alerts. Missing Stock row counts as qty 0.
    Unlinked warehouses never alert.
    """
    links = SKUWarehouse.objects.select_related("sku", "warehouse").filter(reorder_level__gt=0)
    if warehouse_id:
        links = links.filter(warehouse_id=int(warehouse_id))
    if q:
        links = links.filter(Q(sku__code__icontains=q) | Q(sku__name__icontains=q))
    alerts = []
    for link in links.order_by("sku__code", "warehouse__code"):
        qty = on_hand_quantity(sku=link.sku, warehouse=link.warehouse)
        reserved = reserved_quantity(sku=link.sku, warehouse=link.warehouse)
        if not is_low_stock(quantity=qty, reorder_level=link.reorder_level):
            continue
        alerts.append(
            {
                "link": link,
                "sku": link.sku,
                "warehouse": link.warehouse,
                "quantity": qty,
                "reserved_quantity": reserved,
                "available_quantity": max(qty - reserved, Decimal("0")),
                "reorder_level": link.reorder_level,
            }
        )
    return alerts


def low_stock_count(*, warehouse_id=None, q: str = "") -> int:
    return len(low_stock_alerts(warehouse_id=warehouse_id, q=q))


def warehouse_balance_rows(*, sku: SKU) -> list[dict]:
    """Linked warehouses with on-hand / reserved / available / min / low flag."""
    rows = []
    for link in sku.warehouse_links.select_related("warehouse").order_by("warehouse__code"):
        qty = on_hand_quantity(sku=sku, warehouse=link.warehouse)
        reserved = reserved_quantity(sku=sku, warehouse=link.warehouse)
        rows.append(
            {
                "link": link,
                "warehouse": link.warehouse,
                "quantity": qty,
                "reserved_quantity": reserved,
                "available_quantity": max(qty - reserved, Decimal("0")),
                "reorder_level": link.reorder_level,
                "is_low": is_low_stock(quantity=qty, reorder_level=link.reorder_level),
            }
        )
    return rows


def create_sku(
    *,
    code: str = "",
    name: str,
    unit: str = DEFAULT_SKU_UNIT,
    reorder_level=0,
    warehouses=None,
    actor=None,
) -> SKU:
    """Create catalog SKU; optional warehouse links do not create stock movements."""
    from apps.warehouse.access import can_mutate_warehouse

    if not can_mutate_warehouse(actor):
        raise DomainError("SKU yaratmaq icazəniz yoxdur.")
    name = (name or "").strip()
    if not name:
        raise DomainError("Məhsul adı tələb olunur.")
    unit = normalize_sku_unit(unit)
    bindings = _parse_warehouse_bindings(warehouses)
    legacy_reorder = _as_decimal(reorder_level, field_label="Minimum qalıq")
    if legacy_reorder < 0:
        raise DomainError("Minimum qalıq mənfi ola bilməz.")

    requested = (code or "").strip().upper()
    auto = not requested
    last_err = None
    for _attempt in range(8):
        candidate = requested if not auto else suggest_next_sku_code()
        if not auto and SKU.objects.filter(code__iexact=candidate).exists():
            raise DomainError("Bu məhsul kodu artıq mövcuddur.")
        try:
            with transaction.atomic():
                sku = SKU.objects.create(
                    code=candidate,
                    name=name[:200],
                    unit=unit,
                    reorder_level=legacy_reorder if not bindings else Decimal("0"),
                )
                for wh, reorder in bindings:
                    SKUWarehouse.objects.create(
                        sku=sku, warehouse=wh, reorder_level=reorder
                    )
                log_action(
                    action="warehouse.sku.create",
                    actor=actor,
                    entity=sku,
                    new_values={
                        "code": sku.code,
                        "name": sku.name,
                        "unit": sku.unit,
                        "warehouses": [
                            {"code": wh.code, "reorder_level": str(reorder)}
                            for wh, reorder in bindings
                        ],
                        "legacy_reorder_level": str(sku.reorder_level),
                    },
                )
                return sku
        except IntegrityError as exc:
            last_err = exc
            if not auto:
                raise DomainError("Bu məhsul kodu artıq mövcuddur.") from exc
            continue
    raise DomainError("Məhsul kodu ayrılmadı — yenidən cəhd edin.") from last_err


@transaction.atomic
def update_sku(
    sku: SKU,
    *,
    name: str,
    unit: str | None = None,
    reorder_level=None,
    actor=None,
) -> SKU:
    from apps.warehouse.access import can_mutate_warehouse

    if not can_mutate_warehouse(actor):
        raise DomainError("SKU redaktə icazəniz yoxdur.")
    locked = SKU.objects.select_for_update().get(pk=sku.pk)
    name = (name or "").strip()
    if not name:
        raise DomainError("Məhsul adı tələb olunur.")
    old = {"name": locked.name, "unit": locked.unit, "reorder_level": str(locked.reorder_level)}
    locked.name = name[:200]
    if unit is not None:
        new_unit = normalize_sku_unit(unit, fallback=locked.unit or DEFAULT_SKU_UNIT)
        if new_unit != locked.unit and sku_has_stock_movements(locked):
            raise DomainError(
                "Uçot vahidi hərəkət tarixçəsi yarandıqdan sonra dəyişdirilə bilməz."
            )
        locked.unit = new_unit
    if reorder_level is not None:
        reorder = _as_decimal(reorder_level, field_label="Minimum qalıq")
        if reorder < 0:
            raise DomainError("Minimum qalıq mənfi ola bilməz.")
        locked.reorder_level = reorder
    locked.save(update_fields=["name", "unit", "reorder_level"])
    log_action(
        action="warehouse.sku.update",
        actor=actor,
        entity=locked,
        old_values=old,
        new_values={
            "name": locked.name,
            "unit": locked.unit,
            "reorder_level": str(locked.reorder_level),
        },
    )
    return locked


@transaction.atomic
def adjust_stock(
    *,
    sku,
    warehouse,
    new_quantity,
    reason: str,
    actor=None,
    bin=None,
) -> StockMovement:
    """Set absolute on-hand quantity via ADJUSTMENT movement. Reason is mandatory."""
    from apps.warehouse.access import can_mutate_warehouse

    if not can_mutate_warehouse(actor):
        raise DomainError("Stok düzəlişi icazəniz yoxdur.")
    reason = (reason or "").strip()
    if not reason:
        raise DomainError("Düzəliş səbəbi tələb olunur.")
    qty = _as_decimal(new_quantity, field_label="Yeni miqdar")
    if qty < 0:
        raise DomainError("Stok miqdarı mənfi ola bilməz.")
    if not isinstance(sku, SKU):
        sku = SKU.objects.get(pk=sku)
    if not isinstance(warehouse, Warehouse):
        warehouse = Warehouse.objects.get(pk=warehouse)
    try:
        movement = apply_movement(
            sku=sku,
            warehouse=warehouse,
            movement_type=StockMovementType.ADJUSTMENT,
            quantity=qty,
            bin=bin,
            reference=f"ADJ:{actor.pk if actor else 'system'}",
            notes=f"Adjustment by {getattr(actor, 'username', '?')}: {reason}"[:500],
        )
    except ValueError as exc:
        raise DomainError(str(exc)) from exc
    log_action(
        action="warehouse.stock.adjust",
        actor=actor,
        entity=sku,
        new_values={
            "warehouse": warehouse.code,
            "quantity": str(qty),
            "reason": reason[:255],
            "movement_id": movement.pk,
        },
    )
    return movement


def _next_issue_code() -> str:
    codes = WarehouseIssue.objects.filter(code__startswith="WX-").values_list("code", flat=True)
    numbers = []
    for code in codes:
        try:
            numbers.append(int(str(code).split("-")[1]))
        except (IndexError, ValueError):
            continue
    nxt = (max(numbers) + 1) if numbers else 1001
    return f"WX-{nxt}"


@transaction.atomic
def request_issue_line(
    *,
    work_order,
    warehouse,
    sku,
    quantity,
    actor,
    material_line=None,
) -> WarehouseIssue:
    from apps.maintenance.models import WorkOrderStatus
    from apps.warehouse.access import can_mutate_warehouse

    if not can_mutate_warehouse(actor):
        raise DomainError("Anbar material çıxarışı icazəniz yoxdur.")
    qty = Decimal(quantity)
    if qty <= 0:
        raise DomainError("Miqdar sıfırdan böyük olmalıdır.")
    if work_order.status in {WorkOrderStatus.COMPLETED, WorkOrderStatus.CANCELLED}:
        raise DomainError("Tamamlanmış və ya ləğv edilmiş iş sifarişinə material çıxarıla bilməz.")
    issue = (
        WarehouseIssue.objects.select_for_update()
        .filter(work_order=work_order, warehouse=warehouse, status=IssueStatus.OPEN)
        .first()
    )
    created = issue is None
    if issue is None:
        issue = WarehouseIssue.objects.create(
            code=_next_issue_code(),
            work_order=work_order,
            warehouse=warehouse,
            status=IssueStatus.OPEN,
            requested_by=actor,
        )
    line = issue.lines.filter(sku=sku).first()
    if line is None:
        WarehouseIssueLine.objects.create(
            issue=issue,
            sku=sku,
            requested_qty=qty,
            fulfilment_material_line=material_line,
        )
    else:
        line.requested_qty = (line.requested_qty or Decimal("0")) + qty
        updates = ["requested_qty"]
        if material_line is not None and line.fulfilment_material_line_id is None:
            line.fulfilment_material_line = material_line
            updates.append("fulfilment_material_line")
        line.save(update_fields=updates)
    apply_movement(
        sku=sku,
        warehouse=warehouse,
        movement_type=StockMovementType.RESERVATION,
        quantity=qty,
        reference=issue.code,
        work_order=work_order,
        notes="WO material reserve",
    )
    log_action(
        action="warehouse.issue.request",
        actor=actor,
        entity=issue,
        new_values={
            "code": issue.code,
            "work_order_id": work_order.pk,
            "sku_id": sku.pk,
            "qty": str(qty),
            "created": created,
            "material_line_id": getattr(material_line, "pk", None),
        },
        source="warehouse",
    )
    return issue


@transaction.atomic
def confirm_issue(issue, *, actor, lines) -> WarehouseIssue:
    from apps.maintenance.costs import line_amount, refresh_cost_totals
    from apps.maintenance.models import CostLineKind, CostLineSource, WorkOrderCostLine
    from apps.warehouse.access import can_mutate_warehouse

    if not can_mutate_warehouse(actor):
        raise DomainError("Anbar material təsdiqi icazəniz yoxdur.")
    locked = WarehouseIssue.objects.select_for_update().get(pk=issue.pk)
    if locked.status != IssueStatus.OPEN:
        raise DomainError("Sənəd artıq təsdiqlənib.")
    posted = {row["id"]: row for row in lines}
    for line in locked.lines.select_related("sku"):
        row = posted.get(line.pk)
        if row is None:
            raise DomainError("Hər sətir üçün faktiki miqdar yazılmalıdır.")
        issued = Decimal(row["issued_qty"])
        unit_cost = Decimal(row["unit_cost"])
        if issued < 0 or unit_cost < 0:
            raise DomainError("Miqdar və qiymət mənfi ola bilməz.")
        if issued > line.requested_qty:
            raise DomainError("Faktiki miqdar tələb olunan miqdardan çox ola bilməz.")
        line.issued_qty = issued
        line.unit_cost = unit_cost
        line.save(update_fields=["issued_qty", "unit_cost"])
        unused_reserve = (line.requested_qty or Decimal("0")) - issued
        if unused_reserve > 0:
            apply_movement(
                sku=line.sku,
                warehouse=locked.warehouse,
                movement_type=StockMovementType.RELEASE,
                quantity=unused_reserve,
                reference=locked.code,
                work_order=locked.work_order,
                notes="unused reservation release",
            )
        if issued <= 0:
            continue
        apply_movement(
            sku=line.sku,
            warehouse=locked.warehouse,
            movement_type=StockMovementType.ISSUE,
            quantity=issued,
            reference=locked.code,
            work_order=locked.work_order,
        )
        WorkOrderCostLine.objects.update_or_create(
            warehouse_issue_line=line,
            defaults={
                "work_order": locked.work_order,
                "kind": CostLineKind.MATERIAL,
                "source": CostLineSource.WAREHOUSE,
                "description": f"{line.sku.code} — {line.sku.name}"[:255],
                "qty": issued,
                "unit": (line.sku.unit or "ədəd")[:16],
                "unit_price": unit_cost,
                "amount": line_amount(issued, unit_cost),
            },
        )
    locked.status = IssueStatus.ISSUED
    locked.issued_by = actor
    locked.issued_at = timezone.now()
    locked.save(update_fields=["status", "issued_by", "issued_at"])
    refresh_cost_totals(locked.work_order)
    log_action(
        action="warehouse.issue.confirm",
        actor=actor,
        entity=locked,
        new_values={
            "code": locked.code,
            "work_order_id": locked.work_order_id,
            "warehouse_id": locked.warehouse_id,
            "status": locked.status,
        },
        source="warehouse",
    )
    # Notify WO assignee (or requester) — material left the shelf for this WO.
    from apps.comms.services import notify_in_app

    recipient = None
    wo = locked.work_order
    if wo is not None and getattr(wo, "assigned_to_id", None):
        recipient = wo.assigned_to
    elif locked.requested_by_id:
        recipient = locked.requested_by
    if recipient is not None and getattr(recipient, "is_active", False):
        notify_in_app(
            user=recipient,
            message=f"Material WO-ya verildi: {locked.code}",
            ticket=getattr(wo, "ticket", None) if wo is not None else None,
            event_key=f"warehouse.issue.confirm.{locked.pk}",
        )
    return locked

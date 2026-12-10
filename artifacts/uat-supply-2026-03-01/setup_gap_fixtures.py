# -*- coding: utf-8 -*-
"""Fixture-only setup for gap-closure UAT (no operator actions)."""
from __future__ import annotations

import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model

from apps.maintenance.fulfilment import add_material_requirement, build_material_snapshot
from apps.maintenance.models import WorkOrder, WorkOrderPriority, WorkOrderStatus
from apps.warehouse.models import Stock, Warehouse
from apps.warehouse.services import adjust_stock, create_sku, request_issue_line

User = get_user_model()
desk = User.objects.get(email="desk@citypoint.az")
run = uuid.uuid4().hex[:6].upper()

wh_r, _ = Warehouse.objects.get_or_create(code=f"REP-GAP-{run}", defaults={"name": f"Temir GAP {run}"})
wh_c, _ = Warehouse.objects.get_or_create(code=f"CLN-GAP-{run}", defaults={"name": f"Temizlik GAP {run}"})
sku = create_sku(
    code=f"BRUSH-GAP-{run}",
    name=f"Firca GAP {run}",
    unit="eded",
    warehouses=[
        {"warehouse": wh_r, "reorder_level": "0"},
        {"warehouse": wh_c, "reorder_level": "0"},
    ],
    actor=desk,
)
adjust_stock(sku=sku, warehouse=wh_r, new_quantity="8", reason="gap seed", actor=desk)
other = WorkOrder.objects.create(
    code=f"WO-GAP-OTH-{run}",
    title="Other reservation",
    status=WorkOrderStatus.OPEN,
    priority=WorkOrderPriority.NORMAL,
)
request_issue_line(work_order=other, warehouse=wh_r, sku=sku, quantity=Decimal("2"), actor=desk)
wo = WorkOrder.objects.create(
    code=f"WO-GAP-MAT-{run}",
    title="Gap material 10 brushes",
    status=WorkOrderStatus.OPEN,
    priority=WorkOrderPriority.NORMAL,
)
line = add_material_requirement(wo, sku=sku, required_qty="10", actor=desk)
snap = build_material_snapshot(line, preferred_warehouse_id=wh_r.id)
stock = Stock.objects.get(sku=sku, warehouse=wh_r)
print(
    "FIXTURE",
    run,
    wo.code,
    sku.code,
    wh_r.code,
    wh_c.code,
    other.code,
    "avail",
    {w.warehouse.code: str(w.available) for w in snap.warehouses},
    "prop_issue",
    {Warehouse.objects.get(pk=k).code: str(v) for k, v in snap.proposed_issue_by_wh.items()},
    "buy",
    snap.proposed_purchase,
    "phys",
    stock.quantity,
    "res",
    stock.reserved_quantity,
    "line",
    line.pk,
    "fp",
    snap.fingerprint,
)

# -*- coding: utf-8 -*-
"""Fixture for alternate-warehouse browser path."""
from decimal import Decimal

from django.contrib.auth import get_user_model

from apps.maintenance.fulfilment import add_material_requirement, build_material_snapshot
from apps.maintenance.models import WorkOrder, WorkOrderPriority, WorkOrderStatus
from apps.warehouse.models import SKU, Stock, Warehouse
from apps.warehouse.services import adjust_stock, request_issue_line

User = get_user_model()
desk = User.objects.get(email="desk@citypoint.az")
run = "5A9934"
sku = SKU.objects.get(code=f"BRUSH-GAP-{run}")
wh_r = Warehouse.objects.get(code=f"REP-GAP-{run}")
wh_c = Warehouse.objects.get(code=f"CLN-GAP-{run}")
# Reset repair to 8 phys / 2 reserved for other; put 4 in clean
other = WorkOrder.objects.get(code=f"WO-GAP-OTH-{run}")
# Ensure other still has open reservation of 2
Stock.objects.filter(sku=sku, warehouse=wh_r).update(quantity=Decimal("8"), reserved_quantity=Decimal("2"))
adjust_stock(sku=sku, warehouse=wh_c, new_quantity="4", reason="alt seed", actor=desk)
wo = WorkOrder.objects.create(
    code=f"WO-GAP-ALT-{run}",
    title="Alt warehouse selection",
    status=WorkOrderStatus.OPEN,
    priority=WorkOrderPriority.NORMAL,
)
line = add_material_requirement(wo, sku=sku, required_qty="10", actor=desk)
snap = build_material_snapshot(line)
print(
    "ALT_FIXTURE",
    wo.code,
    line.pk,
    snap.fingerprint,
    {w.warehouse.code: str(w.available) for w in snap.warehouses if w.available > 0},
    "wh_r",
    wh_r.id,
    "wh_c",
    wh_c.id,
)

# -*- coding: utf-8 -*-
from decimal import Decimal

from apps.maintenance.fulfilment import build_material_snapshot
from apps.maintenance.models import WorkOrder
from apps.procurement.models import PurchaseRequest
from apps.warehouse.models import Stock, WarehouseIssue

wo = WorkOrder.objects.get(code="WO-GAP-MAT-5A9934")
line = wo.material_requirements.select_related("sku").first()
snap = build_material_snapshot(line)
stock = Stock.objects.get(sku=line.sku, warehouse__code="REP-GAP-5A9934")
issues = list(wo.warehouse_issues.values_list("code", "status", "warehouse__code"))
prs = list(PurchaseRequest.objects.filter(work_order=wo).values_list("code", flat=True))
print(
    "RECON",
    "issued",
    snap.issued,
    "pending",
    snap.pending_issue,
    "on_order",
    snap.on_order,
    "uncovered",
    snap.uncovered,
    "phys",
    stock.quantity,
    "res",
    stock.reserved_quantity,
    "issues",
    issues,
    "prs",
    prs,
    "n_issue",
    len(issues),
    "n_pr",
    len(prs),
)

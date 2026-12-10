"""Phase 1 inventory part 2 — detail samples."""
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()

from django.db.models import Count, Q

from apps.audit.models import AuditLog
from apps.comms.models import Notification
from apps.maintenance.models import WorkOrderCostLine
from apps.procurement.models import GoodsReceiptOperation, PurchaseOrder, PurchaseRequest, RFQ
from apps.warehouse.models import StockMovement, Warehouse, WarehouseIssue

for w in Warehouse.objects.order_by("code"):
    print(f"WH|{w.code}|{w.name}|bins={w.bins.count()}|stocks={w.stocks.count()}")

print("---PO---")
for po in PurchaseOrder.objects.select_related("supplier_party", "pr").order_by("code"):
    print(
        f"PO|{po.code}|{po.status}|sup={getattr(po.supplier_party, 'legal_name', None)}"
        f"|pr={getattr(po.pr, 'code', None)}|lines={po.lines.count()}"
        f"|recv_ops={po.receipt_operations.count()}"
    )

print("---PR---")
for pr in PurchaseRequest.objects.order_by("code"):
    print(
        f"PR|{pr.code}|{pr.status}|src={pr.source}|wo={pr.work_order_id}"
        f"|lines={pr.lines.count()}|rfqs={pr.rfqs.count()}|pos={pr.purchase_orders.count()}"
    )

print("---RFQ---")
for r in RFQ.objects.select_related("pr").order_by("code"):
    print(f"RFQ|{r.code}|pr={getattr(r.pr, 'code', None)}|quotes={r.quotes.count()}")

print("---Issues---")
for i in WarehouseIssue.objects.select_related("work_order", "warehouse"):
    print(
        f"ISSUE|{i.code}|{i.status}|wo={getattr(i.work_order, 'code', None)}"
        f"|wh={i.warehouse.code}|lines={i.lines.count()}"
    )

for cl in WorkOrderCostLine.objects.filter(warehouse_issue_line__isnull=False).select_related(
    "work_order", "warehouse_issue_line"
):
    print(
        f"COST|{cl.id}|wo={cl.work_order.code}|amt={cl.amount}"
        f"|issue_line={cl.warehouse_issue_line_id}|desc={cl.description}"
    )

print(
    "Notification message approx|",
    Notification.objects.filter(
        Q(message__icontains="PR-")
        | Q(message__icontains="PO-")
        | Q(message__icontains="satınal")
        | Q(message__icontains="anbar")
        | Q(message__icontains="RFQ")
    ).count(),
)

print(
    "Audit total proc-related|",
    AuditLog.objects.filter(
        Q(action__icontains="procurement")
        | Q(action__icontains="Purchase")
        | Q(action__icontains="warehouse")
        | Q(action__icontains="stock")
        | Q(action__icontains="rfq")
        | Q(action__icontains="po.")
    ).count(),
)

print("---GRO---")
for op in GoodsReceiptOperation.objects.select_related("po", "warehouse").order_by("id"):
    print(f"GRO|{op.operation_key}|{op.mode}|po={op.po.code}|wh={op.warehouse.code}")

print("---movements---")
for row in StockMovement.objects.values("movement_type").annotate(n=Count("id")).order_by(
    "movement_type"
):
    print(f"MOV|{row['movement_type']}|{row['n']}")

print("DONE2")

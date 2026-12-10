"""Phase 1 inventory — read-only counts for warehouse/procurement wipe plan."""
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()

from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, Q, Sum

from apps.accounting.models import JournalEntry
from apps.audit.models import AuditLog
from apps.billing.supplier_models import SupplierInvoice, SupplierInvoiceLine, SupplierPayment
from apps.comms.models import Notification, NotificationDispatch
from apps.documents.models import Document
from apps.maintenance.models import CostLineSource, WorkOrder, WorkOrderCostLine
from apps.parties.models import Party, PartyRole, PartyRoleCode
from apps.procurement.models import (
    GoodsReceiptOperation,
    POLine,
    PRLine,
    PRLineAward,
    PurchaseApprovalLimit,
    PurchaseOrder,
    PurchaseRequest,
    RFQ,
    RFQInvitation,
    RFQInvitationLine,
    RFQQuote,
    RFQQuoteLine,
)
from apps.property.models import Asset, BuildingAsset
from apps.warehouse.models import (
    Bin,
    SKU,
    Stock,
    StockMovement,
    Stocktake,
    StocktakeLine,
    Warehouse,
    WarehouseIssue,
    WarehouseIssueLine,
)
from apps.workflows.models import ApprovalRequest, ApprovalStatus


def line(label, n, action=""):
    print(f"{label}|{n}|{action}")


line("Warehouse", Warehouse.objects.count(), "QORU")
line("Bin", Bin.objects.count(), "QORU")
line("SKU", SKU.objects.count(), "SIL")
line("Stock", Stock.objects.count(), "SIL")
line("StockMovement", StockMovement.objects.count(), "SIL")
line("WarehouseIssue", WarehouseIssue.objects.count(), "SIL")
line("WarehouseIssueLine", WarehouseIssueLine.objects.count(), "SIL")
line("Stocktake", Stocktake.objects.count(), "SIL")
line("StocktakeLine", StocktakeLine.objects.count(), "SIL")

line("PurchaseRequest", PurchaseRequest.objects.count(), "SIL")
line("PRLine", PRLine.objects.count(), "SIL")
line("RFQ", RFQ.objects.count(), "SIL")
line("RFQInvitation", RFQInvitation.objects.count(), "SIL")
line("RFQInvitationLine", RFQInvitationLine.objects.count(), "SIL")
line("RFQQuote", RFQQuote.objects.count(), "SIL")
line("RFQQuoteLine", RFQQuoteLine.objects.count(), "SIL")
line("PRLineAward", PRLineAward.objects.count(), "SIL")
line("PurchaseOrder", PurchaseOrder.objects.count(), "SIL")
line("POLine", POLine.objects.count(), "SIL")
line("GoodsReceiptOperation", GoodsReceiptOperation.objects.count(), "SIL")
line("PurchaseApprovalLimit", PurchaseApprovalLimit.objects.count(), "QORU")

line("Stock qty>0 rows", Stock.objects.filter(quantity__gt=0).count(), "info")
line("Stock reserved>0 rows", Stock.objects.filter(reserved_quantity__gt=0).count(), "info")
line("Stock sum quantity", Stock.objects.aggregate(s=Sum("quantity"))["s"], "info")
line(
    "Stock sum reserved",
    Stock.objects.aggregate(s=Sum("reserved_quantity"))["s"],
    "info",
)

print("---PR status---")
for row in PurchaseRequest.objects.values("status").annotate(n=Count("id")).order_by("status"):
    print(f"PR.{row['status']}|{row['n']}")

print("---PO status---")
for row in PurchaseOrder.objects.values("status").annotate(n=Count("id")).order_by("status"):
    print(f"PO.{row['status']}|{row['n']}")

wf_codes = ["procurement.pr", "procurement.commitment"]
appr = ApprovalRequest.objects.filter(workflow_code__in=wf_codes)
line("ApprovalRequest procurement.pr+commitment", appr.count(), "SIL (yalnız bu WF)")
for st in ApprovalStatus:
    line(f"  Approval.{st.value}", appr.filter(status=st.value).count(), "info")

line(
    "ApprovalRequest digər (qoru)",
    ApprovalRequest.objects.exclude(
        workflow_code__in=wf_codes + ["finance.supplier_payment"]
    ).count(),
    "QORU",
)
line(
    "ApprovalRequest finance.supplier_payment",
    ApprovalRequest.objects.filter(workflow_code="finance.supplier_payment").count(),
    "QERAR",
)

line("SupplierInvoice", SupplierInvoice.objects.count(), "QERAR PROTECT→POLine")
line("SupplierInvoiceLine", SupplierInvoiceLine.objects.count(), "QERAR")
line("SupplierPayment", SupplierPayment.objects.count(), "QERAR")
for row in SupplierInvoice.objects.values("status").annotate(n=Count("id")).order_by("status"):
    print(f"SI.{row['status']}|{row['n']}")

line(
    "Document linked PR",
    Document.objects.filter(purchase_request_id__isnull=False).count(),
    "SET_NULL (sənəd qalır)",
)
line(
    "Document linked PO",
    Document.objects.filter(purchase_order_id__isnull=False).count(),
    "SET_NULL",
)
line(
    "Document PR|PO either",
    Document.objects.filter(
        Q(purchase_request_id__isnull=False) | Q(purchase_order_id__isnull=False)
    ).count(),
    "SET_NULL",
)

line(
    "WOCostLine source=warehouse",
    WorkOrderCostLine.objects.filter(source=CostLineSource.WAREHOUSE).count(),
    "SET_NULL link",
)
line(
    "WOCostLine source=procurement",
    WorkOrderCostLine.objects.filter(source=CostLineSource.PROCUREMENT).count(),
    "SET_NULL link",
)
line(
    "WOCostLine warehouse_issue_line set",
    WorkOrderCostLine.objects.filter(warehouse_issue_line__isnull=False).count(),
    "info",
)
line(
    "WOCostLine po_line set",
    WorkOrderCostLine.objects.filter(po_line__isnull=False).count(),
    "info",
)
line("PR linked to WO", PurchaseRequest.objects.filter(work_order__isnull=False).count(), "info")
line("WarehouseIssue (all have WO PROTECT)", WarehouseIssue.objects.count(), "SIL")
line(
    "StockMovement with WO",
    StockMovement.objects.filter(work_order__isnull=False).count(),
    "SET_NULL",
)

line(
    "JournalEntry billing.supplier_invoice",
    JournalEntry.objects.filter(source="billing.supplier_invoice").count(),
    "QERAR",
)
line(
    "JournalEntry billing.supplier_payment",
    JournalEntry.objects.filter(source="billing.supplier_payment").count(),
    "QERAR",
)

actions = list(AuditLog.objects.values_list("action", flat=True).distinct())
keys = (
    "procurement",
    "purchase",
    "po_",
    "pr_",
    "rfq",
    "warehouse",
    "stock",
    "goods",
    "sku",
    "supplier_invoice",
    "supplier_payment",
)
proc_actions = sorted(
    a for a in actions if any(k in (a or "").lower() for k in keys)
)
print("---Audit actions---")
for a in proc_actions:
    line(f"Audit.{a}", AuditLog.objects.filter(action=a).count(), "QERAR (FK yox)")

sup_role = getattr(PartyRoleCode, "SUPPLIER", None)
if sup_role:
    line("PartyRole SUPPLIER", PartyRole.objects.filter(role=sup_role).count(), "QORU")
else:
    roles = list(PartyRole.objects.values_list("role", flat=True).distinct())
    print(f"PartyRole codes|{roles}")
line("Party total", Party.objects.count(), "QORU")
line("BuildingAsset", BuildingAsset.objects.count(), "QORU ayrı model")
line("property.Asset", Asset.objects.count(), "QORU ayrı model")
line("WorkOrder total", WorkOrder.objects.count(), "QORU")

print("---seed markers---")
line("SKU FLT-HVAC", SKU.objects.filter(code="FLT-HVAC").count(), "seed")
line("PR-1001", PurchaseRequest.objects.filter(code="PR-1001").count(), "seed")
line("PO-1001", PurchaseOrder.objects.filter(code="PO-1001").count(), "seed")
line("Warehouse MAIN", Warehouse.objects.filter(code="MAIN").count(), "seed")
line("StockMovement ref=SEED", StockMovement.objects.filter(reference="SEED").count(), "seed")
line(
    "PR notes contains DEMO",
    PurchaseRequest.objects.filter(notes__icontains="DEMO").count(),
    "seed_procurement_demo",
)

print("---SKU list---")
for s in SKU.objects.order_by("code"):
    print(f"SKU|{s.code}|{s.name}|{s.unit}|reorder={s.reorder_level}")

line(
    "POLine with SupplierInvoiceLine (PROTECT)",
    POLine.objects.filter(supplier_invoice_lines__isnull=False).distinct().count(),
    "BLOK əvvəl SI",
)
line(
    "PO with SupplierInvoiceLine",
    PurchaseOrder.objects.filter(lines__supplier_invoice_lines__isnull=False).distinct().count(),
    "BLOK",
)
line("PRLineAward active", PRLineAward.objects.filter(is_active=True).count(), "info")

line(
    "NotificationDispatch procurement-ish",
    NotificationDispatch.objects.filter(
        Q(template_code__icontains="procurement")
        | Q(template_code__icontains="warehouse")
        | Q(template_code__icontains="supplier")
    ).count(),
    "QERAR",
)
line(
    "Notification approx title/body",
    Notification.objects.filter(
        Q(title__icontains="satınal")
        | Q(title__icontains="anbar")
        | Q(body__icontains="PR-")
        | Q(body__icontains="PO-")
    ).count(),
    "QERAR",
)

# Category / unit fields — SKU.unit is free text; no ProductCategory model
print("---unit distinct---")
for u in SKU.objects.values_list("unit", flat=True).distinct().order_by("unit"):
    print(f"unit|{u}|{SKU.objects.filter(unit=u).count()}")

print("---warehouses---")
for w in Warehouse.objects.order_by("code"):
    print(f"WH|{w.code}|{w.name}|bins={w.bins.count()}|stocks={w.stocks.count()}")

print("---PO codes sample---")
for po in PurchaseOrder.objects.select_related("supplier_party", "pr").order_by("code")[:40]:
    print(
        f"PO|{po.code}|{po.status}|sup={getattr(po.supplier_party,'legal_name',None)}|pr={getattr(po.pr,'code',None)}"
    )
if PurchaseOrder.objects.count() > 40:
    print(f"... +{PurchaseOrder.objects.count()-40} more")

print("---PR codes sample---")
for pr in PurchaseRequest.objects.order_by("code")[:40]:
    print(f"PR|{pr.code}|{pr.status}|src={pr.source}|wo={pr.work_order_id}")
if PurchaseRequest.objects.count() > 40:
    print(f"... +{PurchaseRequest.objects.count()-40} more")

# ContentType orphan check for approvals pointing at PR
ct_pr = ContentType.objects.get_for_model(PurchaseRequest)
pr_ids = set(PurchaseRequest.objects.values_list("id", flat=True))
orphan = ApprovalRequest.objects.filter(entity_type=ct_pr).exclude(entity_id__in=pr_ids).count()
line("ApprovalRequest entity=PR orphan", orphan, "info")

print("DONE")

"""Post-wipe + post-restart acceptance checks."""
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()

from django.conf import settings
from django.db.models import Q

from apps.maintenance.models import WorkOrder, WorkOrderCostLine
from apps.parties.models import Party, PartyRole, PartyRoleCode
from apps.procurement.models import (
    GoodsReceiptOperation,
    PurchaseApprovalLimit,
    PurchaseOrder,
    PurchaseRequest,
    RFQ,
    RFQQuote,
)
from apps.warehouse.models import SKU, Stock, StockMovement, Warehouse, WarehouseIssue
from apps.workflows.models import ApprovalRequest, ApprovalStatus

print("CP_ENV", getattr(settings, "CP_ENV", None))
print("DB", settings.DATABASES["default"]["NAME"])
print("SEED_DEMO", os.environ.get("SEED_DEMO"))
print("SEED_DEMO_WAREHOUSE_PROCUREMENT", os.environ.get("SEED_DEMO_WAREHOUSE_PROCUREMENT"))

checks = {
    "SKU": SKU.objects.count(),
    "Stock": Stock.objects.count(),
    "StockMovement": StockMovement.objects.count(),
    "WarehouseIssue": WarehouseIssue.objects.count(),
    "PR": PurchaseRequest.objects.count(),
    "RFQ": RFQ.objects.count(),
    "RFQQuote": RFQQuote.objects.count(),
    "PO": PurchaseOrder.objects.count(),
    "GRO": GoodsReceiptOperation.objects.count(),
    "ApprProc": ApprovalRequest.objects.filter(
        workflow_code__in=["procurement.pr", "procurement.commitment"]
    ).count(),
    "ApprProcPending": ApprovalRequest.objects.filter(
        workflow_code__in=["procurement.pr", "procurement.commitment"],
        status=ApprovalStatus.PENDING,
    ).count(),
    "Warehouse": Warehouse.objects.count(),
    "MAIN": Warehouse.objects.filter(code="MAIN").count(),
    "DBGWH": Warehouse.objects.filter(code="DBGWH").count(),
    "Party": Party.objects.count(),
    "SupplierRole": PartyRole.objects.filter(role=PartyRoleCode.SUPPLIER).count(),
    "ApprovalLimit": PurchaseApprovalLimit.objects.count(),
    "ApprOther": ApprovalRequest.objects.exclude(
        workflow_code__in=["procurement.pr", "procurement.commitment"]
    ).count(),
    "WO1105": WorkOrder.objects.filter(code="WO-1105").count(),
    "WO1105CostLines": WorkOrderCostLine.objects.filter(work_order__code="WO-1105").count(),
    "WO1105IssueLink": WorkOrderCostLine.objects.filter(
        work_order__code="WO-1105", warehouse_issue_line__isnull=False
    ).count(),
    "FLT-HVAC": SKU.objects.filter(code="FLT-HVAC").count(),
    "PR-1001": PurchaseRequest.objects.filter(code="PR-1001").count(),
    "PO-1001": PurchaseOrder.objects.filter(code="PO-1001").count(),
    "SEED_mov": StockMovement.objects.filter(reference="SEED").count(),
}
for k, v in checks.items():
    print(f"{k}|{v}")

wh_codes = list(Warehouse.objects.order_by("code").values_list("code", flat=True))
print("warehouses", wh_codes)

# Fail hard if seed resurrected samples
bad = []
for k in ("SKU", "Stock", "StockMovement", "PR", "RFQ", "PO", "ApprProc", "FLT-HVAC", "PR-1001", "PO-1001"):
    if checks[k] != 0:
        bad.append(f"{k}={checks[k]}")
for k, exp in (("Warehouse", 2), ("SupplierRole", 8), ("ApprovalLimit", 2), ("ApprOther", 3), ("WO1105", 1)):
    if checks[k] != exp:
        bad.append(f"{k}={checks[k]} expected {exp}")
if checks["WO1105IssueLink"] != 0:
    bad.append("issue link not null")
if bad:
    print("FAIL", "; ".join(bad))
    raise SystemExit(2)
print("POST_VERIFY_OK")

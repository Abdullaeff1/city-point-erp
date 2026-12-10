"""
Phase 2: wipe confirmed warehouse/procurement demo data in one transaction.
Aborts if counts/deps diverge from the approved Phase-1 baseline.
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.db.models import Q

from apps.billing.supplier_models import SupplierInvoice, SupplierInvoiceLine, SupplierPayment
from apps.documents.models import Document
from apps.maintenance.models import WorkOrder, WorkOrderCostLine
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
from apps.warehouse.models import (
    SKU,
    Stock,
    StockMovement,
    Stocktake,
    StocktakeLine,
    Warehouse,
    WarehouseIssue,
    WarehouseIssueLine,
)
from apps.workflows.models import ApprovalRequest

EXPECTED = {
    "SKU": 16,
    "Stock": 6,
    "StockMovement": 13,
    "WarehouseIssue": 1,
    "WarehouseIssueLine": 1,
    "PurchaseRequest": 5,
    "PRLine": 8,
    "RFQ": 4,
    "RFQQuote": 7,
    "PurchaseOrder": 3,
    "POLine": 6,
    "GoodsReceiptOperation": 4,
    "ApprovalProcurement": 3,
    "SupplierInvoice": 0,
    "SupplierInvoiceLine": 0,
    "SupplierPayment": 0,
    "DocumentPRPO": 0,
    "WOCostPoLine": 0,
    "Warehouse": 2,
    "PurchaseApprovalLimit": 2,
}


def fail(msg: str) -> None:
    print("ABORT:", msg)
    sys.exit(2)


def snapshot() -> dict:
    return {
        "SKU": SKU.objects.count(),
        "Stock": Stock.objects.count(),
        "StockMovement": StockMovement.objects.count(),
        "WarehouseIssue": WarehouseIssue.objects.count(),
        "WarehouseIssueLine": WarehouseIssueLine.objects.count(),
        "Stocktake": Stocktake.objects.count(),
        "StocktakeLine": StocktakeLine.objects.count(),
        "PurchaseRequest": PurchaseRequest.objects.count(),
        "PRLine": PRLine.objects.count(),
        "RFQ": RFQ.objects.count(),
        "RFQInvitation": RFQInvitation.objects.count(),
        "RFQInvitationLine": RFQInvitationLine.objects.count(),
        "RFQQuote": RFQQuote.objects.count(),
        "RFQQuoteLine": RFQQuoteLine.objects.count(),
        "PRLineAward": PRLineAward.objects.count(),
        "PurchaseOrder": PurchaseOrder.objects.count(),
        "POLine": POLine.objects.count(),
        "GoodsReceiptOperation": GoodsReceiptOperation.objects.count(),
        "ApprovalProcurement": ApprovalRequest.objects.filter(
            workflow_code__in=["procurement.pr", "procurement.commitment"]
        ).count(),
        "ApprovalOther": ApprovalRequest.objects.exclude(
            workflow_code__in=["procurement.pr", "procurement.commitment"]
        ).count(),
        "SupplierInvoice": SupplierInvoice.objects.count(),
        "SupplierInvoiceLine": SupplierInvoiceLine.objects.count(),
        "SupplierPayment": SupplierPayment.objects.count(),
        "DocumentPRPO": Document.objects.filter(
            Q(purchase_request_id__isnull=False) | Q(purchase_order_id__isnull=False)
        ).count(),
        "WOCostPoLine": WorkOrderCostLine.objects.filter(po_line__isnull=False).count(),
        "WOCostIssueLine": WorkOrderCostLine.objects.filter(
            warehouse_issue_line__isnull=False
        ).count(),
        "Warehouse": Warehouse.objects.count(),
        "PurchaseApprovalLimit": PurchaseApprovalLimit.objects.count(),
        "WorkOrder": WorkOrder.objects.count(),
        "WO1105": WorkOrder.objects.filter(code="WO-1105").count(),
    }


def main() -> None:
    if getattr(settings, "CP_ENV", None) != "development":
        fail(f"CP_ENV={getattr(settings, 'CP_ENV', None)} — yalnız development")
    dbname = settings.DATABASES["default"]["NAME"]
    if dbname != "citypoint":
        fail(f"DB={dbname} — yalnız citypoint")
    if settings.DATABASES["default"]["HOST"] not in {"db", "localhost", "127.0.0.1"}:
        fail(f"HOST={settings.DATABASES['default']['HOST']} gözlənilməz")

    before = snapshot()
    print("BEFORE", before)

    for key, exp in EXPECTED.items():
        got = before[key]
        if got != exp:
            fail(f"{key}: gözlənilən {exp}, indi {got}")

    if before["WO1105"] != 1:
        fail("WO-1105 tapılmadı")
    if before["ApprovalOther"] != 3:
        fail(f"Digər ApprovalRequest {before['ApprovalOther']} (gözlənilən 3)")

    # Extra blockers beyond baseline
    if before["SupplierInvoice"] or before["SupplierInvoiceLine"] or before["SupplierPayment"]:
        fail("Yeni təchizatçı faktura/ödəniş var — maliyyə silinməyəcək")
    if before["DocumentPRPO"]:
        fail("PR/PO-ya bağlı sənəd yarandı — dayandırıldı")
    if before["WOCostPoLine"]:
        fail("PO-ya bağlı WO xərci yarandı — dayandırıldı")
    if POLine.objects.filter(supplier_invoice_lines__isnull=False).exists():
        fail("POLine PROTECT: supplier invoice line mövcuddur")

    pr_ids = list(PurchaseRequest.objects.values_list("id", flat=True))
    ct_pr = ContentType.objects.get_for_model(PurchaseRequest)

    with transaction.atomic():
        with connection.cursor() as cur:
            # Serialize writers for this wipe
            cur.execute("SELECT pg_advisory_xact_lock(%s)", [88226601])

        # Re-check inside lock
        mid = snapshot()
        for key, exp in EXPECTED.items():
            if mid[key] != exp:
                fail(f"lock sonrası {key}: {mid[key]} != {exp}")
        if POLine.objects.filter(supplier_invoice_lines__isnull=False).exists():
            fail("lock sonrası SI PROTECT")
        if Document.objects.filter(
            Q(purchase_request_id__isnull=False) | Q(purchase_order_id__isnull=False)
        ).exists():
            fail("lock sonrası PR/PO sənəd")
        if WorkOrderCostLine.objects.filter(po_line__isnull=False).exists():
            fail("lock sonrası WO po_line")

        # 1) Procurement approvals tied to these purchases only
        appr_qs = ApprovalRequest.objects.filter(
            workflow_code__in=["procurement.pr", "procurement.commitment"]
        ).filter(Q(entity_type=ct_pr, entity_id__in=pr_ids) | Q(payload__pr_id__in=pr_ids))
        # Also catch rows that only have entity_id without payload pr_id match edge
        appr_all = ApprovalRequest.objects.filter(
            workflow_code__in=["procurement.pr", "procurement.commitment"]
        )
        # Safety: every such WF row in this DB should belong to current PRs
        for req in appr_all.select_for_update():
            eid = req.entity_id
            payload_pr = (req.payload or {}).get("pr_id")
            if eid not in pr_ids and payload_pr not in pr_ids:
                fail(
                    f"ApprovalRequest #{req.pk} wf={req.workflow_code} "
                    f"entity_id={eid} payload_pr={payload_pr} cari PR-lərə aid deyil"
                )
        deleted_appr, _ = appr_all.delete()
        print("deleted ApprovalRequest procurement", deleted_appr)

        # 2) Issues (SET_NULL on WO cost line link)
        WarehouseIssue.objects.select_for_update().all()
        n_issue = WarehouseIssue.objects.count()
        WarehouseIssue.objects.all().delete()
        print("deleted WarehouseIssue cascade", n_issue)

        # 3) Stock movements then balances then SKUs
        StockMovement.objects.select_for_update().all()
        n_mov = StockMovement.objects.count()
        StockMovement.objects.all().delete()
        print("deleted StockMovement", n_mov)

        n_stock = Stock.objects.count()
        Stock.objects.all().delete()
        print("deleted Stock", n_stock)

        # 4) Awards before RFQ quote lines (PROTECT) — currently 0
        PRLineAward.objects.all().delete()

        # 5) PO tree (GRO + lines cascade)
        PurchaseOrder.objects.select_for_update().all()
        # Clear self-FKs / awards pointing at PO lines first if any linger
        POLine.objects.update(quote_line=None, pr_line=None)
        n_po = PurchaseOrder.objects.count()
        PurchaseOrder.objects.all().delete()
        print("deleted PurchaseOrder", n_po)

        # 6) RFQ tree
        RFQ.objects.select_for_update().all()
        n_rfq = RFQ.objects.count()
        RFQ.objects.all().delete()
        print("deleted RFQ", n_rfq)

        # 7) PR tree
        PurchaseRequest.objects.select_for_update().all()
        n_pr = PurchaseRequest.objects.count()
        PurchaseRequest.objects.all().delete()
        print("deleted PurchaseRequest", n_pr)

        # 8) Stocktakes if any
        Stocktake.objects.all().delete()

        # 9) SKUs
        SKU.objects.select_for_update().all()
        n_sku = SKU.objects.count()
        SKU.objects.all().delete()
        print("deleted SKU", n_sku)

        after = snapshot()
        print("AFTER_IN_TX", after)

        # Assert wiped targets
        for key in (
            "SKU",
            "Stock",
            "StockMovement",
            "WarehouseIssue",
            "WarehouseIssueLine",
            "PurchaseRequest",
            "PRLine",
            "RFQ",
            "RFQQuote",
            "PurchaseOrder",
            "POLine",
            "GoodsReceiptOperation",
            "ApprovalProcurement",
        ):
            if after[key] != 0:
                fail(f"tranzaksiya sonrası {key}={after[key]} (0 olmalıdır)")

        # Protected
        if after["Warehouse"] != 2:
            fail(f"Warehouse qorunmalı idi: {after['Warehouse']}")
        if after["PurchaseApprovalLimit"] != 2:
            fail("PurchaseApprovalLimit pozuldu")
        if after["ApprovalOther"] != 3:
            fail("Digər ApprovalRequest pozuldu")
        if after["WO1105"] != 1:
            fail("WO-1105 itdi")
        if after["WOCostIssueLine"] != 0:
            fail("warehouse_issue_line SET_NULL gözlənilirdi")
        # Cost line row itself should remain
        if not WorkOrderCostLine.objects.filter(id=113).exists():
            # id may differ if recreated — check WO-1105 material line count
            wo = WorkOrder.objects.get(code="WO-1105")
            if not wo.cost_lines.exists():
                fail("WO-1105 xərc sətri itdi")

    final = snapshot()
    print("FINAL", final)
    print("OK wipe committed")


if __name__ == "__main__":
    main()

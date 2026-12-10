"""Print key counts — used against live and verify DBs via DATABASE_URL override."""
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()

from apps.maintenance.models import WorkOrder
from apps.procurement.models import PurchaseOrder, PurchaseRequest
from apps.warehouse.models import SKU, Warehouse

print("DB", __import__("django.conf", fromlist=["settings"]).settings.DATABASES["default"]["NAME"])
print("SKU", SKU.objects.count())
print("PR", PurchaseRequest.objects.count())
print("PO", PurchaseOrder.objects.count())
print("Warehouse", Warehouse.objects.count())
print("WorkOrder", WorkOrder.objects.count())

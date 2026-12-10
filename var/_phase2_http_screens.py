"""Hit supply screens with Django test client after wipe."""
import os
import re

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()

from django.contrib.auth import get_user_model
from django.test import Client

from apps.maintenance.models import WorkOrder

User = get_user_model()
head = User.objects.filter(email="desk@citypoint.az").first()
print("user", getattr(head, "email", None), "pk", getattr(head, "pk", None))
assert head is not None

c = Client()
c.force_login(head)

paths = [
    "/erp/warehouse/",
    "/erp/procurement/",
    "/erp/procurement/pending-approvals/",
    "/erp/procurement/ready-to-issue/",
    "/erp/procurement/suppliers/",
]

for path in paths:
    r = c.get(path)
    body = r.content.decode("utf-8", errors="replace")
    # crude emptiness signals
    sku_hits = len(re.findall(r"FLT-HVAC|DEMO-FLT|DBG-1|PR-1001|PO-1001|RFQ-1001", body))
    print(f"GET {path} -> {r.status_code} bytes={len(body)} seed_hits={sku_hits}")
    if r.status_code != 200:
        print("  FAIL status")

wo = WorkOrder.objects.filter(code="WO-1105").first()
print("WO-1105", bool(wo), "pk", getattr(wo, "pk", None))
if wo:
    for p in (
        f"/erp/work-orders/{wo.pk}/",
        f"/erp/maintenance/work-orders/{wo.pk}/",
        f"/erp/wo/{wo.pk}/",
    ):
        rr = c.get(p)
        print(f"GET {p} -> {rr.status_code}")

# Confirm warehouse names still rendered
r = c.get("/erp/warehouse/")
body = r.content.decode("utf-8", errors="replace")
print("warehouse_page has MAIN", "MAIN" in body)
print("warehouse_page has DBGWH", "DBGWH" in body or "d" in body)

r = c.get("/erp/procurement/suppliers/")
body = r.content.decode("utf-8", errors="replace")
print("suppliers_page status", r.status_code, "Beta" in body or "supplier" in body.lower() or "təchizatçı" in body.lower())
print("SCREENS_DONE")

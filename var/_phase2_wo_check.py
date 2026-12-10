import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()
from django.contrib.auth import get_user_model
from django.test import Client

from apps.maintenance.models import WorkOrderCostLine

u = get_user_model().objects.get(email="desk@citypoint.az")
c = Client()
c.force_login(u)
r = c.get("/erp/work-orders/WO-1105/")
print("WO_DETAIL", r.status_code, len(r.content))
print("costlines_wo1105", WorkOrderCostLine.objects.filter(work_order__code="WO-1105").count())
cl = WorkOrderCostLine.objects.filter(id=113).first()
print(
    "line113",
    getattr(cl, "description", None),
    getattr(cl, "amount", None),
    "issue_link",
    getattr(cl, "warehouse_issue_line_id", "missing"),
)

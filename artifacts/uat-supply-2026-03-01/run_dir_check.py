# -*- coding: utf-8 -*-
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from apps.maintenance.access import can_view_work_order
from apps.maintenance.models import WorkOrder
from apps.residents.models import ResidentCompany

User = get_user_model()
desk = User.objects.get(email="desk@citypoint.az")
ops = User.objects.get(email="sd-ops@citypoint.az")
c = Client()
c.force_login(desk)
r = c.get(reverse("erp:resident_directory") + "?q=ASBC")
print("dir_asbc", r.status_code, "ASBC" in r.content.decode())
r2 = c.get(reverse("erp:spaces") + "?q=801")
body2 = r2.content.decode()
print("spaces_801", r2.status_code, ("801" in body2) or ("OFF-801" in body2))
detail = c.get(reverse("erp:resident_directory_detail", kwargs={"slug": "asbc"}))
print("dir_detail", detail.status_code, "ASBC" in detail.content.decode())
# Supply should not see create/edit controls ideally; mutation endpoints denied for ops
c.force_login(ops)
print("ops_dir", c.get(reverse("erp:resident_directory")).status_code)
print("ops_resident_create_get", c.get(reverse("erp:resident_create")).status_code)
post = c.post(reverse("erp:resident_create"), {"name": "Hack2", "slug": "hack2-uat"})
print(
    "ops_resident_create_post",
    post.status_code,
    "created",
    ResidentCompany.objects.filter(slug="hack2-uat").exists(),
)
print("ops_resident_edit", c.get(reverse("erp:resident_edit", kwargs={"slug": "asbc"})).status_code)
orphan = WorkOrder.objects.get(code="WO-UATSD-ALT-60C8CD")
print(
    "ops_orphan_http",
    c.get(reverse("erp:work_order_detail", kwargs={"code": orphan.code})).status_code,
    "can_view",
    can_view_work_order(ops, orphan),
)
print("co_asbc", ResidentCompany.objects.filter(slug="asbc").count())

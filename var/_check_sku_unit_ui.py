import os
import re

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from apps.warehouse.units import COMMON_SKU_UNITS, DEFAULT_SKU_UNIT

User = get_user_model()
u = User.objects.filter(email="desk@citypoint.az").first()
c = Client()
c.force_login(u)
r = c.get(reverse("erp:warehouse_sku_create"))
body = r.content.decode("utf-8", errors="replace")
print("status", r.status_code)
print("default", DEFAULT_SKU_UNIT, "in value", f'value="{DEFAULT_SKU_UNIT}"' in body)
print("datalist", 'id="sku-unit-choices-create"' in body)
print("list attr", 'list="sku-unit-choices-create"' in body)
for val, _ in COMMON_SKU_UNITS[:5]:
    print("option", val, f'value="{val}"' in body)
print("hint", "Siyahıdan seçin" in body or "əl ilə" in body)
# custom unit still accepted
token = re.search(r'name="submit_token" value="([^"]+)"', body)
assert token
post = c.post(
    reverse("erp:warehouse_sku_create"),
    {
        "code": "UNIT-TEST-1",
        "name": "Test kabel",
        "unit": "rulon",
        "reorder_level": "0",
        "submit_token": token.group(1),
    },
)
print("create", post.status_code, post.url if hasattr(post, "url") else post.get("Location"))
from apps.warehouse.models import SKU

sku = SKU.objects.filter(code="UNIT-TEST-1").first()
print("sku unit", getattr(sku, "unit", None))
if sku:
    sku.delete()
print("OK")

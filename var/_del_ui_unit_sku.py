import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()
from apps.warehouse.models import SKU

n, _ = SKU.objects.filter(code="UI-UNIT-1").delete()
print("deleted", n)

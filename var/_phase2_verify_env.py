import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django

django.setup()
from django.conf import settings

print("CP_ENV", getattr(settings, "CP_ENV", None))
print("DEBUG", settings.DEBUG)
print("DB", settings.DATABASES["default"]["NAME"])
print("HOST", settings.DATABASES["default"]["HOST"])
print("ENGINE", settings.DATABASES["default"]["ENGINE"])
print("SEED_DEMO", os.environ.get("SEED_DEMO"))
print("SEED_DEMO_WAREHOUSE_PROCUREMENT", os.environ.get("SEED_DEMO_WAREHOUSE_PROCUREMENT"))

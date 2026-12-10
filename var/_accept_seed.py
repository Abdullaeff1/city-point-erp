import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.contrib.auth import get_user_model

from apps.accounts.models import Role

User = get_user_model()
u, _ = User.objects.update_or_create(
    username="sales-accept",
    defaults={
        "email": "sales-accept@citypoint.test",
        "role": Role.SALES,
        "is_staff": True,
        "is_active": True,
    },
)
u.set_password(os.environ["SALES_PASS"])
u.must_set_password = False
u.first_name = "Satış"
u.last_name = "Sınaq"
u.save()
print("seeded", u.pk, u.email)

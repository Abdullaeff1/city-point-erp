from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

User = get_user_model()
ops = User.objects.get(email="sd-ops@citypoint.az")
c = Client()
c.force_login(ops)
list_url = reverse("erp:maintenance_plans")
r = c.get(list_url)
print("GET", r.status_code, "can_manage" in r.content.decode("utf-8"))
html = r.content.decode("utf-8")
print("has_yeni_plan", "Yeni plan" in html)
print("has_generate", "Vaxtı çatmışlardan WO yarat" in html and 'name="action" value="generate"' in html)
post = c.post(list_url, {"action": "generate"})
print("POST_generate", post.status_code)
create = c.post(
    reverse("erp:maintenance_plan_create"),
    {
        "name": "ops-should-fail",
        "frequency": "monthly",
        "next_due": "2026-12-01",
        "is_active": "1",
    },
)
print("POST_create", create.status_code)

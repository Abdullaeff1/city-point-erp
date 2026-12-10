import re

from django.contrib.auth import get_user_model
from django.test import Client

User = get_user_model()
u = User.objects.get(username="desk")
c = Client()
c.force_login(u)
r = c.get("/erp/alerts/")
print("status", r.status_code)
html = r.content.decode("utf-8")
for m in re.finditer(
    r'href="([^"]+)"[^>]*>\s*<span>Material WO-ya verildi: (WX-\d+)',
    html,
):
    print(m.group(2), "->", m.group(1))

import re
from pathlib import Path

needles = [
    "Yeni iş tapşırığı",
    "Qaranlıq rejim",
    "İşıqlı rejim",
    "Rezident şirkətlər",
    "Təchizat şöbəsi",
    "SLA risk və pozuntu",
    "risk: %(r)s · pozuntu: %(b)s",
    "Menyu",
    "Rəsm icazələri",
    "Avadanlıqlar",
    "İnventarlar",
]
pat = re.compile(
    r'msgid "(?P<id>(?:[^"\\]|\\.)*)"\s*\nmsgstr "(?P<str>(?:[^"\\]|\\.)*)"',
    re.M,
)
for lang in ["en", "ru"]:
    text = Path(f"locale/{lang}/LC_MESSAGES/django.po").read_text(encoding="utf-8")
    mapping = {m.group("id"): m.group("str") for m in pat.finditer(text)}
    print("===", lang)
    for n in needles:
        if n not in mapping:
            print("MISSING", n)
        else:
            print(repr(n), "->", repr(mapping[n]) or "<empty>")

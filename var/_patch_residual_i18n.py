"""Fill residual EN/RU msgstr for Supply portal leftovers; write next to existing entries."""

from __future__ import annotations

import re
from pathlib import Path

TRANSLATIONS = {
    "en": {
        "Yeni iş tapşırığı": "New work order",
        "Qaranlıq rejim": "Dark mode",
        "İşıqlı rejim": "Light mode",
        "Rezident şirkətlər": "Resident companies",
        "Rezident şirkət": "Resident company",
        "Təchizat şöbəsi": "Supply department",
        "SLA risk və pozuntu": "SLA risk and breach",
        "risk: %(r)s · pozuntu: %(b)s": "risk: %(r)s · breach: %(b)s",
        "Menyu": "Menu",
        "Rəsm icazələri": "Drawing permissions",
        "Avadanlıqlar": "Equipment",
        "İnventarlar": "Inventory",
        "Rəhbər təsdiqini gözləyən alışlar": "Purchases awaiting management approval",
        "Təsdiqlənib sifarişə hazır olan alışlar": "Approved purchases ready to order",
        "Material gözləyən təmirlər": "Repairs waiting for material",
        "Qismən qəbul edilmiş sifarişlər": "Partially received orders",
        "təsdiqlənmiş öhdəlik": "approved commitment",
        "podratçı öhdəliyi (PR deyil)": "supplier commitment (not PR)",
        "Gözləyən alış təsdiqləri": "Pending purchase approvals",
        "Sifarişə hazır öhdəliklər": "Commitments ready to issue",
        "Sifarişə hazır öhdəlik yoxdur.": "No commitments ready to issue.",
        "PR proses": "PR process",
        "Podratçı öhdəliyi": "Supplier commitment",
        "Oxuma rejimində: Təchizat gözləyən satınalma təsdiqlərini görür; qərar Rəhbərliyə məxsusdur.": "Read-only: Supply can see pending purchase approvals; Management decides.",
        "Yalnız Rəhbərliyin təsdiqlədiyi, istifadə olunmamış və cari şərtlərə uyğun podratçı öhdəlikləri. Bir PR-də bir neçə podratçı varsa, hər öhdəlik ayrı sətir kimi sayılır.": "Only Management-approved, unused supplier commitments that still match current terms. When one PR has several suppliers, each commitment is a separate row.",
    },
    "ru": {
        "Yeni iş tapşırığı": "Новый наряд",
        "Qaranlıq rejim": "Тёмный режим",
        "İşıqlı rejim": "Светлый режим",
        "Rezident şirkətlər": "Компании-резиденты",
        "Rezident şirkət": "Компания-резидент",
        "Təchizat şöbəsi": "Отдел снабжения",
        "SLA risk və pozuntu": "SLA риск и нарушение",
        "risk: %(r)s · pozuntu: %(b)s": "риск: %(r)s · нарушение: %(b)s",
        "Menyu": "Меню",
        "Rəsm icazələri": "Разрешения на чертежи",
        "Avadanlıqlar": "Оборудование",
        "İnventarlar": "Инвентарь",
        "Rəhbər təsdiqini gözləyən alışlar": "Закупки, ожидающие утверждения руководства",
        "Təsdiqlənib sifarişə hazır olan alışlar": "Утверждённые закупки, готовые к заказу",
        "Material gözləyən təmirlər": "Ремонты, ожидающие материал",
        "Qismən qəbul edilmiş sifarişlər": "Частично принятые заказы",
        "təsdiqlənmiş öhdəlik": "утверждённое обязательство",
        "podratçı öhdəliyi (PR deyil)": "обязательство поставщика (не PR)",
        "Gözləyən alış təsdiqləri": "Ожидающие утверждения закупок",
        "Sifarişə hazır öhdəliklər": "Обязательства, готовые к выдаче",
        "Sifarişə hazır öhdəlik yoxdur.": "Нет обязательств, готовых к выдаче.",
        "PR proses": "Процесс PR",
        "Podratçı öhdəliyi": "Обязательство поставщика",
        "Oxuma rejimində: Təchizat gözləyən satınalma təsdiqlərini görür; qərar Rəhbərliyə məxsusdur.": "Только чтение: Снабжение видит ожидающие утверждения; решение за руководством.",
        "Yalnız Rəhbərliyin təsdiqlədiyi, istifadə olunmamış və cari şərtlərə uyğun podratçı öhdəlikləri. Bir PR-də bir neçə podratçı varsa, hər öhdəlik ayrı sətir kimi sayılır.": "Только утверждённые руководством, неиспользованные обязательства поставщика с актуальными условиями. Если у одного PR несколько поставщиков, каждое обязательство — отдельная строка.",
    },
}


def upsert(po_text: str, msgid: str, msgstr: str) -> str:
    esc_id = msgid.replace("\\", "\\\\").replace('"', '\\"')
    esc_str = msgstr.replace("\\", "\\\\").replace('"', '\\"')
    block = f'msgid "{esc_id}"\nmsgstr "{esc_str}"\n'
    pattern = re.compile(
        rf'msgid "{re.escape(esc_id)}"\s*\nmsgstr ".*?"\s*\n',
        re.M,
    )
    if pattern.search(po_text):
        return pattern.sub(block, po_text, count=1)
    return po_text.rstrip() + "\n\n" + block


def main():
    root = Path(__file__).resolve().parents[1]
    for lang, mapping in TRANSLATIONS.items():
        path = root / "locale" / lang / "LC_MESSAGES" / "django.po"
        text = path.read_text(encoding="utf-8")
        for msgid, msgstr in mapping.items():
            text = upsert(text, msgid, msgstr)
        path.write_text(text, encoding="utf-8")
        print(lang, "patched", len(mapping))


if __name__ == "__main__":
    main()

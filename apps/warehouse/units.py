"""Common stockkeeping units for City Point supply / warehouse SKUs.

Stored values stay short (SKU.unit max_length=16). Operators may type a custom
unit; the list is a typeahead suggestion source only.
"""

from __future__ import annotations

from django.utils.translation import gettext_lazy as _

# (stored value, display label, search aliases)
# Aliases help when someone types "kq" / "ml" / legacy "pcs".
COMMON_SKU_UNITS: tuple[tuple[str, object, tuple[str, ...]], ...] = (
    ("ədəd", _("Ədəd"), ("pcs",)),
    ("kiloqram", _("Kiloqram"), ("kq", "kg")),
    ("qram", _("Qram"), ("q", "g")),
    ("ton", _("Ton"), ("t",)),
    ("litr", _("Litr"), ("l", "lt")),
    ("millilitr", _("Millilitr"), ("ml",)),
    ("metr", _("Metr"), ("m",)),
    ("santimetr", _("Santimetr"), ("sm", "cm")),
    ("millimetr", _("Millimetr"), ("mm",)),
    ("kvadrat metr", _("Kvadrat metr"), ("m2", "m²")),
    ("kub metr", _("Kub metr"), ("m3", "m³")),
    ("paket", _("Paket"), ()),
    ("qutu", _("Qutu"), ()),
    ("karobka", _("Karobka"), ()),
    ("rulon", _("Rulon"), ()),
    ("cüt", _("Cüt"), ()),
    ("dəst", _("Dəst"), ()),
    ("dəstə", _("Dəstə"), ()),
    ("torba", _("Torba"), ()),
    ("kisə", _("Kisə"), ()),
    ("vedrə", _("Vedrə"), ()),
    ("şüşə", _("Şüşə"), ()),
    ("banka", _("Banka"), ()),
    ("balon", _("Balon"), ()),
    ("kanistr", _("Kanistr"), ()),
    ("bobin", _("Bobin"), ()),
    ("vərəq", _("Vərəq"), ()),
    ("lövhə", _("Lövhə"), ()),
    ("bağlama", _("Bağlama"), ()),
    ("tuba", _("Tuba"), ()),
)

DEFAULT_SKU_UNIT = "ədəd"


def _alias_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for value, _label, aliases in COMMON_SKU_UNITS:
        mapping[value.casefold()] = value
        for alias in aliases:
            mapping[str(alias).casefold()] = value
    return mapping


_UNIT_ALIAS_MAP = None


def normalize_sku_unit(raw: str | None, *, fallback: str = DEFAULT_SKU_UNIT) -> str:
    """Map known synonyms to the canonical AZ unit; keep unknown custom units."""
    global _UNIT_ALIAS_MAP
    text = (raw or "").strip()
    if not text:
        return (fallback or DEFAULT_SKU_UNIT)[:16]
    if _UNIT_ALIAS_MAP is None:
        _UNIT_ALIAS_MAP = _alias_map()
    canon = _UNIT_ALIAS_MAP.get(text.casefold())
    if canon:
        return canon[:16]
    return text[:16]


def sku_unit_choices() -> list[tuple[str, str]]:
    """(value, label) pairs for simple template loops."""
    return [(value, str(label)) for value, label, _aliases in COMMON_SKU_UNITS]


def sku_unit_payload() -> list[dict]:
    """JSON-ready rows for the typeahead combobox."""
    return [
        {"value": value, "label": str(label), "aliases": list(aliases)}
        for value, label, aliases in COMMON_SKU_UNITS
    ]

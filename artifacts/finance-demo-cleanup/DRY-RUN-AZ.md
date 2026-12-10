# Maliyyə demo təmizliyi — dry-run (yalnız oxu)

**Tarix:** 2026-12-08  
**Hədəf:** `localhost:3001` → konteyner `citypoint-dev-web-1` → PostgreSQL `citypoint` (`HOST=db`)

## Bazanın təsdiqi

| Parametr | Dəyər |
|----------|--------|
| Web | `citypoint-dev-web-1` → `0.0.0.0:3001->8000` |
| `POSTGRES_DB` | `citypoint` |
| `SEED_DEMO` | `0` (yenidən seed olunmur) |
| `SEED_DEMO_WAREHOUSE_PROCUREMENT` | `0` |

## Cari saylar (silinməzdən əvvəl)

| Obyekt | Say |
|--------|-----|
| Charge | 4 |
| Invoice | 2 |
| InvoiceLine | 5 |
| Payment | 0 |
| JournalEntry | 0 |
| Account (CoA) | 22 |
| AccountingPeriod | 6 |
| SupplierInvoice | 0 |

## Silinəcək namizədlər (təsdiqlənmiş demo)

Sübut: `seed_demo.py` — dəqiq təsvirlər `"Seed rent Sep"` / `"Seed SC Sep"`.

| Model | ID / kod | Sübut | Kaskad |
|-------|----------|-------|--------|
| Charge | `1` · Seed rent Sep · 4500.00 | seed təsviri | InvoiceLine `2` |
| Charge | `2` · Seed SC Sep · 600.00 | seed təsviri | InvoiceLine `1` |
| Invoice | `INV-1001` (id=1, issued, 5100.00) | yalnız seed charge-lər | InvoiceLine 1–2; Charge 1–2 |
| InvoiceLine | `1`, `2` | seed charge-lərə bağlı | — |

`INV-1001` bütün sətirləri yoxlanılıb: yalnız seed charge-lər — **saf demo faktura**.

## Saxlanılacaqlar

| Qeyd | Səbəb |
|------|--------|
| Charge `3` · Kirayə 2026-11 · LS-1001 | Seed marker yoxdur; icarə billing görünür |
| Charge `4` · Xidmət haqqı 2026-11 · LS-1001 | Eyni |
| Invoice `INV-1002` (draft, 13961.76) + lines (ƏDV daxil) | Seed marker yoxdur; real LS-1001 əlaqəsi |
| CoA / dövrlər | Sistem kataloqu |
| Party / lease / space / users | Real master data |
| DEMO-PROC / Seed PO | Bu DB-də yoxdur — silinəcək heç nə yoxdur |
| Audit / digər modullar | Toxunulmur |

## Startup / yenidən yaranma riski

`bin/dev/entrypoint.sh`: `SEED_DEMO=1` olduqda `seed_demo` işləyir. Operator mühitində **`SEED_DEMO=0`** — restart demo maliyyəni qaytarmamalıdır.

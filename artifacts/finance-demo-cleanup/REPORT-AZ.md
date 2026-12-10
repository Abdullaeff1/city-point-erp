# Maliyyə demo təmizliyi — yekun hesabat

**Tarix:** 2026-12-08  
**Hədəf baza:** PostgreSQL `citypoint` (`citypoint-dev-web-1` / `localhost:3001`)  
**Dry-run:** `DRY-RUN-AZ.md`

---

## Əməliyyatın nəticəsi

**Tamamlandı.** Təsdiqlənmiş seed maliyyə qeydləri silindi; dizayn və biznes məntiqi dəyişdirilmədi.

---

## Silinən qeydlər

| Qeyd növü | Say | İdentifikatorlar |
|-----------|-----|------------------|
| Charge | **2** | id `1` Seed rent Sep; id `2` Seed SC Sep |
| Invoice | **1** | `INV-1001` (id=1, issued, 5100.00) |
| InvoiceLine | **2** | id `1`, `2` (seed sətirləri) |

Payment / JournalEntry / SupplierInvoice silinmədi (uyğun demo yox idi).

---

## Saxlanılan qeydlər

| Qeyd | Səbəb | Modul |
|------|--------|--------|
| `INV-1002` + charge `3`/`4` + ƏDV sətri | Seed marker yoxdur; `LS-1001` kirayə/xidmət | Billing |
| Chart of Accounts (22) | Sistem kataloqu | Accounting |
| AccountingPeriod (6) | Dövrlər | Accounting |
| Party / Lease / Space / User | Real master data | Parties / Leases / Property / Accounts |
| Təsdiqlənmiş alış növbəsi (5 açıq) | Procurement əməliyyatları; DEMO-PROC marker bu DB-də yoxdur | Procurement → Finance növbə |
| Audit tarixçəsi | Toxunulmayıb | Audit |

Qarışıq faktura tapılmadı — `INV-1001` saf seed idi. `DEMO-PROC-2026` / `Seed PO` bu operator DB-də yox idi.

---

## Əvvəlki və sonrakı vəziyyət

| Göstərici | Əvvəl | Sonra |
|-----------|-------|-------|
| Charge | 4 | 2 |
| Invoice | 2 | 1 |
| InvoiceLine | 5 | 3 |
| Payment | 0 | 0 |
| JournalEntry | 0 | 0 |
| Account | 22 | 22 |
| Period | 6 | 6 |
| Seed rent / Seed SC | var | yox |
| `INV-1001` | var | yox |
| `INV-1002` draft 13961.76 | var | var |

Qeyri-sıfır növbə sayğacları (məs. 5 açıq alış, 1 qaralama çıxış fakturası) saxlanılan qeydlərlə uyğundur.

---

## Ehtiyat nüsxəsi

| | |
|--|--|
| Fayl | `artifacts/finance-demo-cleanup/backups/citypoint-finance-pre-demo-cleanup-20261208.dump` |
| Format | PostgreSQL custom (`-Fc`), ~110 MB |
| Yoxlama | `pg_restore -l` → TOC oxuna bilən (~1493 sətir), `dbname: citypoint` |

---

## Portal yoxlaması (mühasib)

Giriş: `accountant@citypoint.az` · `/finance/`, `/finance/invoices/`, `/finance/charges/` → **200**.

- `INV-1001` / `Seed rent` səhifələrdə **yoxdur**
- `INV-1002` / qaralama çıxış fakturası **qalır**
- Ödəniş və jurnal boş qalır (əvvəl də 0 idi)
- Naviqasiya və layout toxunulmayıb

### Startup / yenidən yaranma

Operator: `SEED_DEMO=0`, `SEED_DEMO_WAREHOUSE_PROCUREMENT=0` → `entrypoint.sh` `seed_demo` işlətməz. Sintetik `:3002` ayrıca `SEED_DEMO=1` istifadə edir — bu təmizlik ona toxunmayıb.

### Açıq qalan məsələlər

- `INV-1002` qaralaması mühasibin real işi kimi saxlanılıb; silinməyib.
- Procurement-dən gələn 5 «Faktura gözlənilir» alış Finance demo markerı olmadığı üçün saxlanılıb (stok/PO tarixçəsinə toxunmamaq).

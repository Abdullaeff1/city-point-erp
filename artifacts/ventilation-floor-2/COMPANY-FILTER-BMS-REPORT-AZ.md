# City Point ERP — Havalandırma: şirkət filtri, rezident məxfiliyi, Webservis

**Tarix:** 2026-12-07 · **Mühit:** `localhost:3001` (operator, `SEED_DEMO=0`) · **Plan:** F02 / floor id=`7` · **72** cihaz

---

## Qısa nəticə

| Sahə | Qərar |
|------|--------|
| **İşçi filtri** | **Qəbul** — panel, boş vəziyyət, viewport saxlanması işləyir |
| **Rezident plan məxfiliyi** | **Qəbul (məhdud)** — tam mərtəbə rastri göndərilmir; özəl plan yoxdur; server scope tətbiq olunur |
| **Webservis marşrutu** | **Qəbul (işçi) / gözləmədə (rezident)** — launch route + HTTPS allowlist hazırdır; operatorda URL-lər boş; rezident launch söndürülüb |

---

## 1. Təsdiqlənmiş əlaqə auditi (F02)

Operator bazasında **heç bir cihaz üçün təsdiqlənmiş sahə əlaqəsi yazılmayıb** (koordinat / nömrə / yaxınlıqdan çıxarış edilməyib).

| Metrika | Say |
|---------|-----|
| Cəmi aktiv cihaz | **72** |
| Təsdiqli icarəçi (`tenant` + `space`) | **0** |
| Ortaq zona (`shared`) | **0** |
| Əlaqəsiz (`unmapped`) | **72** |

Mərtəbədəki cari icarəçilər (Space.resident, oxuma): ATL Tech, CJ ICM, EPZA CONSULTİNG MMC, PSİXOLOQ, Spark AI — hamısı panelə **0** cihazla daxil edilir. Boş sahə `CP-L006` (rezidentsiz) şirkət siyahısına düşmür.

**Özəl plan / sərhəd:** `SpaceDrawing` yalnız `technical_plan` / `dxf` fayllarıdır; təsdiqlənmiş poliqon / maska modeli yoxdur → `resident_has_private_plan` = **False**.

---

## 2. İşçi təcrübəsi — Supply → Əmlak → Havalandırma

**Brauzer (`desk@citypoint.az`):**

- Menyuda **Havalandırma** görünür.
- `/erp/ventilation/floors/7/` — sol panel **«Mərtəbədəki şirkətlər»**, **Bütün mərtəbə (72)**, 5 şirkət (hamısı 0), audit sətri: `Təsdiqli əlaqə: 0 · Əlaqəsiz: 72 · Ortaq: 0`.
- **ATL Tech** seçimi: plan görünür, cihaz düymələri **yoxdur**, boş vəziyyət: *«ATL Tech» üçün … təsdiqlənmiş fankoil əlaqəsi yoxdur* + *Bütün 72 cihaz göstərilmir*; `vs/vx/vy` saxlanır.
- Cihaz detalı (AS 62): **İdarəetmə keçidi hələ əlavə edilməyib**; `display_label` 62 ≠ `equipment_code` AS 62.
- Zoom/pan/Geri davranışı əvvəlki F02 viewer ilə eyni (query-də viewport).

**Sübut:** `artifacts/ventilation-floor-2/browser-verify/staff-floor2-atl-tech-empty-filter.png`, `staff-device-62-missing-bms.png`.

---

## 3. Rezident təcrübəsi — Portal → Havalandırma

**Brauzer (`tvinspark` / Test Rəhbər → PARK ELMLƏR):**

- Menyuda **Havalandırma**.
- Tək mərtəbəli scope → avtomatik `/portal/ventilation/c/29/floors/9/` (F06).
- Mesaj: **Bu sahə üçün plan hələ hazırlanmayıb**; tam mərtəbə şəkli yoxdur; **təsdiqlənmiş fankoil yoxdur**.

**Server yoxlamaları (eyni istifadəçi, Django client):**

| Sorğu | Nəticə |
|-------|--------|
| Öz mərtəbə (29 / F06) | 200, özəl-plan mesajı, `vent-base` yoxdur |
| Tvins (44) PARK scope-da | 302 → `/portal/` (açılmır) |
| ATL Tech F02 (6 / 7) | 302 → `/portal/` |
| ERP `…/floors/7/base.png` | 302 (staff-only) |
| Launch yad cihaz / yad şirkət | 302 / icazə yox |
| «Hamısı» + Havalandırma | şirkət seçimi tələb olunur (PARK + Tvins siyahıda) |

**Sübut:** `artifacts/ventilation-floor-2/browser-verify/resident-park-elmlar-private-plan.png`.

Rezident Webservis: `VENTILATION_RESIDENT_BMS_LAUNCH_ENABLED=0` → UI: *Keçid rezidentlər üçün hələ aktiv deyil* (testlərdə); live-da cihaz olmadığından siyahı boşdur.

---

## 4. Webservis marşrutu

- Sahə: `VentilationDevice.bms_control_url` (provayderin dəqiq HTTPS ünvanı).
- İşçi launch: `/erp/ventilation/devices/<pk>/launch/` — icazə + allowlist + credentials-in-URL rəddi.
- Rezident launch: mövcuddur, amma bayraq söndürülənə qədər yönləndirmə / deaktiv.
- Operator F02-də **bütün BMS URL-lər boş** (smoke zamanı operator məlumatı yazılmayıb).
- Canlı «yeni tabda düzgün cihaz səhifəsi» klik-testi operatora test URL yazılmadan aparılmayıb; **izolyasiya testində** təsdiqlənib (`https://bms.test.example/unit/102` → 302 Location eyni).

---

## 5. Testlər

```
docker exec citypoint-synth-web-synth-1 python manage.py test \
  apps.erp.tests.test_ventilation_company_bms --verbosity=2 --keepdb
```

**9/9 OK** — audit sayları; Bütün mərtəbə → A → B; sıfır-cihaz boş vəziyyət; BMS launch; allowlist rəddi; rezident yalnız öz cihazları / tam plan yox; yad şirkət/launch rəddi; anon plan şəkli qorunur.

İzolyasiya ssenarisi: Alpha (2 ofis / 2 cihaz), Beta (1), shared, unmapped.

---

## 6. Ayrı qərarlar

### İşçi filtri — **QƏBUL**
Panel, sıfır-cihaz şirkətlər, boş vəziyyətin 72-yə düşməməsi, viewport/company query, F02 72 cihaz / zoom-pan qorunub.

### Rezident plan məxfiliyi — **QƏBUL (özəl plan gözlənilir)**
Tam mərtəbə rastri brauzerə göndərilmir; CSS gizlətmə yoxdur; scope serverdə; özəl cropped/masked aktiv yox → mesaj + yalnız təsdiqli cihaz siyahısı (hazırda 0).

### Webservis — **İŞÇİ QƏBUL / REZİDENT GÖZLƏMƏDƏ**
ERP launch + HTTPS host allowlist hazır; operator URL-ləri və Webservis rezident auth modeli hələ təmin edilməyib.

---

## 7. City Point / Webservis-dən hələ lazım olanlar

**City Point (operator):**

1. Hər fankoil üçün **təsdiqlənmiş** `space` + `service_kind=tenant|shared|unmapped` (texniki xidmət yolu: cihaz detalı + `ventilation.device.configure`).
2. Rezident üçün təhlükəsiz plan: **təsdiqlənmiş sahə sərhədləri** və ya şirkətə aid kəsilmiş/maskalanmış raster (hazırda yoxdur).
3. Hər cihaz üçün provayderin verdiyi **dəqiq HTTPS idarəetmə URL** (`bms_control_url`).
4. `VENTILATION_BMS_ALLOWED_HOSTS` — icazəli Webservis hostları (env).

**Webservis:**

1. Rezident istifadəçinin BMS-də ayrıca autentifikasiyası / cihaz səlahiyyəti modeli — **təsdiq gözlənilir**.
2. Təsdiqdən sonra `VENTILATION_RESIDENT_BMS_LAUNCH_ENABLED=1` açıla bilər; o vaxta qədər rezident yalnız plan/cihaz siyahısını görür, xarici idarəetmə yoxdur.

---

## 8. Texniki qeyd

- Migrasiya: `property.0015_ventilation_device_mapping_bms` (:3001 və synth).
- `:3001` web restart tələb olundu (`--noreload` köhnə URL-ləri saxlayırdı).
- Smoke zamanı operator biznes məlumatı **yazılmayıb** (əlaqə/URL toxunulmayıb).

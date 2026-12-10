# City Point ERP — mavi–qızıl vizual yeniləmə hesabatı

**Tarix:** 2026-12-08 · **Mühit:** operator `localhost:3001` (`SEED_DEMO=0`, `citypoint-dev-web-1`) · **Sintetik test DB:** `citypoint-synth` (`:3002`)

---

## 1. Seçilmiş mavi və qızıl

| Rəng | Dəyər | Mənbə / status | Təyinat |
|------|-------|----------------|---------|
| Brand navy | `#353591` | Rəsmi — `citypoint-web` `globals.css` / loqo | Primary düymə, link, aktiv nav fonu, focus ring (açıq) |
| Brand navy deep | `#2a2a74` | Navy-dən törəmə | Hover/pressed primary, başlıq vurğusu |
| Brand cream | `#F0E1C8` | Rəsmi brandbook | Referans; iş səthlərində əsas fon deyil |
| Brand amber | `#F07D2D` | Rəsmi brandbook (narıncı) | **ERP qızılı deyil** — status/CTA kimi istifadə olunmur |
| ERP qızıl | `#C6A15B` | ERP-spesifik seçim (loqo/brandbook-da ayrı rəsmi qızıl yoxdur) | Aktiv nav indikatoru, brand kicker, yüksək prioritet `cp-btn-accent` |
| Pale gold | `#F4ECD9` | ERP törəmə | Seçilmiş sətir / queue kartı səthi (`--cp-selection-bg`) |
| Deep gold | `#8B6F35` | ERP törəmə | Qızıl düymə sərhədi / açıq fonda kiçik detal |
| Sidebar dərin mavi | `#1C2437` (dark: `#151B29`) | Mövcud ERP naviqasiyası | Sidebar fonu — tanınan tünd ERP saxlanılır |

---

## 2. Operator gündəlik işdə harada görür

- **Sidebar:** tünd mavi fon; aktiv səhifə — navy `#353591` + 3px qızıl indikator; `CITY POINT` kicker — qızıl.
- **Primary əməliyyatlar:** navy doldurma, ağ mətn (məs. «Faktura yarat», «Excel», «Axtar»).
- **Yüksək prioritet CTA (seçilmiş):** bərk qızıl + tünd mətн — «Yeni məhsul», «Yeni satınalma tələbi», rezident «Yeni müraciət».
- **Linklər:** sıx cədvəllərdə navy (`#353591`).
- **Seçim:** pale gold sətir/panel (Anbar, İş sifarişləri); status nişanları (HOLD, gecikmə, «Tam qəbul edilib» və s.) semantik rənglərdə qalır.
- **Dark mode:** aktiv nav yenə navy; indikator açıq qızıl `#E0C688`; səthlər bir-birindən fərqlənir.

---

## 3. Dəyişən fayllar və mənbə həqiqəti

**Palette mənbə həqiqəti:** `static/css/cp-theme.css` (`:root` / `html[data-theme="dark"]` tokenləri).

Əsas dəyişikliklər:
- `static/css/cp-theme.css` — brand tokenləri, nav/CTA/selection/focus
- `static/css/cp.css` — primary/accent baza dəyərləri uyğunlaşdırılıb
- `static/css/cp-mgmt.css` — Management aktiv nav üçün qızıl indikator bərpa
- `static/css/cp-finance.css` — `--fin-row-sel` → pale gold selection
- `static/css/cp-warehouse.css` / `cp-procurement.css` / `cp-work-orders.css` — desk selection/hero tokenləri
- `static/css/cp-admin.css` — Admin shell navy/gold
- `templates/base.html` — `?v=bg20261208` cache-bust (WhiteNoise/brauzer köhnə CSS)
- `templates/erp/warehouse.html`, `templates/erp/procurement.html` — qızıl CTA
- `apps/erp/tests/test_shared_palette.py` — brand navy/gold assertləri

Yükləmə sırası (paylaşılan shell): `cp.css` → `cp-crm.css` → **`cp-theme.css`** → `cp-erp.css` → `cp-mgmt.css` → `cp-supply.css` (+ rol `extra_head`).

---

## 4. Before / after ekranlar

Kataloq: `artifacts/visual-refresh-blue-gold/`

| Baseline | After |
|----------|-------|
| `baseline/01-finance-accountant.png` | `after/after-01-finance-accountant.png` |
| — | `after/after-02-finance-invoices.png` |
| — | `after/after-03-finance-invoices-dark.png` |
| — | `after/after-04-login.png` |
| — | `after/after-05-supply-home.png` |
| — | `after/after-06-warehouse-selected.png` (qızıl «Yeni məhsul» + pale gold seçim) |
| — | `after/after-07-procurement.png` |
| — | `after/after-08-work-orders-selected.png` |
| — | `after/after-10-management-home.png` |
| — | `after/after-11-resident-home.png` |
| — | `after/after-12-resident-new-390.png` |
| — | `after/after-13-mobile-drawer-390.png` (Menyu açıq; navy+qızıl aktiv) |

> Qeyd: `after-09-mobile-drawer-390.png` logout yarışı ilə login səhifəsinə düşüb — düzgün drawer sübutu `after-13-…`dir.

---

## 5. Testlər və `:3001` brauzer nəticələri

### Hədəfli testlər (sintetik konteyner)

```text
docker exec citypoint-synth-web-synth-1 python manage.py test \
  apps.erp.tests.test_shared_palette.SharedPaletteShellTests \
  apps.erp.tests.test_supply_theme.SupplyThemeShellTests \
  --verbosity=1 --keepdb
```

**Nəticə:** `Ran 10 tests … OK` (iki dəfə təsdiqləndi).

Static: `collectstatic` operator konteynerdə icra olundu; `cp-theme.css` `#353591` / `#c6a15b` ilə xidmət edilir. HTML-də `cp-theme.css?v=bg20261208`.

### Brauzer (`:3001`) — hesablanmış rənglər (CDP)

| Element | Ölçülən |
|---------|---------|
| `--cp-brand-navy` / `--cp-primary` | `#353591` |
| `--cp-brand-gold` / `--cp-accent` | `#c6a15b` |
| Aktiv nav fon | `rgb(53, 53, 145)` |
| Qızıl indikator `::before` | `rgb(198, 161, 91)` (dark: `rgb(224, 198, 136)`) |
| Qızıl CTA | `rgb(198, 161, 91)` / mətн `rgb(26, 35, 50)` |
| Seçilmiş Anbar/WO sətir | `rgb(244, 236, 217)` |

### Rol üzrə

| Rol | Üsul | Nəticə |
|-----|------|--------|
| Accountant | Brauzer login + `/finance/`, fakturalar, dark | Palette tətbiq; naviqasiya işlək |
| Supply (desk) | Brauzer login + supply home, Anbar, Satınalma, WO, 390 drawer | Qızıl CTA + pale gold selection; Menyu/Geri/dark toggle |
| Management | Brauzer login + `/erp/` | Navy aktiv; kicker qızıl |
| Resident | Brauzer login + portal / «Yeni müraciət» 390px | Qızıl sidebar CTA; forma etiketləri görünür |
| Sales / Reception / Security / Admin | Django `Client` login (email) + landing | `200`, shared `cp-theme.css` və ya `cp-admin.css` |
| HR/IT | Ayrı shell yoxdur | ERP/Admin paylaşılan stack ilə örtülür (mənbə/test) |

Operator DB-yə yazılmayıb (yalnız oxu/navigasiya).

---

## 6. Qalan məsələlər

1. **Brauzer cache:** köhnə sessiyalar hələ də hashed-siz `/static/css/*.css` saxlaya bilərdi — `?v=bg20261208` əlavə edildi; hard refresh tövsiyə olunur.
2. **Qismən qəbul PO:** operator məlumatında «Qismən qəbul edilib» nümunəsi yox idi (növbə sayğacı 0; siyahıda «Tam qəbul edilib»). Selection vs status fərqi Anbar/WO pale gold + semantik badge ilə yoxlanıldı.
3. **after-09 faylı** etibarsızdır (login); drawer üçün `after-13` istifadə edin.
4. **Management** əvvəl `cp-mgmt.css` aktiv `::before`-i söndürürdü — qızıl indikator yenidən açıldı; collectstatic edilib.
5. Ayrı **HR/IT** portalı brauzerdə yoxlanılmayıb (rol shell mövcud deyil).

**Ümumi qəbul:** mavi–qızıl iyerarxiya paylaşılan temada tətbiq olunub; Accountant və Supply `:3001`-də təsdiqlənib; Management və Resident brauzerdə; digər shell-lər HTTP + paylaşılan CSS ilə.

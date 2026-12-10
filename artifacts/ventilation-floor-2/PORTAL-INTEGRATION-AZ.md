# Havalandırma · portal inteqrasiyası — qəbul hesabatı

## Nəticə

Təchizat portalında **Əmlak → Havalandırma** əlavə olundu. 2-ci mərtəbə təmiz baza + 72 interaktiv nömrə ilə açılır. Fiziki BMS idarəetməsi bu mərhələdə yoxdur.

## Marşrutlar

| Marşrut | Ad |
|---------|-----|
| `/erp/ventilation/` | `erp:ventilation_floors` |
| `/erp/ventilation/floors/<floor_id>/` | `erp:ventilation_floor` |
| `/erp/ventilation/floors/<floor_id>/base.png` | `erp:ventilation_plan_image` |
| `/erp/ventilation/floors/<floor_id>/placements/` | `erp:ventilation_placement_save` |
| `/erp/ventilation/devices/<pk>/` | `erp:ventilation_device` |

## Koordinat mənbəyi

- `artifacts/ventilation-floor-2/build.py` transformları (L/C/R scale + offset + `y+=85`)
- Paket: `apps/property/data/ventilation/floor2_placements.json` + `floor-2-base.png`
- Gözlənilən say: **72** (sol 28 · mərkəz 13 · sağ 31)
- Köhnə `devices.json` (66) istifadə olunmur — `build.py` ilə uyğunsuzluq qeyd edildi və 72 qəbul edildi

## Rollar

| Əməliyyat | Kim |
|-----------|-----|
| Baxış / cihaz səhifəsi | `property.asset.view` və ya `space.view` (Təchizat / SERVICE_DESK) |
| Plan yerləşdirmə redaktəsi | **Admin** və ya açıq `ventilation.plan.edit` UserPermission |
| Redaktor sahibliyi | **Qərar açıqdır** — Management/Təchizat rəhbərinə default verilməyib |

## Dəyişən fayllar (əsas)

- `apps/property/models.py`, `ventilation.py`, `migrations/0013_*`, `0014_*`
- `apps/property/data/ventilation/*`, `management/commands/import_ventilation_floor2.py`
- `apps/erp/ventilation_views.py`, `urls.py`, `tests/test_ventilation_portal.py`
- `templates/erp/base.html`, `ventilation_*.html`
- `static/css/cp-ventilation-plan.css`, `static/js/cp-ventilation-plan.js`
- `apps/accounts/nav.py`, `apps/rbac/services.py`, `apps/core/portal_nav.py`

## Test əmri və nəticə

```bash
docker exec citypoint-synth-web-synth-1 python manage.py test apps.erp.tests.test_ventilation_portal --verbosity=2 --keepdb
```

**Nəticə:** 8/8 OK (import 72, təkrar import, Supply baxış, Supply save 403, Admin save, redaktə icazəsi, plansız mərtəbə, icazəsiz rol).

## İzolyasiya brauzer (synth `:3002`)

- Menyudan **Havalandırma** görünür
- Floor 2: **72** düymə
- **156** → Fankoil 156 · Sol
- **66** → Fankoil **AS 66** · Mərkəz
- **49** → Fankoil 49 · Sağ
- Geri / Plana qayıt `from=` ilə eyni `vs/vx/vy` bərpa edir
- Supply-də «Planı redaktə et» yoxdur
- Skrinşotlar: `browser-verify/portal-synth-*.png`

## Operator `:3001`

- Kod yüklənib (`reverse` işləyir), login OK, menyuda **Havalandırma** görünə bilər
- **Migration tətbiq olunmayıb:** `property.0013`, `0014`
- **Import edilməyib**

Qalan addımlar (operator DB-yə yazır):

```bash
docker exec citypoint-dev-web-1 python manage.py migrate property --noinput
docker exec citypoint-dev-web-1 python manage.py shell -c "from apps.rbac.services import seed_rbac_catalog; seed_rbac_catalog()"
docker exec citypoint-dev-web-1 python manage.py import_ventilation_floor2
docker restart citypoint-dev-web-1   # lazımdırsa
```

Sonra: Əmlak → Havalandırma → 2-ci mərtəbə.

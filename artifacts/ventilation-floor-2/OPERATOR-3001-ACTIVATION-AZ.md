# :3001 operator aktivləşdirmə — Havalandırma Floor 2

## Təsdiqlənmiş səbəb

1. **`property.0013` / `0014` tətbiq olunmamışdı** — `property_ventilationfloorplan` cədvəli yox idi; plan/import yox idi.
2. **`runserver --noreload` prosesi ~6 saat işləyirdi** — diskdəki `nav.py` / `urls.py` yaddaşa yüklənmirdi; təzə shell-də `nav_ventilation=True` olsa da brauzer menyusunda **Havalandırma** görünmürdü.
3. **Supply Head icazəsi problem deyildi** — `desk@citypoint.az` (`supply.head`) üçün `nav_ventilation=True` idi.
4. **`seed_rbac_catalog()` lazım deyildi** — baxış mövcud `property.asset.view` / `space.view` üzərindədir; kataloq-wide seed əlaqəsiz grant-ları dəyişə bilərdi. `ventilation.plan.edit` **verilmədi**.

## Faktiki addımlar

| Addım | Nəticə |
|-------|--------|
| Backup | `artifacts/ventilation-floor-2/backups/citypoint-dev-pg-20261207-164204.sql` (~896 MB, PostgreSQL dump header oxunaqlı) |
| Migrate | yalnız `property.0013`, `property.0014` → OK |
| Import əvvəl | Bina `CP`, mərtəbə **F02 id=7**, plan 0, cihaz 0 |
| Import sonra | plan 1, **72** cihaz — sol **28**, mərkəz **13**, sağ **31** |
| Təkrar import | dublikat yox; total 72 qalır |
| collectstatic | ventilation CSS/JS staticfiles-də mövcud |
| Restart | `docker restart citypoint-dev-web-1` (`SEED_DEMO=0` / `_noseed.override.yml`) |
| Seed | startup logda **`seed_demo` yoxdur** |

## Yoxlanılmış operator URL

http://localhost:3001/erp/ventilation/floors/7/

Menyu yolu: **Əmlak → Havalandırma → 2-ci mərtəbə (F02) → Planı aç**

## :3001 brauzer qəbulu

- Menyuda **Havalandırma** görünür (təzə sessiya, Supply Head `desk@citypoint.az`)
- Baza şəkli yüklənir; **72** düymə
- **156** (sol), **66 → AS 66** (mərkəz), **49** (sağ)
- Zoom/pan sonrası Geri eyni `vs/vx/vy` bərpa edir
- Refresh sonrası plan yenə açılır (72)
- Supply-də «Planı redaktə et» **yoxdur**
- Redaktor save/cancel: izolyasiya testlərində (`apps.erp.tests.test_ventilation_portal`, synth) artıq OK

Skrinşotlar:
- `browser-verify/portal-3001-floor2-full.png`
- `browser-verify/portal-3001-device-66.png`

## Status

**Operator portal (:3001) hazırdır** — normal menyu yolu uğurlu.

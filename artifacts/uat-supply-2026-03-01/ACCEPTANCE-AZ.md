# City Point ERP — Təchizat / Service Desk operator qəbul hesabatı

**İcra tarixi (sübut):** 2026-12-01  
**Kataloq adı:** `artifacts/uat-supply-2026-03-01/` (tarix qovluq adından götürülməyib — fayl/DB/screenshot `LastWriteTime` və `confirmed_at` 2026-12-01)  
**Run ID:** `60C8CD` (əsas sintetik) · gap bağlama: `5A9934`  
**Yerli texniki qəbul (portal):** **şərti hazır**  
**Dörd açıq boşluq (bu sprint):** **4/4 PASS**  
**İstehsalat hazırlığı:** **hazır deyil** (yalnız yerli/synth; prod mühiti yoxlanılmayıb)

---

## 1. Hökm

### 1.1 Dörd boşluq (ayrı hökm)

| # | Boşluq | Hökm |
|---|--------|------|
| 1 | WO material 10/6/4 + əl ilə anbar (brauzer) | **PASS** |
| 2 | Rezident «Yeni müraciət» brauzer yolu | **PASS** |
| 3 | WO material bildiriş deep-link | **PASS** (kod fix + brauzer retest) |
| 4 | Planlı baxış / PM inspection | **PASS** |

### 1.2 Bütün portal (ayrı hökm)

Operatorun günlük işi izolyasiya edilmiş `citypoint_synth` (`:3002`) mühitində əsas miqdar və icazə lövbərləri ilə keçir. Əvvəlki 17 targeted test + bu sprintin notify/PM testləri keçib. Aşağıdakı sahələr **hələ dərin UAT olunmayıb** — buna görə **yerli portal qəbulu şərti hazır** qalır; **istehsalat imzası ayrı** və bu run-da verilmir.

### 1.3 İstehsalat

**Hazır deyil.** Operator DB (`:3001` / `citypoint`) yalnız oxunub; deploy/smoke/prod UAT yoxdur.

---

## 2. Mühit təsdiqi

| Mühit | Host | DB | Rejim |
|------|------|-----|-------|
| Operator | `localhost:3001` | `citypoint` | **Yalnız oxu** |
| Sintetik qəbul | `localhost:3002` | `citypoint_synth` | Mutasiya / sintetik sənədlər |

Bağlantı (oxu, yazmadan əvvəl):
- `:3002` → `DATABASES['default']['NAME'] = citypoint_synth`, host `db`
- `:3001` → `citypoint`

Rollar (ayrı brauzer kontekstləri):
- Təchizat rəhbəri: `desk@citypoint.az` / `desk123` (`supply.head`)
- Adi SERVICE_DESK: `sd-ops@citypoint.az` / `ops123`
- Rəhbərlik: `manager@citypoint.az` / `manager123`
- Mühasib: `accountant@citypoint.az` / `accountant123`
- Rezident: `office@asbc.az` / `asbc123`

Supply qəbulu **Admin** ilə aparılmayıb. Service çağırışları yalnız fixture / oxu uzlaşma üçündür.

---

## 3. Əhatə (menyu / rol / axın)

### 3.1 Menyu inventarı (Təchizat rəhbəri — brauzer)

| Element | URL | Status |
|--------|-----|--------|
| Təchizat şöbəsi (landing) | `/erp/dashboards/supply/` | brauzer ✓ |
| Müraciətlər | `/erp/tickets/` | brauzer ✓ |
| Bildirişlər | `/erp/alerts/` | brauzer ✓ + deep-link retest |
| İş sifarişləri | `/erp/work-orders/` | brauzer ✓ |
| Texniki xidmət planları | `/erp/maintenance/plans/` (WO siyahısından) | brauzer ✓ (gap 4) |
| Sahələr | `/erp/spaces/` | HTTP/siyahı ✓ |
| Avadanlıqlar | `/erp/building-equipment/` | inventar (view) — **dərin UAT yox** |
| İnventarlar | `/erp/building-inventory/` | inventar (view) — **dərin UAT yox** |
| Rezident şirkətlər | `/erp/directory/residents/` | HTTP ✓ |
| Anbar | `/erp/warehouse/` | brauzer ✓ |
| Satınalma | `/erp/procurement/` | brauzer ✓ |
| Kargüzarlıq | `/erp/correspondence/` | inventar — **dərin UAT yox** |
| Daxili prosedurlar | `/erp/procedures/` | inventar — **dərin UAT yox** |
| SLA hesabat | `/erp/reports/sla/` | kart/link — **dərin UAT yox** |

### 3.2 Əvvəlki 17 targeted pass (prior sübut)

```text
apps.erp.tests.test_wo_material_fulfilment
apps.erp.tests.test_procurement_desk_ui
apps.procurement.tests.test_phase4423_goods_receipt.GoodsReceiptIntegrityTests
  .test_receipt_creates_missing_sku_warehouse_link_and_replay_is_safe
→ Ran 17 tests — OK
```

### 3.3 Test edilməyənlər / qalan əhatə (saxlanılıb)

- Avadanlıq / inventor dərin operator yolu
- Kargüzarlıq və qlobal arxiv (Management) fayl endirmə matrisi
- Brauzerdə tam RFQ UI (sətir bölgüsü + iki təchizatçı) — miqdar lövbəri əvvəl service ilə; RFQ brauzer yolu **qismən**
- Ticket UI-də aktiv WO olduqda «İş sifarişi yarat» düyməsinin gizlədilməsi (submit bloklanır; UX qalıq)
- Operator DB mutasiyası yoxdur

---

## 4. Dörd boşluq — icra cədvəli

### Gap 1 — WO material 10/6/4 + əl ilə anbar · **PASS**

| Sahə | Dəyər |
|------|--------|
| Rol | Təchizat rəhbəri (`desk`) |
| Sübut tipi | **Brauzer** (operator düymələri); service yalnız fixture/recon |
| Marşrut | `/erp/work-orders/WO-GAP-MAT-5A9934/` → Anbar «Material verilişləri» → satınalma qəbul → yenidən WO |
| Düymələr | **Planı təsdiqlə: Veriliş və alış hazırla**; **Çıxışı təsdiqlə**; alış yolu; **Anbarları əl ilə seç** / **Seçilmiş planı təsdiqlə** |
| Kodlar | WO `WO-GAP-MAT-5A9934`; issues `WX-1011` (6), `WX-1012`/`WX-1013` (2+2); PR `PR-1007`; RFQ `RFQ-1001`; PO `PO-1005`. Alt: `WO-GAP-ALT-5A9934` → `WX-1014` (`CLN-GAP-5A9934`), `WX-1015` (`REP-GAP-5A9934`), PR **0** |
| Gözlənilən | Plan 6 stok + 4 alış; təkrar refresh-də ikinci PR/issue yox; issue 6 sonrası fiziki 2; digər iş rezervi qalır; yekun 10 issued / 0 uncovered; alt 2 WX / 0 PR |
| Müşahidə | POST sonrası mesaj: `Veriliş: WX-1011 · Alış tələbi: PR-1007`; refresh-də təkrar PR yox; yekun recon: issued **10**, uncovered **0**, PR **1** (`PR-1007`), issues 3. Alt: 2 anbar sənədi, 0 PR |
| Screenshot | `25-wo-gap-mat-final.png`, `26-wo-gap-alt.png` |

### Gap 2 — Rezident «Yeni müraciət» · **PASS**

| Sahə | Dəyər |
|------|--------|
| Rol | Rezident (`office@asbc.az`), ayrıca kontekst |
| Sübut tipi | **Brauzer** (login → Yeni müraciət → submit) |
| Marşrut | `/login/` → portal → **Yeni müraciət** → POST → ticket detal |
| Diaqnoz | Əvvəlki run-da uğursuzluq loginə düşmə / sessiya ilə bağlı idi; bu run-da təzə sessiya ilə keçdi (kod dəyişikliyi tələb olunmadı) |
| Kodlar | `TK-1051` · şirkət **ASBC** · sahə `CP-F08-OFF-801` · növbə `Texniki növbə` · kateqoriya Texniki · status `sent` |
| Gözlənilən | Təsdiq + ticket kodu; Supply/texniki növbədə görünür; təkrar submit əlavə ticket yaratmır |
| Müşahidə | Tək `TK-1051`; Supply tərəfdə görünür (`08-supply-ticket.png`) |
| Screenshot | `06-resident-new-request.png`, `07-resident-after-create.png`, `08-supply-ticket.png` |

### Gap 3 — WO bildiriş deep-link · **PASS**

| Sahə | Dəyər |
|------|--------|
| Rol | Alıcı: Təchizat rəhbəri (`desk`); hadisə: `warehouse.issue.confirm.{id}` |
| Sübut tipi | **Brauzer** klik + unit test; canlı server restart tələb olundu (stale process köhnə list URL verirdi) |
| Marşrut | `/erp/alerts/` → bildiriş klik → `/erp/work-orders/WO-GAP-MAT-5A9934/` |
| Düymə / link | Görünən: **Material WO-ya verildi: WX-1013** |
| Kod / fix | `apps/comms/links.py` — `warehouse.issue.confirm` → WO detal (`can_view_work_order`); əks halda siyahı fallback. Ticket FK olan köhnə qeydlər (`WX-1006` və s.) ticket detalında qalır |
| Gözlənilən | Konkret WO detal; ticket-məqsədli bildirişlər ticketə; icazə yoxdursa list, məxfi məlumat açıqlanmadan |
| Müşahidə | `href=/erp/work-orders/WO-GAP-MAT-5A9934/`; klik sonrası WO detal. Ticket-linked `WX-1006` → `/erp/tickets/TK-UATSD-14314A/` |
| Screenshot | `20-notify-alerts-wx1013.png`, `20-notify-wx1013-wo-detail.png` |
| Test | `apps.comms.tests.test_warehouse_issue_notify_link` |

### Gap 4 — Planlı baxış · **PASS**

| Sahə | Dəyər |
|------|--------|
| Rol | Təchizat rəhbəri; view-only: adi SD (`sd-ops`) |
| Sübut tipi | **Brauzer** (yaratma / generate / confirm); HTTP deny ops yazıları üçün; fixture: BuildingAsset `GAP-PM-AHU-5A9934` |
| Marşrut | `/erp/work-orders/` → **Texniki xidmət planları** → **Yeni plan** → **Vaxtı çatmışlardan WO yarat** → `/erp/work-orders/WO-1003/` → **Baxışı təsdiqlə** |
| Kodlar | Plan `GAP-PM AHU filter 5A9934` (pk=1); WO `WO-1003`; Inspection pk=1 |
| Gözlənilən | Linked plan+WO; confirm actor/time; təkrar generate duplicate yaratmır; view-only yazmır |
| Müşahidə | Mesaj: `PM generasiya: yoxlanıldı 1, yaradıldı 1`; confirm: `Baxış təsdiqləndi.` · `təsdiqlənib 1 Dekabr 2026, 17:46 (Təchizat)`; `confirmed_by=desk` @ `2026-12-01 13:46:23+00`. Təkrar generate: `yaradıldı 0, keçildi 1` (hələ 1 WO / 1 inspection). Ops: UI-də Yeni plan/generate/Redaktə yox; POST → dashboard, delta 0 |
| Screenshot | `22-pm-plans-after-generate.png`, `23-pm-wo1003-confirmed.png`, `24-pm-ops-readonly.png` |
| Test | `apps.erp.tests.test_maintenance_plans_ui` |

---

## 5. Əvvəlki operator səyahətləri (qısa, `60C8CD`)

- Landing / Geri / duplicate WO mesajı — brauzer ✓  
- Partial PO kartı parity — HTTP ✓  
- SKUWarehouse qəbul + replay — service ✓  
- 50/30/20 satınalma + issue 5 — service/brauzer ✓  
- Maliyyə `SIN-1001` / commitment — brauzer + service ✓  
- Orphan WO adi SD 404 — brauzer ✓  

(Ətraflı lövbərlər əvvəlki §4–5 ilə eyni; bu sprintdə təkrarlanmayıb.)

---

## 6. Qüsurlar və düzəlişlər

### 6.1 Bu gap-sprintində düzəldildi

1. **Material WO bildirişi ümumi `/erp/work-orders/` açırdı**  
   - Səbəb: `notification_target_url` issue→WO deep-link vermirdi.  
   - Fayl: `apps/comms/links.py`  
   - Retest: brauzer WX-1013 → `WO-GAP-MAT-5A9934`; unit testlər OK.  
   - Qeyd: canlı `web-synth` prosesi köhnə kod saxlaya bilər — restart sonrası UI düzgün.

### 6.2 Targeted testlər (gap sprint)

```text
docker compose -f bin/dev/docker-compose.synth.yml exec -T web-synth \
  python manage.py test \
  apps.comms.tests.test_warehouse_issue_notify_link \
  apps.erp.tests.test_maintenance_plans_ui \
  --verbosity=1 --keepdb
```

**Nəticə:** `Ran 5 tests in 10.925s` — **OK**

### 6.3 Qalan (portal səviyyəsində, 4 boşluqdan kənar)

| # | Təsir | Problem | Status |
|---|-------|---------|--------|
| 1 | Aşağı | Ticket-də aktiv WO olsa belə «İş sifarişi yarat» görünür (submit bloklanır) | açıq UX |
| 2 | Aşağı | Seed Unicode `F??r??a` UI-də (məhsul bug-u deyil) | harness |
| 3 | Orta | Avadanlıq/inventor/kargüzarlıq dərin UAT | untested |
| 4 | Orta | Tam RFQ brauzer sətir UI | qismən |

---

## 7. Ekran görüntüləri

Yol kökü: `artifacts/uat-supply-2026-03-01/`

| Fayl | Məzmun |
|------|--------|
| `01`–`05` | Landing / Geri / dark (əvvəlki) |
| `06`–`08` | Rezident yeni müraciət + Supply ticket |
| `20-notify-alerts-wx1013.png` | Alerts: WX-1013 href → WO detal |
| `20-notify-wx1013-wo-detail.png` | Klik sonrası WO detal |
| `22-pm-plans-after-generate.png` | PM plan siyahısı |
| `23-pm-wo1003-confirmed.png` | Baxış təsdiqi |
| `24-pm-ops-readonly.png` | Adi SD — yazı düymələri yox |
| `25-wo-gap-mat-final.png` | Material WO yekun |
| `26-wo-gap-alt.png` | Alt anbar WO |

---

## 8. Sübut tipi xülasəsi

- **Brauzer:** gap 1–4 operator düymələri/klikləri; resident create; notify click; PM create/generate/confirm; ops read-only UI  
- **HTTP/service:** fixture asset; recon miqdarlar; ops POST deny (yazı yox); əvvəlki partial/SKU/AP lövbərləri  
- **Django test:** 17 prior + 5 gap = targeted OK

---

## 9. Ayrı hökmər (yekun)

| Sual | Cavab |
|------|-------|
| Dörd boşluq | **4/4 PASS** (2026-12-01 icra) |
| Yerli portal qəbul (`citypoint_synth`) | **Şərti hazır** — boşluqlar bağlı; dərin inventar/RFQ/UX qalıqları açıq |
| İstehsalat hazırlığı | **Hazır deyil** |

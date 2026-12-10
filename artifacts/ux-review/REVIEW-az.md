# Satınalma iş masası — tətbiq hesabatı

**Ekran:** `/erp/procurement/` (`erp:procurement`)  
**Rol:** Təchizat (Supply Desk)  
**Mühit:** sintetik `:3002` (operator `:3001` yazılmayıb)

---

## 1. Dəyişən fayllar

| Fayl | Rol |
|------|-----|
| `apps/erp/procurement_desk.py` | Alış mərkəzli növbə/aksiya kontekstı |
| `apps/erp/procurement_views.py` | `ProcurementListView` desk kontekstinə keçirildi |
| `templates/erp/procurement.html` | Təsdiqlənmiş iş masası şablonu |
| `static/css/cp-procurement.css` | Scoped vizual (Anbar paleti; digər portallara toxunmur) |
| `apps/erp/tests/test_procurement_desk_ui.py` | Birbaşa təsir olunan UI testləri |

Canlı Anbar şablonları və digər rol portalları dəyişməyib.

---

## 2. Operator marşrutları

| Əməliyyat | Marşrut |
|-----------|---------|
| İş masası | `/erp/procurement/` |
| Yeni satınalma tələbi | `/erp/procurement/prs/new/` |
| Təklifləri daxil et | RFQ detal və ya PR detal |
| Rəhbər təsdiqi (oxu) | `/erp/procurement/pending-approvals/?kind=commitment` |
| Sifarişi rəsmiləşdir | `/erp/procurement/ready-to-issue/` |
| Qəbulu qeyd et | `/erp/procurement/pos/<PO>/` (yalnız açır; qəbul POST deyil) |
| Təchizatçılar | `/erp/procurement/suppliers/` |

Növbə filtrı: `?queue=quotes|mgmt|receive` · seçim: `?pr=` · mobil detal: `&detail=1`.

---

## 3. Testlər

```text
docker compose exec -T web python manage.py test \
  apps.erp.tests.test_procurement_desk_ui \
  apps.procurement.tests.test_phase4423_goods_receipt.GoodsReceiptIntegrityTests.test_both_ui_entry_points_receive \
  --verbosity=1 --keepdb
```

**Nəticə:** 5 test — OK  
**Niyə:** desk növbə/42–50/axtarış/oxu-rejim + siyahı POST qəbulunun geriyə uyğunluğu.

---

## 4. Brauzer müşahidəsi (`:3002`, desk@citypoint.az)

- Hero + «Yeni satınalma tələbi» + üç növbə kartı (vahid: **alış**)
- 42/50 qutu; A 30/30; B 12/20; qalan 8 → `PO-SYN-B`
- «Qəbulu qeyd et» → PO detalında qəbul formu (GET; stok dəyişmir)
- Uşaq PO axtarışı (`PO-SYN-B`) ana PR-i açır
- Boş axtarış: «Uyğun alış tapılmadı»
- Mobil 390px: detal `detail=1`; «Siyahıya qayıt» növbəni saxlayır
- Qaranlıq rejim yoxlanılıb

---

## 5. Ekran görüntüləri

- `artifacts/ux-review/procurement-live-desktop.png`
- `artifacts/ux-review/procurement-live-partial.png`
- `artifacts/ux-review/procurement-live-mobile.png`
- `artifacts/ux-review/procurement-live-dark.png`

---

## 6. Dizayndan qalan fərqlər

- Ödəniş bloku göstərilmir (səlahiyyətli Finance məlumatı olmadan «Ödənilib» yazılmır).
- Siyahı POST qəbulu backend-də saxlanılıb (köhnə testlər), UI artıq qəbulu PO detalına yönəldir.
- Köhnə PR proses təsdiqi təkrar gətirilməyib; Rəhbərlik qərarı hubdadır.

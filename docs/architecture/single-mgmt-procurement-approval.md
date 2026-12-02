# Satınalmada bir rəhbərlik təsdiqi

**Qayda versiyası:** `single_mgmt_approval_v1`  
**Tarix:** 2026-12-01

## Operator axını

1. Təchizat rəisi əl ilə PR yaradır → status `submitted`, **`procurement.pr` yaranmır**.
2. PR detalında **Qiymət sorğusu yarat** → RFQ / qiymət toplama / mükafat.
3. PO buraxılışı cəhdi qiymətli şərtlərdə `procurement.commitment` növbəsinə düşür.
4. Rəhbərlik **Satınalma təsdiqləri** kartında bir alış qərarı verir (təchizatçı, miqdar, qiymət, yekun; bölünmüş alışda paylar eyni sorğuda).
5. Təsdiqdən sonra PO buraxılır; qəbul və AP faktura mövcud yolla gedir.
6. Mühasib uyğun PO + qəbul + RECOGNIZED faktura üzrə **Öhdəlik üzrə ödəniş qeyd et** — ikinci `finance.supplier_payment` sorğusu **yoxdur**, yalnız istifadə edilməmiş hədd daxilində.

## Keçid (tarixi qərarlar)

| Vəziyyət | Davranış |
|----------|----------|
| Yeni əl ilə / low-stock / WO / reorder PR | Proses AR yoxdur; RFQ `submitted`-də mümkündür |
| Köhnə gözləyən `procurement.pr` | Hubda **Tarixi PR proses** filtrində qalır; qərar verilə bilər |
| Rədd edilmiş PR | Avtomatik yenidən açılmır |
| Köhnə təsdiqlənmiş `procurement.commitment` (`grants_payment_authority` yox) | Ödəniş üçün əvvəlki `finance.supplier_payment` yolu |
| Yeni commitment (`rule_version=single_mgmt_approval_v1`) | Ödəniş səlahiyyəti eyni təchizatçı həddinə bağlıdır |

## Audit

- Proses və öhdəlik `ApprovalRequest` tarixçəsi saxlanılır.
- Settlement bank ref + unposted JE + `payment_consumed` öhdəlik payload-unda.
- Təkrar bank ref və digər təchizatçının həddindən istifadə bloklanır.

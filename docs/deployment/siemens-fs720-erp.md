# Siemens Cerberus PRO FS720 hadisələrinin ERP-də göstərilməsi

Jurnal **Təhlükəsizlik → Cihazlar → Siqnalizasiya** menyusunda yerləşir. İlk səhifədə hadisələr təxminən 10 saniyədən bir yenilənir. Jurnal panelin göndərdiyi hadisələri vaxtı, detektor və ya zona ünvanı, mərtəbə, ofis və mesajla göstərir. ERP monitorinq ekranı kimi işləyir. Panelin idarə olunması və binanın yanğın prosedurları mühafizə otağındakı təsdiqlənmiş sistemlə aparılır.

## Paneldən məlumatın alınması

1. Siemens servisindən panelin dəqiq modelini, proqram təminatı versiyasını, BACnet inteqrasiyasının aktivliyini və üçüncü tərəf üçün lisenziya tələbini təsdiqlədin. Binada artıq BMS varsa, həmin sistemin hadisə ixracını da yoxlayın.
2. Nümunə alarmda ötürülən obyekt ünvanını və panel mesajını kağız çıxarışı ilə tutuşdurun. Hər hadisə üçün detektor və ya zona ünvanı dəqiqləşdirilməlidir. Mərtəbə və ofis ayrıca gəlmirsə, şlüzdə ünvanı servis tərəfindən təsdiqlənmiş mərtəbə və ofis siyahısına uyğunlaşdırın. Naməlum məkan sahələrini boş saxlayın.
3. Servis tərəfindən təsdiqlənmiş yalnız oxuma interfeysindən məlumat alan yerli şlüzü aşağıdakı ERP girişinə bağlayın. Paneldə və ya printerdə dəyişiklik sahə yoxlamasından və müvafiq təsdiqdən sonra qiymətləndirilir. Quraşdırılmış printerin həqiqətən RS232 istifadə edib-etmədiyini servis yoxlaya bilər.

[Siemens FS720 texniki vərəqi](https://sid.siemens.com/api/khub/documents/ajWgrzafLW_5JUsqsvPaSA/content) · [Siemens BACnet uyğunluq sənədi](https://bacnetinternational.net/catalog/manu/siemens/PICS_A6V10370670_k_en_--.pdf) · [Siemens printer modulu sənədi](https://sid.siemens.com/api/khub/documents/9fBhN6P~3hhvmVseYCKivA/content)

## Şlüzün ERP-yə göndərişi

ERP-də `python manage.py migrate security_portal` ilə sxemi yeniləyin. ERP xidmətinin mühitində `FIRE_ALARM_INGEST_TOKEN` üçün ayrıca təsadüfi məxfi açar təyin edin, xidməti yenidən başladın və həmin açarı şlüzə təhlükəsiz kanalla verin. ERP girişini daxili şəbəkədə HTTPS üzərindən şlüzün ünvanına açın.

`POST /security/fire-alarms/ingest/` sorğusuna `Content-Type: application/json` və `Authorization: Bearer <məxfi-açar>` başlıqlarını əlavə edin.

```json
{
  "external_id": "fs720-panel-1:event-42",
  "event_type": "alarm",
  "occurred_at": "2026-11-30T10:15:32+04:00",
  "panel": "Mühafizə otağı",
  "point_address": "L1/042",
  "floor": "7",
  "office": "704",
  "message": "Tüstü detektoru"
}
```

- `event_type` üçün `alarm`, `fault` və `restore` qəbul edilir. Yalnız mənbədə təsdiqlənən hadisə növlərini göndərin.
- `occurred_at` hadisənin paneldə qeydə alındığı vaxtdır. ISO 8601 formatında UTC fərqini daxil edin.
- `external_id` hər hadisə üçün sabit və panellər üzrə unikal olmalıdır. Eyni hadisə eyni məlumatla yenidən gələndə ERP `200`, ilk göndərişdə `201`, eyni identifikatora fərqli məlumat gələndə isə `409` qaytarır. ERP ilə əlaqə kəsiləndə şlüz hadisələri yerli növbədə saxlamalı və əlaqə bərpa olunanda eyni identifikatorla təkrar göndərməlidir.
- `floor`, `office` və `message` məlum deyilsə, buraxıla bilər. Alarm üçün `point_address` tələb olunur. Mənbə zona ünvanı verirsə, həmin ünvanı göndərin.
- Paneldən uğurlu oxumanı təsdiqləmək üçün şlüz eyni ünvana hər 30 saniyədə bir `{"type":"heartbeat"}` göndərə bilər. Paneldən informasiya alına bilməyəndə göndərişi dayandırın. Son təsdiqlənmiş oxumadan 90 saniyə keçəndə jurnal əlaqənin təsdiqlənmədiyini göstərir.

## Sahə yoxlaması

Servislə razılaşdırılmış sınaqda eyni hadisəni paneldə, printerdə və ERP-də müqayisə edin. Ünvanı, mərtəbəni, ofisi və saatı yoxlayın. Şlüzlə ERP arasındakı əlaqənin dayanması və bərpası zamanı statusun dəyişdiyini, növbədəki hadisələrin gəldiyini və təkrarın ikinci sətir yaratmadığını yoxlayın.

# 2-ci mərtəbə · Ventilyasiya planı — vizual qəbul hesabatı

**Status:** Review üçün hazırdır (portal / operator DB toxunulmayıb)  
**Preview:** [http://127.0.0.1:8765/preview.html](http://127.0.0.1:8765/preview.html)  
**Fayllar:** `artifacts/ventilation-floor-2/` (`preview.html`, `base.png`, `devices.json`)

## Nəticə

Üç mənbə (L→C→R) bir kompozitə yığılıb: ağ fonda memarlıq xətti, fankoil nömrələri ayrıca kliklənən düymələrdir. Açılışda bütün mərtəbə görünür; detal açılıb bağlananda zoom/pan saxlanır.

## Cihaz sayları

| Bölmə | Marker | ID aralığı |
|-------|--------|------------|
| Sol (`l2.bmp`) | **28** | 151–178 |
| Mərkəz (`2.bmp`) | **13** | 62–74 (orijinal AS etiketi) |
| Sağ (`r2.PNG`) | **25** | 47–52, 59–61, 409–424 |
| **Cəmi / unikal** | **66 / 66** | dublikat yoxdur |

## Brauzer yoxlaması

| Yoxlama | Nəticə |
|---------|--------|
| Sol klik → detal | **156** → «Fankoil 156 · 2-ci mərtəbə» · mənbə l2.bmp |
| Mərkəz klik → detal | **71** → «Fankoil 71 · 2-ci mərtəbə» · AS 71 |
| Sağ klik → detal | **421** → «Fankoil 421 · 2-ci mərtəbə» · mənbə r2.PNG |
| L–C tikiş yaxınlığı | **169** → düzgün detal |
| C–R tikiş yaxınlığı | **416** → düzgün detal |
| Desktop «Plana sığdır» | OK |
| 390px mobil: fit / zoom / pan / detal | OK (160 detal təsdiqləndi) |

## Skrinşotlar

- Tam mərtəbə: `browser-verify/desktop-fit.png`, `browser-verify/full-floor.png`
- L–C tikiş: `browser-verify/browser-seam-LC.png`, `seam-1-closeup.png`
- C–R tikiş: `browser-verify/browser-seam-CR.png`, `seam-2-closeup.png`
- Mobil 390px: `browser-verify/mobile-390-fit.png`, `mobile-390-zoomed.png`, `mobile-390-detail-160.png`
- Detal nümunəsi: `browser-verify/detail-156.png`

## Sahib təsdiqi tələb olunan məqamlar

1. **L–C tikişi** — avtomatik uyğunluq etibarsızdır (NCC ~0.02). Sol CAD (yaşıl/bənövşəyi) ilə mərkəz narıncı sxem eyni üslubda deyil; uydurma divar çəkilməyib. Panellər yuxarı kənara hizalanıb, 12px trim tətbiq edilib. **Tikiş xətti ~ x = 688 px.**
2. **C–R tikişi** — NCC mənfi/zəif. Mərkəz (AS) ilə sağ boz CAD memarlıq davamı vermir. **Tikiş xətti ~ x = 1917 px.**
3. **Sağ panel inventar** — 25 marker yerləşdirilib; mənbədə gözlənilən ~31 etiketə çatmır (məs. 53–58 görünmədi / oxunmadı). Etiket uyğunluğu təsdiq gözləyir.
4. **Qeyri-müəyyən etiketlər (UI-də «?»):** **50, 51, 52** — oxuma/uyğunluq şübhəlidir.
5. **Təmizlik qalıqları** — mavi fankoil ikonları və çap nömrələri əsasən silinib; bəzi mövqelərdə (xüsusən solda) memarlıq «X» / şaft nişanları və ya zəif mürəkkəb qalıqları qala bilər. Digər mavi memarlıq xətləri qəsdən saxlanılıb.

## Texniki qeyd

Yerləşdirmə `devices.json`-dadır; baza `base.png`-dir. Portal şablonlarına və operator bazasına dəyişiklik edilməyib.

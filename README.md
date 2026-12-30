# Resmî Gazete okuması

Resmî Gazete'nin **taranmış PDF** olarak yayımladığı maddelerini her gün otomatik okuyan ve metni
JSON olarak yayımlayan küçük bir iş. Yargı ilanları, Cumhurbaşkanı kararları, kurul kararları ve
ekli cetveller sitede çoğunlukla yalnız görüntü olarak bulunur: metni seçilemez, aranamaz.

> **Bu metin resmî değildir.** Görüntüden makineyle okunur ve hata içerebilir. Özellikle sayılar,
> tarihler ve tablolar, alıntılanmadan önce [resmigazete.gov.tr](https://www.resmigazete.gov.tr)
> adresindeki PDF ile karşılaştırılmalıdır. Bu depo Cumhurbaşkanlığı ya da Resmî Gazete ile
> bağlantılı değildir.

Metni [Legaluga](https://legaluga.com)'nın `resmi_gazete_getir` aracı kullanır. Okuma ayrı bir
yerde yapılır, çünkü Legaluga'nın çalıştığı Cloudflare Workers'ta görüntü okuma çalıştırılamaz.

## Nasıl çalışır

1. İş akışı günde beş kez çalışır ([oku.yml](.github/workflows/oku.yml)) ve son dört günün
   sayfalarına bakar. Mükerrer sayılar da dahildir.
2. Daha önce okunmamış PDF maddeleri indirir. Okunmuş bir maddenin PDF'i sitede değiştiyse
   (boyut ya da değişiklik tarihi) onu yeniden okur.
3. Her sayfayı görüntüye çevirir ve iki ayrı dil modeliyle okur.
4. Sonucu o günün Release'ine yükler. Etiket `rg-YYYYAAGG` biçimindedir.

Web sayfası (HTM) olarak yayımlanan maddeler okunmaz; onların metni sitede zaten vardır. 300
sayfadan uzun ya da 30 MB'tan büyük PDF'ler de okunmaz, çünkü Legaluga bunları açmaz; dizinde
`atlandi` olarak görünürler.

## Yayımlanan dosyalar

Her günün Release'inde bir `dizin.json` ve okunan her madde için bir `<kimlik>.json` bulunur.
Kimlik, resmî adresteki dosya adıdır: `20261231-26`, mükerrer sayıda `20261229M1-3`.

```text
https://github.com/hasanimer/legaluga-resmi-gazete-okuma/releases/download/rg-20261231/20261231-26.json
```

### Madde dosyası

| Alan | Anlamı |
|---|---|
| `surum` | Biçimin sürümü (şu an `1`) |
| `kimlik`, `kaynak_url` | Maddenin kimliği ve resmî PDF adresi |
| `pdf_sha256`, `pdf_boyut` | Okunan PDF'in özeti ve bayt boyutu. Özet, elinizdeki PDF'inkiyle aynı değilse metni kullanmayın |
| `okundu_at` | Okuma zamanı (UTC) |
| `arac`, `okumalar` | Kullanılan program ve iki okumanın ayarı |
| `sayfalar[].sayfa` | Sayfa numarası (1'den başlar) |
| `sayfalar[].metin` | Birinci okumanın metni; satırlar korunur, satır sonunda bölünen sözcük birleştirilir |
| `sayfalar[].uyum` | İki okumanın sözcük uyumu (0-1). Düşükse sayfa kötü okunmuştur |
| `sayfalar[].farklar` | İki okumanın ayrıldığı sayılar: `[baş, son, öteki]` |

`farklar` içindeki `metin[baş:son]` kuşkulu sayıdır, `öteki` ikinci okumanın gördüğüdür.
İkincisi orada sayı görmediyse `öteki` boştur; birincisi görmediyse `baş` ile `son` eşittir.

**Farkın olmaması sayının doğru olduğunu göstermez.** İki okuma aynı yanlışta birleşebilir.

### dizin.json

`maddeler`, günün PDF maddelerini kimlikleriyle listeler. `durum` değerleri:

| Durum | Anlamı |
|---|---|
| `okundu` | Metin yayımlandı. Kayıtta sayfa ve kuşkulu sayı adedi, PDF'in ve madde dosyasının özeti bulunur |
| `hata` | İndirilemedi ya da okunamadı; sonraki çalıştırmada yeniden denenir |
| `atlandi` | Kapsam dışı (çok büyük) ya da bir gün boyunca işlenemedi; yeniden denenmez |

## Okuma ayarı

Ayar 31.12.2026 sayısından seçilen 11 sayfada (195 sayı, yaklaşık 2.800 sözcük) 16 seçenek
denenerek belirlendi. Doğru yanıt olarak seçeneklerin çoğunluğunun okuduğu değer alındı; bu bir
insan denetimi değildir, yalnız seçenekleri sıralamaya yarar.

| Seçenek (`tur+eng`) | Çoğunluktan ayrılan sayı | Eksik sözcük |
|---|---:|---:|
| `tessdata_best`, 400 dpi (**birinci okuma**) | 9 | 12 |
| `tessdata_fast`, 400 dpi (**ikinci okuma**) | 13 | 17 |
| `tessdata_best`, 300 dpi | 16 | 7 |
| `tessdata_best`, 600 dpi | 18 | 47 |
| `tessdata_best`, 200 dpi | 20 | 22 |
| `tessdata_fast`, 300 dpi | 22 | 22 |

İkinci okuma için denenen yedi seçenek içinde, birincinin çoğunluktan ayrıldığı sayıların
tamamını yalnız bu seçenek işaretledi.
Yalnız `tur` modeli "%" işaretini daha çok yanlış okudu.

Aynı ayarla 31.12.2026 sayısının 18 maddesi (288 sayfa) okundu. İki okumanın uyumu ortanca olarak
%97,9 çıktı; 12 sayfada %80'in altında kaldı. Bunlar küçük puntolu form ve cetvellerdir. Toplam
643 sayı kuşkulu olarak işaretlendi. GitHub'ın çalıştırıcısında bir sayfa yaklaşık 5 saniye sürer.

## Çalıştırma

Yalnız Python 3 standart kitaplığı kullanılır; okumak için `poppler` ve `tesseract` gerekir.

```sh
python3 -m unittest discover -s tests -v      # testler, ağa çıkmaz

python3 scripts/oku.py planla --gun 31.12.2026 --gun-sayisi 1 \
  --onceki onceki --plan plan.json --gecikme gecikme.txt
python3 scripts/oku.py oku --plan plan.json --onceki onceki --cikti cikti \
  --modeller modeller --gecikme gecikme.txt
```

`modeller/` klasörüne [oku.yml](.github/workflows/oku.yml) içindeki "Dil modellerini al" adımının
indirdiği dört dosya konur; özetleri [scripts/modeller.sha256](scripts/modeller.sha256)
dosyasındadır.

**Eski günleri okutmak:** Actions sekmesinde "Resmî Gazete okuması" iş akışını elle başlatın, son
günü ve gün sayısını (en çok 31) yazın. Bir çalıştırma 100 dakikadan sonra yeni maddeye başlamaz;
kalan maddeler için aynı girdilerle yeniden başlatın.

## Bir şey ters giderse

- Tek bir maddenin okunamaması işi durdurmaz; ötekiler yayımlanır, o madde sonraki çalıştırmada
  yeniden denenir.
- Bir madde ya da gün sayfası bir günden uzun süredir okunamıyorsa çalıştırma kırmızı biter.
- Release'teki bir günü silmek o günü baştan okutur (son dört gün içindeyse kendiliğinden).

## Lisans

Kod [MIT](LICENSE) lisanslıdır. Metinler Resmî Gazete'nindir; resmen yayımlanan mevzuat ve yargı
kararlarının çoğaltılması 5846 sayılı Kanun'un 31. maddesine göre serbesttir.

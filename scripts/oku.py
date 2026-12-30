#!/usr/bin/env python3
"""Resmî Gazete'nin taranmış PDF maddelerini okur ve metni JSON olarak yazar.

Her sayfa iki ayrı ayarla okunur (Tesseract). Yayımlanan metin birinci okumadır; iki okumanın
ayrıldığı sayılar `farklar` alanında yeriyle bildirilir. İki okuma aynı yanlışta birleşebilir:
metin hiçbir zaman kesin sayılmaz, resmî PDF esastır.

Komutlar (ağa çıkan yalnız `planla` ve `oku`dur; ikisi de GitHub jetonu istemez):
  planla  Gün sayfalarını okur, okunacak maddeleri plan.json'a yazar.
  oku     Plandaki PDF'leri indirir, okur; cikti/<gün>/ altına madde dosyalarını ve dizin.json'u
          yazar.

Yalnız Python standart kitaplığı; pdftoppm, pdfinfo (poppler) ve tesseract dışarıdan çağrılır.
Okunamayan madde ya da gün komutu durdurmaz; bir günden uzun süredir okunamıyorsa --gecikme
dosyasına yazılır ve iş akışının son adımı bunu hata olarak bildirir.
Çıkış kodları: 0 başarı, 64 kullanım hatası.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

SURUM = 1
KOK = "https://www.resmigazete.gov.tr"
SUNUCU = "www.resmigazete.gov.tr"
ISTEMCI = "Mozilla/5.0 (compatible; pdf-okuma/1.0)"
TURKIYE = timezone(timedelta(hours=3))

AZAMI_MUKERRER = 10
AZAMI_HTML = 3 * 1024 * 1024
# Legaluga daha büyük PDF'i açmaz (resmi-gazete.ts: MAKS_PDF_BAYT, MAKS_PDF_SAYFA); okunmaz.
AZAMI_PDF = 30_000_000
AZAMI_SAYFA = 300
AZAMI_FARK_UZUNLUGU = 40
ZAMAN_ASIMI_S = 60
ARAC_ZAMAN_ASIMI_S = 300
ISTEK_ARASI_S = 0.5
COZUNURLUK = 400
# Bu süreden uzun süredir okunamayan madde hata olarak bildirilir.
GECIKME_SINIRI = timedelta(hours=24)

KIMLIK = re.compile(r"^[0-9]{8}(?:M[0-9]{1,2})?-[0-9]{1,4}$")
SAYI_KIMLIGI = re.compile(r"^([0-9]{4})([0-9]{2})([0-9]{2})(?:M[0-9]{1,2})?$")
MADDE_YOLU = re.compile(
    r"^/eskiler/[0-9]{4}/[0-9]{2}/(([0-9]{8}(?:M[0-9]{1,2})?)-[0-9]{1,4})\.pdf$", re.I
)
BAGLANTI = re.compile(r"""<a\b[^<>]{0,600}?\bhref\s*=\s*["']([^"'<>]{1,300})["']""", re.I)


# İki okuma aynı görüntüyü iki ayrı modelle okur. Seçim ölçümle yapıldı (README "Okuma ayarı"):
# 400 dpi ve "best" en az sayı hatası veren ayar, "fast" onun hatalarını en iyi yakalayan eştir.
BIRINCI = "tessdata_best"
IKINCI = "tessdata_fast"
DILLER = "tur+eng"  # yalnız tur ile "%" işareti daha çok yanlış okunuyor


class IndirmeHatasi(Exception):
    """Kaynak yanıt vermedi ya da beklenmeyen bir yanıt verdi; sonraki çalıştırmada yinelenir."""


class OkumaHatasi(Exception):
    """PDF işlenemedi."""


class KapsamDisi(OkumaHatasi):
    """PDF, Legaluga'nın açtığından büyük; yeniden denenmez."""


def simdi_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def an(metin: str) -> datetime:
    return datetime.strptime(metin, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------------------------
# Ağ


class _Yonlendirme(urllib.request.HTTPRedirectHandler):
    """Yönlendirme izlenmez: kaynak sabit bir adrestir, başka yere giden yanıt hatadır."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_ACICI = urllib.request.build_opener(_Yonlendirme)


def adres_denetle(url: str) -> None:
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or p.netloc != SUNUCU or not p.path.startswith("/eskiler/"):
        raise IndirmeHatasi(f"İzin verilmeyen adres: {url}")


def istek(url: str, sinir: int, yontem: str = "GET") -> tuple[bytes, dict[str, str]] | None:
    """Yanıt gövdesi ve üst bilgileri; 404 None. Geçici hatalar üç kez denenir."""
    adres_denetle(url)
    son: Exception | None = None
    for deneme in range(3):
        if deneme:
            time.sleep(5 * deneme)
        try:
            r = urllib.request.Request(url, method=yontem, headers={"User-Agent": ISTEMCI})
            with _ACICI.open(r, timeout=ZAMAN_ASIMI_S) as yanit:
                ust = {k.lower(): v for k, v in yanit.headers.items()}
                govde = b"" if yontem == "HEAD" else yanit.read(sinir + 1)
            if len(govde) > sinir:
                raise KapsamDisi(f"Dosya {sinir} bayttan büyük")
            beklenen = ust.get("content-length")
            if yontem != "HEAD" and beklenen and beklenen.isascii() and beklenen.isdigit():
                if int(beklenen) != len(govde):
                    raise IndirmeHatasi("Dosya eksik indi")
            return govde, ust
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 404:
                return None
            son = IndirmeHatasi(f"HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, OSError, IndirmeHatasi) as e:
            son = e
    raise IndirmeHatasi(f"{url}: {son}")


# --------------------------------------------------------------------------------------------
# Gün sayfası


def sayi_kimligi(gun: date, mukerrer: int = 0) -> str:
    return f"{gun:%Y%m%d}" + (f"M{mukerrer}" if mukerrer else "")


def gun_adresi(sayi: str) -> str:
    m = SAYI_KIMLIGI.match(sayi)
    if not m:
        raise ValueError(f"Geçersiz sayı kimliği: {sayi}")
    return f"{KOK}/eskiler/{m[1]}/{m[2]}/{sayi}.htm"


def pdf_adresi(kimlik: str) -> str:
    if not KIMLIK.match(kimlik):
        raise ValueError(f"Geçersiz madde kimliği: {kimlik}")
    return gun_adresi(kimlik.split("-")[0]).rsplit("/", 1)[0] + f"/{kimlik}.pdf"


def pdf_maddeleri(html: str, sayi: str) -> list[str]:
    """Gün sayfasındaki PDF maddelerin kimlikleri (sayfadaki sırayla, yinelenmeden).

    Bütün sayının PDF'i (sıra numarası yok), başka günün ya da başka sitenin bağlantısı alınmaz.
    """
    taban = gun_adresi(sayi)
    sonuc: dict[str, None] = {}
    for href in BAGLANTI.findall(html):
        p = urllib.parse.urlsplit(urllib.parse.urljoin(taban, href.strip()))
        m = MADDE_YOLU.match(p.path)
        if p.scheme == "https" and p.netloc == SUNUCU and m and m[2].upper() == sayi:
            sonuc[m[1].upper()] = None
    return list(sonuc)


def gun_sayilari(gun: date) -> dict[str, list[str]]:
    """Günün asıl ve mükerrer sayılarındaki PDF maddeler; yayımlanmayan sayı yer almaz."""
    sonuc: dict[str, list[str]] = {}
    for mukerrer in range(AZAMI_MUKERRER + 1):
        sayi = sayi_kimligi(gun, mukerrer)
        yanit = istek(gun_adresi(sayi), AZAMI_HTML)
        time.sleep(ISTEK_ARASI_S)
        if yanit is None:
            if mukerrer:
                break
            continue  # Asıl sayı yokken de mükerrer çıkabilir.
        # Bağlantı adresleri ASCII'dir; sayfanın karakter kümesi burada önemsizdir.
        sonuc[sayi] = pdf_maddeleri(yanit[0].decode("latin-1"), sayi)
    return sonuc


# --------------------------------------------------------------------------------------------
# Dizin: bir günün okunmuş maddeleri (Release'teki dizin.json)


def bos_dizin(gun: str) -> dict:
    return {"surum": SURUM, "gun": gun, "maddeler": {}}


def dizin_oku(yol: str, gun: str) -> dict:
    if not os.path.exists(yol):
        return bos_dizin(gun)
    with open(yol, encoding="utf-8") as f:
        veri = json.load(f)
    if veri.get("surum") != SURUM or veri.get("gun") != gun or not isinstance(
        veri.get("maddeler"), dict
    ):
        raise ValueError(f"{yol} beklenen biçimde değil")
    return veri


def degisti_mi(kayit: dict) -> bool:
    """Okunmuş PDF sitede değişmiş mi (boyut ya da değişiklik tarihi). Ulaşılamazsa hayır."""
    try:
        yanit = istek(pdf_adresi(kayit["kimlik"]), 0, "HEAD")
    except IndirmeHatasi:
        return False
    if yanit is None:
        return False
    ust = yanit[1]
    return ust.get("content-length") != str(kayit["pdf_boyut"]) or (
        ust.get("last-modified") or None
    ) != kayit.get("pdf_degisiklik")


def planla(gunler: list[date], onceki: str) -> dict:
    plan: dict = {"maddeler": [], "gun_hatalari": []}
    for gun in gunler:
        ad = f"{gun:%Y%m%d}"
        dizin = dizin_oku(os.path.join(onceki, f"{ad}.json"), ad)
        try:
            sayilar = gun_sayilari(gun)
        except IndirmeHatasi as e:
            plan["gun_hatalari"].append({"gun": ad, "hata": str(e)})
            continue
        for sayi, kimlikler in sayilar.items():
            print(f"{sayi}: {len(kimlikler)} PDF madde")
            for kimlik in kimlikler:
                kayit = dizin["maddeler"].get(kimlik)
                if kayit and kayit.get("durum") == "okundu":
                    time.sleep(ISTEK_ARASI_S)
                    if not degisti_mi({**kayit, "kimlik": kimlik}):
                        continue
                    print(f"{kimlik}: PDF sitede değişmiş, yeniden okunacak")
                elif kayit and kayit.get("durum") == "atlandi":
                    continue
                plan["maddeler"].append(kimlik)
    return plan


# --------------------------------------------------------------------------------------------
# Okuma


def calistir(komut: list[str], girdi: bytes | None = None) -> bytes:
    ortam = {**os.environ, "OMP_THREAD_LIMIT": "1"}  # Koşutluk sayfa düzeyindedir.
    try:
        s = subprocess.run(
            komut, input=girdi, capture_output=True, timeout=ARAC_ZAMAN_ASIMI_S, env=ortam
        )
    except subprocess.TimeoutExpired:
        raise OkumaHatasi(f"{komut[0]} {ARAC_ZAMAN_ASIMI_S} saniyede bitmedi") from None
    if s.returncode:
        hata = s.stderr.decode("utf-8", "replace").strip().splitlines()
        raise OkumaHatasi(f"{komut[0]}: {hata[-1][:200] if hata else s.returncode}")
    return s.stdout


def sayfa_sayisi(pdf: str) -> int:
    m = re.search(rb"(?m)^Pages:\s+([0-9]+)", calistir(["pdfinfo", pdf]))
    if not m:
        raise OkumaHatasi("Sayfa sayısı okunamadı")
    return int(m[1])


def metin_duzelt(ham: str) -> str:
    """Satır sonunda bölünen sözcüğü birleştirir, boşlukları sadeleştirir; satırlar korunur.

    Ayrık aksan ve U+FFFF üstü karakter kalmaz: `farklar` konumları JavaScript'te de aynı olsun.
    """
    t = ham.replace("\f", "").replace("\r", "")
    t = "".join(c for c in t if ord(c) <= 0xFFFF and (c == "\n" or ord(c) >= 32))
    t = re.sub(r"([^\W\d_])[-‐­¬]\n+([a-zçğıöşüâîû]\S*)[ \t]*", r"\1\2\n", t)
    t = re.sub(r"[^\S\n]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def sayfa_oku(pdf: str, sayfa: int, modeller: str) -> dict:
    """Sayfanın tamamını görüntüye çevirip iki kez okur.

    Sayfada gerçek metin (üst satır, başlık, imza) bulunsa da bütün sayfa görüntüden okunur;
    yoksa gövde sessizce atlanırdı.
    """
    n = str(sayfa)
    goruntu = calistir(["pdftoppm", "-gray", "-r", str(COZUNURLUK), "-f", n, "-l", n, pdf])
    okumalar = []
    for model in (BIRINCI, IKINCI):
        klasor = os.path.join(modeller, model)
        ham = calistir(
            ["tesseract", "stdin", "stdout", "--tessdata-dir", klasor, "-l", DILLER], goruntu
        )
        okumalar.append(metin_duzelt(ham.decode("utf-8", "replace")))
    farklar, uyum = karsilastir(*okumalar)
    return {"sayfa": sayfa, "metin": okumalar[0], "uyum": uyum, "farklar": farklar}


_RAKAM = re.compile(r"[0-9]")
_KENAR = re.compile(r"^[^0-9A-Za-zÇĞİÖŞÜçğıöşüÂÎÛâîû%]+|[^0-9A-Za-zÇĞİÖŞÜçğıöşüÂÎÛâîû%]+$")


def sayi_ozu(sozcuk: str) -> str:
    """Sözcükteki sayının karşılaştırılan biçimi: rakamlar ve sayının anlamını taşıyan işaretler."""
    t = re.sub(r"[‐‑‒–—−]", "-", sozcuk)
    return re.sub(r"[^0-9%.,/:-]", "", t).strip(".,/:-")


def _sozcukler(metin: str) -> list[tuple[int, int, str]]:
    return [(m.start(), m.end(), m[0]) for m in re.finditer(r"\S+", metin)]


def _yalin(sozcuk: str) -> str:
    return _KENAR.sub("", sozcuk)


def karsilastir(birinci: str, ikinci: str) -> tuple[list[list], float]:
    """İki okumanın ayrıldığı sayılar ve sözcük uyumu (0-1).

    Fark: [bas, son, öteki]; `birinci[bas:son]` kuşkulu sayıdır, `öteki` ikinci okumanın gördüğü
    (görmediyse ""). bas == son ise birinci okuma o yerde sayı görmemiştir.
    """
    a, b = _sozcukler(birinci), _sozcukler(ikinci)
    esleme = difflib.SequenceMatcher(
        None, [_yalin(s[2]) for s in a], [_yalin(s[2]) for s in b], autojunk=False
    )
    farklar: list[list] = []
    for tur, a1, a2, b1, b2 in esleme.get_opcodes():
        if tur == "equal":
            continue
        sol = [(s, sayi_ozu(s[2])) for s in a[a1:a2] if _RAKAM.search(s[2])]
        sag = [(s[2], sayi_ozu(s[2])) for s in b[b1:b2] if _RAKAM.search(s[2])]
        # Yalnız boşluk farkı ("1.000TL" / "1.000 TL", "12 / 5" / "12/5") sayıyı değiştirmez.
        if "".join(o for _, o in sol) == "".join(o for _, o in sag):
            continue
        kalan_sag = list(sag)
        kalan_sol = []
        for s, oz in sol:
            esi = next((i for i, (_, o) in enumerate(kalan_sag) if o == oz), None)
            if esi is None:
                kalan_sol.append((s, oz))
            else:
                kalan_sag.pop(esi)
        for (bas, son, sozcuk), oz in kalan_sol:
            on = len(sozcuk) - len(sozcuk.lstrip("([{\"'“‘«"))
            govde = sozcuk[on:].rstrip(")]}\"'”’».,;:")
            esi = max(
                range(len(kalan_sag)),
                key=lambda i: difflib.SequenceMatcher(None, oz, kalan_sag[i][1]).ratio(),
                default=None,
            )
            oteki = _yalin(kalan_sag.pop(esi)[0])[:AZAMI_FARK_UZUNLUGU] if esi is not None else ""
            farklar.append([bas + on, bas + on + len(govde), oteki])
        yer = a[a2 - 1][1] if a2 else 0
        for sozcuk, _ in kalan_sag:
            farklar.append([yer, yer, _yalin(sozcuk)[:AZAMI_FARK_UZUNLUGU]])
    farklar.sort(key=lambda f: (f[0], f[1]))
    return farklar, round(esleme.ratio(), 3) if a or b else 1.0


def belge_oku(pdf: str, modeller: str, isci: int) -> list[dict]:
    toplam = sayfa_sayisi(pdf)
    if toplam > AZAMI_SAYFA:
        raise KapsamDisi(f"{toplam} sayfa; en çok {AZAMI_SAYFA} sayfa okunur")
    with ThreadPoolExecutor(isci) as havuz:
        return list(havuz.map(lambda n: sayfa_oku(pdf, n, modeller), range(1, toplam + 1)))


def tesseract_surumu() -> str:
    return calistir(["tesseract", "--version"]).decode().split("\n", 1)[0].split()[-1]


def json_yaz(yol: str, veri: dict) -> bytes:
    govde = (json.dumps(veri, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    with open(yol, "wb") as f:
        f.write(govde)
    return govde


def madde_oku(kimlik: str, klasor: str, modeller: str, isci: int, surum: str) -> dict:
    """Maddeyi indirir, okur, dosyasını yazar; dizindeki kaydını döndürür."""
    url = pdf_adresi(kimlik)
    yanit = istek(url, AZAMI_PDF)
    if yanit is None:
        raise IndirmeHatasi(f"{url}: HTTP 404")
    bayt, ust = yanit
    if not bayt.startswith(b"%PDF"):
        raise IndirmeHatasi(f"{url}: PDF gelmedi")
    gecici = os.path.join(klasor, f"{kimlik}.pdf.tmp")
    os.makedirs(klasor, exist_ok=True)
    try:
        with open(gecici, "wb") as f:
            f.write(bayt)
        sayfalar = belge_oku(gecici, modeller, isci)
    finally:
        if os.path.exists(gecici):
            os.remove(gecici)
    zaman = simdi_utc()
    ozet = hashlib.sha256(bayt).hexdigest()
    govde = json_yaz(
        os.path.join(klasor, f"{kimlik}.json"),
        {
            "surum": SURUM,
            "kimlik": kimlik,
            "kaynak_url": url,
            "pdf_sha256": ozet,
            "pdf_boyut": len(bayt),
            "okundu_at": zaman,
            "arac": f"Tesseract {surum}",
            "okumalar": [f"{m}, {DILLER}, {COZUNURLUK} dpi" for m in (BIRINCI, IKINCI)],
            "sayfalar": sayfalar,
        },
    )
    return {
        "durum": "okundu",
        "okundu_at": zaman,
        "sayfa_sayisi": len(sayfalar),
        "fark_sayisi": sum(len(s["farklar"]) for s in sayfalar),
        "pdf_sha256": ozet,
        "pdf_boyut": len(bayt),
        "pdf_degisiklik": ust.get("last-modified"),
        "sha256": hashlib.sha256(govde).hexdigest(),
        "boyut": len(govde),
    }


def oku(plan: dict, onceki: str, cikti: str, modeller: str, isci: int, sure_s: float) -> list[str]:
    """Plandaki maddeleri okur; bir günden uzun süredir okunamayanların açıklamasını döndürür."""
    basladi = time.monotonic()
    surum = tesseract_surumu()
    gecikenler: list[str] = []
    dizinler: dict[str, dict] = {}
    for sira, kimlik in enumerate(plan["maddeler"]):
        if time.monotonic() - basladi > sure_s:
            kalan = len(plan["maddeler"]) - sira
            print(f"::warning::Süre doldu; {kalan} madde sonraki çalıştırmaya kaldı.")
            break
        gun = kimlik[:8]
        klasor = os.path.join(cikti, gun)
        if gun not in dizinler:
            dizinler[gun] = dizin_oku(os.path.join(onceki, f"{gun}.json"), gun)
        maddeler = dizinler[gun]["maddeler"]
        eski = maddeler.get(kimlik) or {}
        try:
            maddeler[kimlik] = kayit = madde_oku(kimlik, klasor, modeller, isci, surum)
            print(f"{kimlik}: {kayit['sayfa_sayisi']} sayfa, {kayit['fark_sayisi']} kuşkulu sayı")
        except (IndirmeHatasi, OkumaHatasi) as e:
            print(f"::warning::{kimlik} okunamadı: {e}")
            if eski.get("durum") == "okundu":
                continue  # Eski okuma durur; PDF özeti tutmadığı için Legaluga onu kullanmaz.
            ilk = eski.get("ilk_hata_at") or simdi_utc()
            kapsam_disi = isinstance(e, KapsamDisi)
            # PDF'in kendisi işlenemiyorsa bir gün sonra denemekten vazgeçilir, bir kez bildirilir.
            gecikti = not kapsam_disi and datetime.now(timezone.utc) - an(ilk) > GECIKME_SINIRI
            maddeler[kimlik] = {
                "durum": "atlandi"
                if kapsam_disi or (gecikti and isinstance(e, OkumaHatasi))
                else "hata",
                "hata": str(e)[:300],
                "ilk_hata_at": ilk,
            }
            if gecikti:
                gecikenler.append(f"{kimlik}: {e}")
        json_yaz(os.path.join(klasor, "dizin.json"), dizinler[gun])
        time.sleep(ISTEK_ARASI_S)
    return gecikenler


def geciken_gunler(plan: dict, bugun: date) -> list[str]:
    """Sayfası alınamayan günlerden, bittiğinin ertesi gününden eski olanlar."""
    return [
        f"{h['gun']} gün sayfası: {h['hata']}"
        for h in plan["gun_hatalari"]
        if datetime.strptime(h["gun"], "%Y%m%d").date() < bugun - timedelta(days=1)
    ]


def gecikme_yaz(yol: str, gecikenler: list[str]) -> None:
    """Her gecikme tek satırdır; iş akışı dosyayı satır satır okur."""
    with open(yol, "a", encoding="utf-8") as f:
        f.writelines(" ".join(g.split()) + "\n" for g in gecikenler)


def ozet_yaz(cikti: str, yol: str) -> None:
    """GitHub çalıştırma özeti."""
    satirlar = ["## Resmî Gazete okuması", ""]
    gunler = sorted(os.listdir(cikti)) if os.path.isdir(cikti) else []
    if not gunler:
        satirlar.append("Okunacak yeni PDF madde yok.")
    else:
        satirlar += ["| Madde | Sayfa | Kuşkulu sayı | Durum |", "| --- | ---: | ---: | --- |"]
    for gun in gunler:
        with open(os.path.join(cikti, gun, "dizin.json"), encoding="utf-8") as f:
            maddeler = json.load(f)["maddeler"]
        for kimlik, k in maddeler.items():
            satirlar.append(
                f"| {kimlik} | {k.get('sayfa_sayisi', '')} | {k.get('fark_sayisi', '')} "
                f"| {k['durum']} |"
            )
    with open(yol, "a", encoding="utf-8") as f:
        f.write("\n".join(satirlar) + "\n")


# --------------------------------------------------------------------------------------------


def gun_listesi(gun: str, gun_sayisi: int, bugun: date) -> list[date]:
    son = datetime.strptime(gun, "%d.%m.%Y").date() if gun else bugun
    if son > bugun:
        raise ValueError("gün bugünden sonra olamaz")
    return [son - timedelta(days=i) for i in range(gun_sayisi)]


def _ayristirici() -> argparse.ArgumentParser:
    a = argparse.ArgumentParser(description="Resmî Gazete'nin taranmış PDF maddelerini okur.")
    alt = a.add_subparsers(dest="komut", required=True)
    g = alt.add_parser("gunler", help="Bakılacak günleri YYYYAAGG olarak yazar")
    p = alt.add_parser("planla", help="Okunacak maddeleri belirler")
    for k in (g, p):
        k.add_argument("--gun", default="", help="Son gün (GG.AA.YYYY); verilmezse bugün")
        k.add_argument("--gun-sayisi", type=int, default=4, choices=range(1, 32), metavar="1-31")
    p.add_argument("--onceki", required=True, help="<gün>.json dizinlerinin klasörü")
    p.add_argument("--plan", required=True)
    o = alt.add_parser("oku", help="Plandaki maddeleri okur")
    o.add_argument("--plan", required=True)
    o.add_argument("--onceki", required=True)
    o.add_argument("--cikti", required=True)
    o.add_argument("--modeller", required=True, help="tessdata_best ve tessdata_fast klasörü")
    o.add_argument("--isci", type=int, default=os.cpu_count() or 2)
    o.add_argument("--sure", type=float, default=6000, help="Bu saniyeden sonra madde başlamaz")
    for k in (p, o):
        k.add_argument("--gecikme", required=True, help="Geciken maddelerin ekleneceği dosya")
    z = alt.add_parser("ozet", help="Çalıştırma özetini yazar")
    z.add_argument("--cikti", required=True)
    z.add_argument("--dosya", required=True)
    return a


def main(argumanlar: list[str] | None = None) -> int:
    a = _ayristirici().parse_args(argumanlar)
    bugun = datetime.now(TURKIYE).date()
    if a.komut == "ozet":
        ozet_yaz(a.cikti, a.dosya)
        return 0
    if a.komut in ("gunler", "planla"):
        try:
            gunler = gun_listesi(a.gun, a.gun_sayisi, bugun)
        except ValueError as e:
            print(f"Geçersiz gün: {e}", file=sys.stderr)
            return 64
        if a.komut == "gunler":
            print("\n".join(f"{g:%Y%m%d}" for g in gunler))
            return 0
        plan = planla(gunler, a.onceki)
        with open(a.plan, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=1)
        for h in plan["gun_hatalari"]:
            print(f"::warning::{h['gun']} gün sayfası alınamadı: {h['hata']}")
        print(f"Okunacak: {len(plan['maddeler'])} madde")
        cikis = os.environ.get("GITHUB_OUTPUT")
        if cikis:
            with open(cikis, "a", encoding="utf-8") as f:
                f.write(f"is_var={'true' if plan['maddeler'] else 'false'}\n")
        gecikenler = geciken_gunler(plan, bugun)
    else:
        with open(a.plan, encoding="utf-8") as f:
            plan = json.load(f)
        gecikenler = oku(plan, a.onceki, a.cikti, a.modeller, a.isci, a.sure)
    gecikme_yaz(a.gecikme, gecikenler)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""oku.py birim testleri. Ağa çıkmaz; tesseract ve poppler gerektirmez."""

import argparse
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

KOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(KOK, "scripts"))

import oku  # noqa: E402


def once(saat: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=saat)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Sessiz(unittest.TestCase):
    """Beklemeyi kaldırır, ağı kapatır, geçici klasör verir."""

    def setUp(self):
        for hedef in (
            mock.patch.object(oku.time, "sleep"),
            mock.patch.object(oku._ACICI, "open", side_effect=AssertionError("ağa çıkıldı")),
        ):
            hedef.start()
            self.addCleanup(hedef.stop)
        klasor = tempfile.TemporaryDirectory()
        self.addCleanup(klasor.cleanup)
        self.klasor = klasor.name
        self.cikis = io.StringIO()
        yonlendirme = contextlib.redirect_stdout(self.cikis)
        yonlendirme.__enter__()
        self.addCleanup(yonlendirme.__exit__, None, None, None)

    def yol(self, *parcalar: str) -> str:
        return os.path.join(self.klasor, *parcalar)

    def dizin_yaz(self, gun: str, maddeler: dict) -> None:
        oku.json_yaz(
            self.yol("onceki", f"{gun}.json"), {"surum": 1, "gun": gun, "maddeler": maddeler}
        )

    def dizin(self, gun: str) -> dict:
        with open(self.yol("cikti", gun, "dizin.json"), encoding="utf-8") as f:
            return json.load(f)["maddeler"]


class AdresTestleri(Sessiz):
    def test_gun_ve_pdf_adresi(self):
        kok = "https://www.resmigazete.gov.tr/eskiler/2026/12"
        self.assertEqual(oku.sayi_kimligi(date(2026, 12, 31)), "20261231")
        self.assertEqual(oku.sayi_kimligi(date(2026, 12, 29), 1), "20261229M1")
        self.assertEqual(oku.gun_adresi("20261229M1"), f"{kok}/20261229M1.htm")
        self.assertEqual(oku.pdf_adresi("20261231-26"), f"{kok}/20261231-26.pdf")
        self.assertEqual(oku.pdf_adresi("20261229M1-3"), f"{kok}/20261229M1-3.pdf")

    def test_gecersiz_kimlik(self):
        for kimlik in ("20261231", "../x-1", "20261231-1/..", "20261231-12345", "2026123-1", ""):
            with self.subTest(kimlik), self.assertRaises(ValueError):
                oku.pdf_adresi(kimlik)

    def test_yalniz_resmi_adrese_istek_gider(self):
        for url in (
            "http://www.resmigazete.gov.tr/eskiler/2026/12/20261231.htm",
            "https://www.resmigazete.gov.tr.example.com/eskiler/2026/12/20261231.htm",
            "https://www.resmigazete.gov.tr@example.com/eskiler/x",
            "https://www.resmigazete.gov.tr/baska",
        ):
            with self.subTest(url), self.assertRaises(oku.IndirmeHatasi):
                oku.istek(url, 10)

    def test_yonlendirme_izlenmez(self):
        self.assertIsNone(
            oku._Yonlendirme().redirect_request(None, None, 302, "", {}, "https://example.com")
        )

    def test_istemci_adi_genel(self):
        self.assertNotRegex(oku.ISTEMCI.lower(), r"legaluga|github|@")


class Yanit(io.BytesIO):
    def __init__(self, govde: bytes, ust: dict | None = None):
        super().__init__(govde)
        self.headers = ust or {}


class IstekTestleri(Sessiz):
    URL = "https://www.resmigazete.gov.tr/eskiler/2026/12/20261231-1.pdf"

    def _ac(self, *yanitlar):
        return mock.patch.object(oku._ACICI, "open", side_effect=list(yanitlar))

    def _http(self, kod: int):
        return oku.urllib.error.HTTPError(self.URL, kod, "", {}, io.BytesIO())

    def test_404_yok_demektir_ve_yinelenmez(self):
        with self._ac(self._http(404)) as ac:
            self.assertIsNone(oku.istek(self.URL, 10))
        self.assertEqual(ac.call_count, 1)

    def test_gecici_hatadan_sonra_basari(self):
        with self._ac(self._http(503), TimeoutError(), Yanit(b"tamam", {"Content-Length": "5"})):
            govde, ust = oku.istek(self.URL, 10)
        self.assertEqual((govde, ust["content-length"]), (b"tamam", "5"))

    def test_uc_denemeden_sonra_hata(self):
        with self._ac(*[self._http(503)] * 3) as ac, self.assertRaises(oku.IndirmeHatasi):
            oku.istek(self.URL, 10)
        self.assertEqual(ac.call_count, 3)

    def test_eksik_inen_dosya_kabul_edilmez(self):
        eksik = [Yanit(b"abc", {"Content-Length": "9"}) for _ in range(3)]
        with self._ac(*eksik), self.assertRaises(oku.IndirmeHatasi):
            oku.istek(self.URL, 10)

    def test_buyuk_dosya_kapsam_disi_ve_yinelenmez(self):
        with self._ac(Yanit(b"x" * 11)) as ac, self.assertRaises(oku.KapsamDisi):
            oku.istek(self.URL, 10)
        self.assertEqual(ac.call_count, 1)


class GunSayfasiTestleri(Sessiz):
    def test_yalniz_o_gunun_pdf_maddeleri(self):
        html = """
          <a href="20261231-1.pdf">Karar</a> <a class="x" href='20261231-2.PDF'>Karar</a>
          <a href="20261231-3.htm">Yönetmelik</a> <a href="20261231-1.pdf">yine</a>
          <a href="/eskiler/2026/12/20261231-4.pdf">Tebliğ</a>
          <a href="https://www.resmigazete.gov.tr/eskiler/2026/12/20261231-5.pdf">Tam adres</a>
          <a href="20261231.pdf">Bütün sayı</a> <a href="20261230-6.pdf">Başka gün</a>
          <a href="20261231M1-7.pdf">Mükerrer</a> <a href="ek/20261231-8.pdf">Başka klasör</a>
          <a href="https://example.com/eskiler/2026/12/20261231-9.pdf">Başka site</a>
          <a href="http://www.resmigazete.gov.tr/eskiler/2026/12/20261231-10.pdf">Şifresiz</a>
        """
        self.assertEqual(
            oku.pdf_maddeleri(html, "20261231"),
            ["20261231-1", "20261231-2", "20261231-4", "20261231-5"],
        )
        self.assertEqual(oku.pdf_maddeleri(html, "20261231M1"), ["20261231M1-7"])

    def test_mukerrer_sayilar_ilk_bosluga_kadar(self):
        sayfalar = {
            "20261229": b'<a href="20261229-1.pdf">x</a>',
            "20261229M1": b'<a href="20261229M1-1.pdf">x</a>',
            "20261229M3": b'<a href="20261229M3-1.pdf">x</a>',
        }

        def istek(url, sinir, yontem="GET"):
            govde = sayfalar.get(url.rsplit("/", 1)[1][:-4])
            return None if govde is None else (govde, {})

        with mock.patch.object(oku, "istek", side_effect=istek):
            self.assertEqual(
                oku.gun_sayilari(date(2026, 12, 29)),
                {"20261229": ["20261229-1"], "20261229M1": ["20261229M1-1"]},
            )
            del sayfalar["20261229"]  # Asıl sayı yokken de mükerrere bakılır.
            self.assertEqual(list(oku.gun_sayilari(date(2026, 12, 29))), ["20261229M1"])

    def test_gun_listesi(self):
        bugun = date(2027, 1, 1)
        self.assertEqual(oku.gun_listesi("", 2, bugun), [bugun, date(2026, 12, 31)])
        self.assertEqual(oku.gun_listesi("31.12.2026", 1, bugun), [date(2026, 12, 31)])
        for gun in ("02.01.2027", "31.02.2026", "2026-12-31"):
            with self.subTest(gun), self.assertRaises(ValueError):
                oku.gun_listesi(gun, 1, bugun)


class PlanTestleri(Sessiz):
    GUN = date(2026, 12, 31)

    def _planla(self, kimlikler, degisti=False):
        with (
            mock.patch.object(oku, "gun_sayilari", return_value={"20261231": kimlikler}),
            mock.patch.object(oku, "degisti_mi", return_value=degisti) as d,
        ):
            return oku.planla([self.GUN], self.yol("onceki"))["maddeler"], d.call_count

    def test_ilk_calistirmada_hepsi_okunur(self):
        self.assertEqual(self._planla(["20261231-1", "20261231-2"])[0], ["20261231-1", "20261231-2"])

    def test_okunmus_ve_atlanmis_madde_yeniden_okunmaz_hatali_okunur(self):
        self.dizin_yaz(
            "20261231",
            {
                "20261231-1": {"durum": "okundu"},
                "20261231-2": {"durum": "atlandi"},
                "20261231-3": {"durum": "hata"},
            },
        )
        kimlikler = [f"20261231-{i}" for i in (1, 2, 3, 4)]
        self.assertEqual(self._planla(kimlikler), (["20261231-3", "20261231-4"], 1))

    def test_sitede_degisen_pdf_yeniden_okunur(self):
        self.dizin_yaz("20261231", {"20261231-1": {"durum": "okundu"}})
        self.assertEqual(self._planla(["20261231-1"], degisti=True)[0], ["20261231-1"])

    def test_degisti_mi(self):
        kayit = {"kimlik": "20261231-1", "pdf_boyut": 5, "pdf_degisiklik": "dün"}
        durumlar = [
            (({}, {"content-length": "5", "last-modified": "dün"}), False),
            (({}, {"content-length": "6", "last-modified": "dün"}), True),
            (({}, {"content-length": "5", "last-modified": "bugün"}), True),
            (None, False),
        ]
        for yanit, beklenen in durumlar:
            with self.subTest(yanit), mock.patch.object(oku, "istek", return_value=yanit):
                self.assertEqual(oku.degisti_mi(kayit), beklenen)
        with mock.patch.object(oku, "istek", side_effect=oku.IndirmeHatasi("x")):
            self.assertFalse(oku.degisti_mi(kayit))

    def test_gun_sayfasi_alinamazsa_oteki_gunler_surer(self):
        yanitlar = [oku.IndirmeHatasi("HTTP 503"), {"20261230": ["20261230-1"]}]
        with mock.patch.object(oku, "gun_sayilari", side_effect=yanitlar):
            plan = oku.planla([self.GUN, date(2026, 12, 30)], self.yol("onceki"))
        self.assertEqual(plan["maddeler"], ["20261230-1"])
        self.assertEqual(plan["gun_hatalari"], [{"gun": "20261231", "hata": "HTTP 503"}])

    def test_geciken_gunler(self):
        plan = {"gun_hatalari": [{"gun": g, "hata": "x"} for g in ("20261231", "20261230", "20261229")]}
        self.assertEqual(
            oku.geciken_gunler(plan, date(2026, 12, 31)), ["20261229 gün sayfası: x"]
        )

    def test_bozuk_dizin_kabul_edilmez(self):
        oku.json_yaz(self.yol("onceki", "20261231.json"), {"surum": 2})
        with self.assertRaises(ValueError):
            oku.dizin_oku(self.yol("onceki", "20261231.json"), "20261231")


class OkumaTestleri(Sessiz):
    K = "20261231-1"

    def _oku(self, sonuc, maddeler=None, sure=100.0):
        with (
            mock.patch.object(oku, "tesseract_surumu", return_value="5"),
            mock.patch.object(oku, "madde_oku", side_effect=sonuc) as m,
        ):
            gecikenler = oku.oku(
                {"maddeler": maddeler or [self.K]},
                self.yol("onceki"), self.yol("cikti"), "modeller", 1, sure,
            )
        return gecikenler, m.call_count

    KAYIT = {"durum": "okundu", "sayfa_sayisi": 1, "fark_sayisi": 0}

    def test_basarili_okuma_oncekileri_korur(self):
        self.dizin_yaz("20261231", {"20261231-9": self.KAYIT})
        self.assertEqual(self._oku([self.KAYIT]), ([], 1))
        self.assertEqual(set(self.dizin("20261231")), {self.K, "20261231-9"})

    def test_ilk_hata_gecikme_sayilmaz(self):
        self.assertEqual(self._oku([oku.IndirmeHatasi("HTTP 503")])[0], [])
        self.assertEqual(self.dizin("20261231")[self.K]["durum"], "hata")

    def test_bir_gunluk_indirme_hatasi_bildirilir_ve_denenmeye_devam_eder(self):
        ilk = once(25)
        self.dizin_yaz("20261231", {self.K: {"durum": "hata", "ilk_hata_at": ilk}})
        gecikenler, _ = self._oku([oku.IndirmeHatasi("HTTP 503")])
        self.assertEqual(gecikenler, [f"{self.K}: HTTP 503"])
        kayit = self.dizin("20261231")[self.K]
        self.assertEqual((kayit["durum"], kayit["ilk_hata_at"]), ("hata", ilk))

    def test_bir_gun_islenemeyen_pdf_bir_kez_bildirilip_birakilir(self):
        self.dizin_yaz("20261231", {self.K: {"durum": "hata", "ilk_hata_at": once(25)}})
        self.assertEqual(len(self._oku([oku.OkumaHatasi("bozuk")])[0]), 1)
        self.assertEqual(self.dizin("20261231")[self.K]["durum"], "atlandi")

    def test_buyuk_pdf_bildirilmeden_atlanir(self):
        for onceki in ({}, {self.K: {"durum": "hata", "ilk_hata_at": once(25)}}):
            with self.subTest(onceki):
                self.dizin_yaz("20261231", onceki)
                self.assertEqual(self._oku([oku.KapsamDisi("424 sayfa")])[0], [])
                self.assertEqual(self.dizin("20261231")[self.K]["durum"], "atlandi")

    def test_degisen_pdf_okunamazsa_eski_kayit_silinmez(self):
        self.dizin_yaz("20261231", {self.K: self.KAYIT})
        self._oku([oku.IndirmeHatasi("HTTP 503")])
        self.assertFalse(os.path.exists(self.yol("cikti", "20261231", "dizin.json")))

    def test_sure_dolunca_yeni_madde_baslamaz(self):
        self.assertEqual(self._oku([self.KAYIT], sure=-1), ([], 0))
        self.assertIn("1 madde sonraki çalıştırmaya kaldı", self.cikis.getvalue())

    def test_hata_bir_maddeyle_sinirli(self):
        self._oku([oku.OkumaHatasi("bozuk"), self.KAYIT], [self.K, "20261231-2"])
        self.assertEqual([k["durum"] for k in self.dizin("20261231").values()], ["hata", "okundu"])

    def test_madde_oku_dosyasi_ve_ozeti(self):
        pdf = b"%PDF-1.4 deneme"
        sayfalar = [{"sayfa": 1, "metin": "a", "uyum": 1.0, "farklar": [[0, 1, "b"]]}]
        klasor = self.yol("cikti", "20261231")
        with (
            mock.patch.object(oku, "istek", return_value=(pdf, {"last-modified": "dün"})),
            mock.patch.object(oku, "belge_oku", return_value=sayfalar),
        ):
            kayit = oku.madde_oku(self.K, klasor, "m", 1, "5")
        with open(os.path.join(klasor, f"{self.K}.json"), "rb") as f:
            govde = f.read()
        belge = json.loads(govde)
        self.assertEqual(kayit["sha256"], oku.hashlib.sha256(govde).hexdigest())
        self.assertEqual(kayit["boyut"], len(govde))
        self.assertEqual(kayit["fark_sayisi"], 1)
        self.assertEqual(kayit["pdf_degisiklik"], "dün")
        self.assertEqual(belge["pdf_sha256"], oku.hashlib.sha256(pdf).hexdigest())
        self.assertEqual(belge["kaynak_url"], oku.pdf_adresi(self.K))
        self.assertEqual(belge["sayfalar"], sayfalar)
        self.assertEqual(os.listdir(klasor), [f"{self.K}.json"])  # PDF saklanmaz.

    def test_pdf_yerine_baska_dosya_gelirse_hata(self):
        for yanit in ((b"<html>bak\xc4\xb1m</html>", {}), None):
            with (
                self.subTest(yanit),
                mock.patch.object(oku, "istek", return_value=yanit),
                self.assertRaises(oku.IndirmeHatasi),
            ):
                oku.madde_oku(self.K, self.yol("cikti"), "m", 1, "5")

    def test_sayfa_siniri(self):
        with (
            mock.patch.object(oku, "sayfa_sayisi", return_value=oku.AZAMI_SAYFA + 1),
            self.assertRaises(oku.KapsamDisi),
        ):
            oku.belge_oku("x.pdf", "m", 1)

    def test_sayfa_bir_kez_goruntulenir_iki_kez_okunur(self):
        komutlar = []

        def calistir(komut, girdi=None):
            komutlar.append(komut)
            if komut[0] == "pdftoppm":
                return b"goruntu"
            self.assertEqual(girdi, b"goruntu")
            return b"Tutar 1.500 TL" if "tessdata_best" in " ".join(komut) else b"Tutar 1.600 TL"

        with mock.patch.object(oku, "calistir", side_effect=calistir):
            sayfa = oku.sayfa_oku("x.pdf", 3, "m")
        self.assertEqual([k[0] for k in komutlar], ["pdftoppm", "tesseract", "tesseract"])
        self.assertEqual(sayfa["metin"], "Tutar 1.500 TL")
        self.assertEqual(sayfa["farklar"], [[6, 11, "1.600"]])


class MetinTestleri(unittest.TestCase):
    def test_bolunen_sozcuk_birlesir_satirlar_korunur(self):
        self.assertEqual(oku.metin_duzelt("yönet-\nmelik hükmü\nuygulanır"), "yönetmelik\nhükmü\nuygulanır")
        self.assertEqual(oku.metin_duzelt("madde­\nsinde"), "maddesinde")

    def test_sayi_ve_buyuk_harf_birlesmez(self):
        for metin in ("2026-\nyılı", "Ankara-\nİstanbul", "12-\n15"):
            self.assertEqual(oku.metin_duzelt(metin), metin)

    def test_bosluklar_ve_denetim_karakterleri(self):
        self.assertEqual(oku.metin_duzelt(" a \t b \r\n\n\n\n c\f\x07 "), "a b\n\nc")

    def test_konumlar_javascript_ile_ayni(self):
        metin = oku.metin_duzelt("x 𝟏 ş 5")
        self.assertEqual(len(metin), len(metin.encode("utf-16-le")) // 2)


class KarsilastirmaTestleri(unittest.TestCase):
    def farklar(self, a: str, b: str) -> list:
        sonuc, _ = oku.karsilastir(a, b)
        for bas, son, _ in sonuc:
            self.assertTrue(0 <= bas <= son <= len(a))
        return [(a[bas:son], oteki) for bas, son, oteki in sonuc]

    def test_ayni_metin(self):
        self.assertEqual(oku.karsilastir("Madde 5 a", "Madde 5 a"), ([], 1.0))
        self.assertEqual(oku.karsilastir("", ""), ([], 1.0))

    def test_farkli_sayi_yeriyle_bildirilir(self):
        self.assertEqual(self.farklar("Bedel 9.491 TL", "Bedel 9.491,45 TL"), [("9.491", "9.491,45")])
        self.assertEqual(self.farklar("oran (%18) olur", "oran (%13) olur"), [("%18", "%13")])

    def test_eksik_ve_fazla_sayi(self):
        self.assertEqual(self.farklar("bir 7 iki", "bir iki"), [("7", "")])
        self.assertEqual(self.farklar("bir iki", "bir 7 iki"), [("", "7")])

    def test_sozcuk_farki_ve_bosluk_farki_bildirilmez(self):
        self.assertEqual(self.farklar("Bakanlik 5 gün", "Bakanlık 5 gün"), [])
        self.assertEqual(self.farklar("1.000TL ödenir", "1.000 TL ödenir"), [])
        self.assertEqual(self.farklar("10–12 yaş", "10-12 yaş"), [])

    def test_cok_sayili_satirda_yalniz_farkli_olan(self):
        self.assertEqual(self.farklar("1,10 2,20 3,30 4,40", "1,10 2,26 3,30 4,40"), [("2,20", "2,26")])

    def test_uyum_orani(self):
        _, uyum = oku.karsilastir("a b c d", "a b x y")
        self.assertEqual(uyum, 0.5)

    def test_sayi_ozu(self):
        for sozcuk, oz in (("(1.250,00)", "1.250,00"), ("12/5", "12/5"), ("%18’i", "%18"), ("5.", "5")):
            self.assertEqual(oku.sayi_ozu(sozcuk), oz)


class KomutTestleri(Sessiz):
    def test_gunler(self):
        self.assertEqual(oku.main(["gunler", "--gun", "01.12.2026", "--gun-sayisi", "2"]), 0)
        self.assertEqual(self.cikis.getvalue(), "20261201\n20261130\n")

    def test_gecersiz_gun(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(oku.main(["gunler", "--gun", "31.02.2026"]), 64)

    def test_planla_ciktilari_ve_gecikme(self):
        plan = {"maddeler": ["20261231-1"], "gun_hatalari": [{"gun": "20260101", "hata": "a\n::b"}]}
        cikis = self.yol("github")
        with (
            mock.patch.object(oku, "planla", return_value=plan),
            mock.patch.dict(os.environ, {"GITHUB_OUTPUT": cikis}),
        ):
            kod = oku.main([
                "planla", "--onceki", self.klasor, "--plan", self.yol("plan.json"),
                "--gecikme", self.yol("gecikme.txt"),
            ])
        self.assertEqual(kod, 0)
        with open(cikis, encoding="utf-8") as f:
            self.assertEqual(f.read(), "is_var=true\n")
        with open(self.yol("gecikme.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "20260101 gün sayfası: a ::b\n")

    def test_ozet(self):
        oku.ozet_yaz(self.yol("yok"), self.yol("ozet.md"))
        oku.json_yaz(
            self.yol("cikti", "20261231", "dizin.json"),
            {"maddeler": {"20261231-1": {"durum": "okundu", "sayfa_sayisi": 2, "fark_sayisi": 3}}},
        )
        oku.ozet_yaz(self.yol("cikti"), self.yol("ozet.md"))
        with open(self.yol("ozet.md"), encoding="utf-8") as f:
            metin = f.read()
        self.assertIn("Okunacak yeni PDF madde yok.", metin)
        self.assertIn("| 20261231-1 | 2 | 3 | okundu |", metin)


class IsAkisiTestleri(unittest.TestCase):
    """GitHub Actions iş akışlarının güvenlik ve arayüz kuralları."""

    KLASOR = os.path.join(KOK, ".github", "workflows")

    def _oku(self, ad: str) -> str:
        with open(os.path.join(self.KLASOR, ad), encoding="utf-8") as f:
            return f.read()

    def _adimlar(self) -> dict[str, str]:
        parcalar = re.split(r"(?m)^      - name: ", self._oku("oku.yml"))[1:]
        return {p.splitlines()[0].strip(): p for p in parcalar}

    def test_eylemler_sabit_ve_ust_izinler_bos(self):
        adlar = [a for a in sorted(os.listdir(self.KLASOR)) if a.endswith((".yml", ".yaml"))]
        self.assertIn("oku.yml", adlar)
        for ad in adlar:
            icerik = self._oku(ad)
            self.assertRegex(icerik, r"(?m)^permissions:\s*\{\s*\}\s*$", ad)
            for kullanim in re.findall(r"(?m)^\s*-?\s*uses:\s*([^\s#]+)", icerik):
                self.assertRegex(kullanim, r"^[^@]+@[0-9a-f]{40}$", f"{ad}: {kullanim}")

    def test_jetonu_yalniz_gh_cagiran_adim_gorur(self):
        for ad, adim in self._adimlar().items():
            gh = re.search(r"(?m)\bgh (api|release)\b", adim) is not None
            self.assertEqual("GH_TOKEN" in adim, gh, ad)

    def test_bayraklar_tanimli_ve_zorunlular_verilmis(self):
        alt = next(
            e for e in oku._ayristirici()._actions if isinstance(e, argparse._SubParsersAction)
        ).choices
        icerik = self._oku("oku.yml").replace("\\\n", " ")
        cagrilar = re.findall(r"scripts/oku\.py (\w+)([^\n>]*)", icerik)
        self.assertEqual({k for k, _ in cagrilar}, set(alt))
        for komut, geri in cagrilar:
            verilen = set(re.findall(r"--[a-z-]+", geri))
            tanimli = {s for e in alt[komut]._actions for s in e.option_strings}
            zorunlu = {e.option_strings[0] for e in alt[komut]._actions if e.required}
            self.assertLessEqual(verilen, tanimli, komut)
            self.assertLessEqual(zorunlu, verilen, komut)

    def test_model_ozetleri_ve_klasorleri(self):
        with open(os.path.join(KOK, "scripts", "modeller.sha256"), encoding="utf-8") as f:
            satirlar = f.read().splitlines()
        beklenen = {
            f"{m}/{d}.traineddata" for m in (oku.BIRINCI, oku.IKINCI) for d in oku.DILLER.split("+")
        }
        self.assertEqual({s.split()[1] for s in satirlar}, beklenen)
        for satir in satirlar:
            self.assertRegex(satir, r"^[0-9a-f]{64}  \S+$")

    def test_dizin_en_son_yuklenir(self):
        adim = self._adimlar()["Yayımla"]
        self.assertLess(adim.index('"${dosyalar[@]}" ||'), adim.index('"${klasor}dizin.json" ||'))

    def test_gunluk_etkin_tutma_cron_satiriyla_ayni(self):
        icerik = self._oku("oku.yml")
        cronlar = re.findall(r'(?m)^\s*- cron: "([^"]+)"', icerik)
        self.assertIn(re.search(r"github\.event\.schedule == '([^']+)'", icerik)[1], cronlar)


if __name__ == "__main__":
    unittest.main()

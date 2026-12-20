"""
konu_motoru.py — kuratörlü konu havuzu + ÖZNE bazlı soğuma + başlık kalıp rotasyonu.

# 19 Ara: NEDEN VAR (ölçüm: 29 koşu + son 150 video, 12 Kas-19 Ara)
#   - 27/29 koşuda "geçmiş bypass" çalıştı, URL geçmişi yok sayıldı.
#   - 150 videonun 68'i aynı 150 içinde daha önce işlenmiş özneyi tekrar etti
#     (Sagittarius A* 10 kez; 13-16 Kas'ta 4 günde 6 video).
#   - Kelime-örtüşme süzgeci özneye değil jenerik kelimeye bakıyordu: aynı özne
#     varken 38 vakanın 19'unu kaçırdı, yokken 112 vakanın 37'sini yanlış reddetti.
#   - Başlıklar medyan 63 karakter, 150'nin 120'si "nesne + ölçü fiili + sayı".
# Bu modül Gemini'siz, deterministik çalışır:
#   havuz (konu_havuzu.json) → kilitli özneleri ele → kategori rotasyonu → aday sırası
#   başlık kalıbı sınıflandır → son başlıklara göre sıradaki kalıbı seç → kapı
# Tek Gemini çağrısı (açı + başlık) haberci.py'dedir; o çağrı patlarsa buradaki
# şablonlar devreye girer.
"""
from __future__ import annotations

import json
import random
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

KOK = Path(__file__).parent
HAVUZ_DOSYASI = KOK / "konu_havuzu.json"
GECMIS_DOSYASI = KOK / "haber_gecmisi.json"
YUKLEMELER_DOSYASI = KOK / "yuklemeler.json"
VIRAL_DOSYASI = KOK / "viral_patterns.json"

SOGUMA_GUN = 45          # aynı gök cismi/olay 45 gün içinde tekrar seçilmez
GRUP_SOGUMA_GUN = 14     # aynı sistem/aile (TRAPPIST-1 gezegenleri, Titan ve gölleri…) 14 gün
KATEGORI_ARALIK = 3      # son 3 videonun kategorisi seçilmez → art arda 4 video 4 farklı aile
BAYAT_GUN = 14           # öğrenme dosyası bundan eskiyse KULLANILMAZ
BASLIK_AZAMI = 45        # 1M+ uzay Shorts örneklemi (n=39): medyan 34, üst çeyrek 47 karakter
BASLIK_ASGARI = 12
URL_TARIH_EKI = "#cb-"   # haber_gecmisi.json 'islenen_url' içinde tarih taşıyan ek (bkz. gecmise_yaz)

# Editoryal taban ağırlık (ÖLÇÜM DEĞİL — gerekçe: gerçek teleskop/rover görüntüsü olan
# aileler önde; ötegezegenin gerçek görüntüsü yok, yalnız çizim). Kanal verisi
# viral_patterns.json'da TAZE ise (≤14 gün) kategori_agirliklari() bunu günceller.
KATEGORI_AGIRLIK = {
    "gezegen": 1.0, "uydu": 1.2, "kucuk_cisim": 0.9, "olusum": 1.1, "yildiz": 1.0, "kalinti": 0.9,
    "kara_delik": 1.0, "bulutsu": 1.2, "kume": 0.6, "galaksi": 1.1, "buyuk_yapi": 0.6,
    "otegezegen": 0.7, "gorev": 1.2, "olay": 0.8, "kavram": 0.5,
}
# Kıyas hedefi olarak her başlıkta geçebilen adlar: başlıkta başka (güçlü) özne varsa bunlar özne sayılmaz
_ZAYIF = {"earth", "sun", "moon", "mars", "jupiter", "saturn", "venus", "mercury (planet)", "uranus",
          "neptune", "milky way", "pluto",
          # 19 Ara (denetim bulgu 30): birim/kavram adları ("31 Light-Years Away") özne sayılıp
          # 'Light-year' konusunu kilitliyordu
          "light-year", "parsec", "astronomical unit", "solar system", "escape velocity", "habitable zone"}
# Gündelik İngilizce kelime olan adlar: yalnız büyük harfle ve cümle başı DIŞINDA geçerse özne sayılır
_BELIRSIZ = {"spirit", "opportunity", "curiosity", "perseverance", "ingenuity", "hope", "dawn", "genesis",
             "stardust", "pan", "atlas", "insight", "phoenix", "deep impact", "corona", "aurora", "auroras",
             "mir", "lucy", "giant arc", "big ring", "eros", "ida", "puck", "ariel", "pele", "icarus",
             "castor", "pollux", "janus", "prometheus", "hyperion", "proteus", "vega", "mira", "s2",
             "earthrise", "apophis", "psyche", "galileo", "juno", "gaia", "euclid", "ulysses", "giotto",
             "magellan", "rosetta", "cassini", "hubble", "kepler", "planck", "spitzer", "chandra",
             "mariner", "viking", "skylab", "trapezium", "halley", "andromeda", "sombrero", "laika",
             "supernovae", "supernovas", "quasars", "pulsars", "magnetars", "blazars"}


def _utc() -> datetime:
    # CB_SIMDI=2026-12-25T09:00:00+00:00 → sınama/benzetim için saat sabitleme (canlıda tanımsız)
    import os
    sabit = os.environ.get("CB_SIMDI")
    if sabit:
        try:
            t = datetime.fromisoformat(sabit)
            return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _norm(s: str) -> str:
    """Karşılaştırma biçimi: küçük harf, aksansız, tek tip tire, iyelik eki ('s) atılmış."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("ʻ", "").replace("’", "'").replace("‘", "'").replace("`", "'")
    s = re.sub(r"[‐‑‒–—−]", "-", s)
    s = re.sub(r"'s\b", "", s)
    s = s.replace("'", "")
    return re.sub(r"\s+", " ", s).strip().lower()


def ozne_anahtari(wiki_baslik: str) -> str:
    """Kanonik özne anahtarı = normalleştirilmiş Wikipedia başlığı ('Titan (moon)' → 'titan (moon)')."""
    b = (wiki_baslik or "").replace("_", " ")
    try:
        from urllib.parse import unquote
        b = unquote(b)
    except Exception:
        pass
    return _norm(b)


def url_anahtari(url: str) -> str:
    """Wikipedia URL'sinden özne anahtarı (tarih eki/sorgu atılır)."""
    u = (url or "").split("#")[0].split("?")[0].rstrip("/")
    m = re.search(r"/wiki/(.+)$", u)
    return ozne_anahtari(m.group(1)) if m else ""


# ---------------------------------------------------------------------------
# HAVUZ
# ---------------------------------------------------------------------------
def _ad_rx(ad: str) -> re.Pattern | None:
    n = _norm(ad)
    parcalar = [p for p in re.split(r"[\s\-]+", n) if p]
    if not parcalar:
        return None
    govde = re.escape(parcalar[0])
    for onceki, p in zip(parcalar, parcalar[1:]):
        rakamli = onceki[-1].isdigit() or p[0].isdigit()
        govde += (r"[\s\-]*" if rakamli else r"[\s\-]+") + re.escape(p)
    son = r"(?![a-z0-9])"
    if len(parcalar) == 1 and parcalar[0].isalpha():
        son += r"(?![\s\-]*\d)"       # "Kepler 22b" başlığı 'Kepler' teleskobu değildir
    return re.compile(r"(?<![a-z0-9])" + govde + son)


def havuzu_yukle(yol: Path | None = None) -> list[dict]:
    """konu_havuzu.json → konu listesi (+ 'anahtar', '_rx'). Dosya yok/bozuksa []."""
    yol = yol or HAVUZ_DOSYASI
    try:
        veri = json.loads(Path(yol).read_text(encoding="utf-8"))
        konular = veri.get("konular", []) if isinstance(veri, dict) else veri
    except (OSError, ValueError):
        return []
    sonuc = []
    for k in konular:
        if not (isinstance(k, dict) and k.get("ad") and k.get("wiki") and k.get("kategori")):
            continue
        k = dict(k)
        k["anahtar"] = ozne_anahtari(k["wiki"])
        adlar = [k["ad"]] + list(k.get("takma") or [])
        yalin = re.sub(r"\s*\(.*?\)$", "", k["wiki"])
        if yalin and _norm(yalin) not in {_norm(a) for a in adlar}:
            adlar.append(yalin)
        k["_adlar"] = adlar
        k["_rx"] = [(a, r) for a, r in ((a, _ad_rx(a)) for a in adlar) if r is not None]
        sonuc.append(k)
    return sonuc


def basliktan_ozneler(baslik: str, havuz: list[dict]) -> list[str]:
    """Yayınlanmış bir başlığın öznesini havuz adlarıyla eşler → özne anahtarları.

    En uzun ad önce eşlenir ve maskelenir ("Saturn's Rings" → halka; "Saturn" ayrıca sayılmaz).
    Güçlü özne varsa İLK geçen güçlü özne döner (kıyas hedefi Dünya/Güneş elenir);
    yoksa geçen zayıf öznelerin hepsi.
    """
    n = _norm(baslik)
    if not n:
        return []
    ham = unicodedata.normalize("NFKD", baslik)
    # hız: yalnız ilk parçası başlıkta geçen adları dene (912 konu × ~2 ad → birkaç aday)
    sozcukler = [w for w in re.split(r"[^a-z0-9*+.]+", n) if w]
    adaylar = []
    for k in havuz:
        for ad, rx in k["_rx"]:
            ilk = k.setdefault("_ilk", {}).get(ad)
            if ilk is None:
                ilk = re.split(r"[\s\-]+", _norm(ad))[0]
                k["_ilk"][ad] = ilk
            if any(w.startswith(ilk) for w in sozcukler):
                adaylar.append((len(_norm(ad)), ad, rx, k))
    adaylar.sort(key=lambda x: -x[0])
    maske = list(n)
    bulunan: list[tuple[int, dict]] = []
    for _, ad, rx, k in adaylar:
        m = rx.search("".join(maske))
        if not m:
            continue
        an = _norm(ad)
        if an in _BELIRSIZ:
            # özgün metinde büyük harfle ve cümle başı dışında geçmeli
            mo = re.search(r"(?<![A-Za-z0-9])" + re.escape(ad.split()[0][:1].upper() + ad.split()[0][1:]), ham)
            if not mo or mo.start() == 0:
                continue
        bulunan.append((m.start(), k))
        for i in range(m.start(), m.end()):
            maske[i] = "#"
    if not bulunan:
        return []
    bulunan.sort(key=lambda x: x[0])
    # öncelik: özel nesne > nesne TÜRÜ ('genel': "Super-Earth Wolf 1061c" → Wolf 1061c) > kıyas hedefi
    guclu = [k for _, k in bulunan if k["anahtar"] not in _ZAYIF and not k.get("genel")]
    if guclu:
        return [guclu[0]["anahtar"]]
    if _KATALOG_ADI.search("".join(c if m != "#" else " " for c, m in zip(_ham_hizala(baslik, n), maske))):
        return []      # başlıkta havuzda OLMAYAN bir katalog nesnesi var (ör. "GJ 1002 b"): özne o, havuzda yok
    genel = [k for _, k in bulunan if k.get("genel")]
    if genel:
        return [genel[0]["anahtar"]]
    # yalnız zayıf adlar var: kıyas hedefi olanı ("wider THAN Earth", "as big AS the Moon") özne sayma
    ozne = [k for bas, k in bulunan
            if not re.search(r"\b(than|as|like|versus|vs|before|after)\s+(the\s+|our\s+)?$", n[max(0, bas - 14):bas])]
    return list(dict.fromkeys(k["anahtar"] for k in ozne))


# "Gliese 180 d", "GJ 1002 b", "TOI-849b", "LP 890-9 c", "PSO J318.5-22" — harf öbeği + rakamlı katalog adı
_KATALOG_ADI = re.compile(
    r"(?<![A-Za-z0-9])(?!(?:About|Over|Nearly|Almost|Only|Just|Under|Around|Roughly|Every|All|Its|The|In|At|For|"
    r"After|Some|Each|With|Within|Top|What|How|Why|And|But|Then|Now|Than|By|Is|Are|Of|To|From|On)\b)"
    r"[A-Z][A-Za-z]{1,11}[ -]?[J]?\d[\dA-Za-z.+\-]*")


def _ham_hizala(baslik: str, n: str) -> str:
    """Maske ile aynı uzunlukta, BÜYÜK/küçük harfi korunmuş metin (uzunluk tutmazsa n'in kendisi)."""
    h = unicodedata.normalize("NFKD", baslik or "")
    h = "".join(c for c in h if not unicodedata.combining(c))
    h = h.replace("ʻ", "").replace("’", "'").replace("‘", "'").replace("`", "'")
    h = re.sub(r"[‐‑‒–—−]", "-", h)
    h = re.sub(r"'s\b", "", h).replace("'", "")
    h = re.sub(r"\s+", " ", h).strip()
    return h if len(h) == len(n) else n


# ---------------------------------------------------------------------------
# GEÇMİŞ + SOĞUMA
# ---------------------------------------------------------------------------
def _tarih(s) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        try:
            d = datetime.strptime(str(s)[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _url_eki_coz(ek: str) -> tuple[datetime | None, str | None]:
    """'2026-12-19T0930-nasil_neden' → (tarih, kalıp). Saat ve kalıp isteğe bağlı."""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2})(\d{2}))?(?:-([a-z_]+))?", ek or "")
    if not m:
        return None, None
    try:
        t = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                     int(m.group(4) or 12), int(m.group(5) or 0), tzinfo=timezone.utc)
    except ValueError:
        return None, None
    return t, (m.group(6) if m.group(6) in KALIPLAR else None)


def _json_oku(yol: Path, varsayilan):
    try:
        return json.loads(Path(yol).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return varsayilan


def yuklemeleri_oku(yol: Path | None = None) -> list[dict]:
    v = _json_oku(yol or YUKLEMELER_DOSYASI, [])
    v = [k for k in v if isinstance(k, dict)] if isinstance(v, list) else []
    v.sort(key=lambda k: k.get("zaman", ""))
    return v


def kullanim_gecmisi(havuz: list[dict], gecmis_yolu: Path | None = None,
                     yuklemeler_yolu: Path | None = None, simdi: datetime | None = None) -> list[dict]:
    """Özne kullanımları: [{anahtar, tarih, kaynak, kategori?, kalip?}] — üç kaynaktan birleşik.

    1) haber_gecmisi.json 'ozneler' (özne + tarih; haberci yazar)
    2) haber_gecmisi.json 'islenen_url' içindeki TARİHLİ URL'ler (…#cb-2026-12-19T0930-soru).
       state_push.sh bu dosyayı {"islenen_url": birleşim} diye yeniden yazdığı için
       'ozneler' anahtarı commit'te düşebilir; URL dizgesi birleşimde korunur.
    3) yuklemeler.json: GERÇEKTEN yayınlanan başlıklar (gizli videolar dahil) → havuz adıyla eşleme;
       kayıtta 'ozne_anahtar' varsa doğrudan o.
    Tarihsiz eski URL'ler (617 kayıt, 3'te 2'si hiç kullanılmamış konu) kilit ÜRETMEZ.
    """
    kullanim: list[dict] = []
    kat = {k["anahtar"]: k["kategori"] for k in havuz}
    g = _json_oku(gecmis_yolu or GECMIS_DOSYASI, {})
    if isinstance(g, dict):
        for o in g.get("ozneler", []) or []:
            if isinstance(o, dict) and o.get("ozne") and _tarih(o.get("tarih")):
                kullanim.append({"anahtar": o["ozne"], "tarih": _tarih(o["tarih"]), "kaynak": "gecmis",
                                 "kategori": o.get("kategori") or kat.get(o["ozne"]), "kalip": o.get("kalip")})
        for u in g.get("islenen_url", []) or []:
            if isinstance(u, str) and URL_TARIH_EKI in u:
                t, kalip = _url_eki_coz(u.split(URL_TARIH_EKI, 1)[1])
                a = url_anahtari(u)
                if t and a:
                    kullanim.append({"anahtar": a, "tarih": t, "kaynak": "url", "kategori": kat.get(a),
                                     "kalip": kalip})
    esik = (simdi or _utc()) - timedelta(days=SOGUMA_GUN + 1)
    for k in yuklemeleri_oku(yuklemeler_yolu):
        t = _tarih(k.get("zaman"))
        if not t or t < esik:
            continue   # soğuma penceresinden eski başlık kilit üretmez; eşleme maliyeti de harcanmaz
        if k.get("ozne_anahtar"):
            anahtarlar = [k["ozne_anahtar"]]
        else:
            anahtarlar = basliktan_ozneler(k.get("title", ""), havuz)
        for a in anahtarlar:
            kullanim.append({"anahtar": a, "tarih": t, "kaynak": "yukleme", "kategori": kat.get(a),
                             "baslik": k.get("title", "")})
    kullanim.sort(key=lambda x: x["tarih"])
    return kullanim


YAYINSIZ_KILIT_SAAT = 6   # 19 Ara (denetim bulgu 16/27): seçilip YAYINLANMAYAN konunun kilit süresi


def kilitli_ozneler(havuz: list[dict], kullanim: list[dict], simdi: datetime | None = None) -> dict[str, str]:
    """anahtar → neden. Özne 45 gün, aynı gruptaki diğer özneler 14 gün kilitli.

    # 19 Ara (denetim, yönetici kararı): soğuma YAYINA bağlandı. Haberci konuyu seçer seçmez
    # haber_gecmisi.json'a yazıyordu; koşu sonra düşerse (senaryo/ses kapısı kod 5, hook QC
    # reddi, Gemini kotası) konu 45 gün yanıyordu. Artık 'gecmis'/'url' kaydı (seçim) yalnız
    # YAYINSIZ_KILIT_SAAT saat kilitler (eşzamanlı/aynı gün tekrar denemeyi önler); 45 günlük
    # kilit yuklemeler.json kaydından ('yukleme': gerçekten yüklenen video) gelir."""
    simdi = simdi or _utc()
    grup = {k["anahtar"]: k.get("grup") for k in havuz}
    kilit: dict[str, str] = {}
    grup_son: dict[str, datetime] = {}
    for u in kullanim:
        yas = (simdi - u["tarih"]).total_seconds() / 86400
        if yas < 0:
            yas = 0
        if u.get("kaynak") in ("gecmis", "url") and yas * 24 >= YAYINSIZ_KILIT_SAAT:
            continue   # seçilmiş ama yayın kaydı yok (yayınlandıysa 'yukleme' kaydı ayrıca kilitler)
        if yas < SOGUMA_GUN:
            kilit[u["anahtar"]] = f"özne {yas:.0f} gün önce işlendi (<{SOGUMA_GUN})"
        g = grup.get(u["anahtar"])
        if g and yas < GRUP_SOGUMA_GUN:
            if g not in grup_son or u["tarih"] > grup_son[g]:
                grup_son[g] = u["tarih"]
    for k in havuz:
        g = k.get("grup")
        if g in grup_son and k["anahtar"] not in kilit:
            kilit[k["anahtar"]] = f"'{g}' ailesi {(simdi - grup_son[g]).days} gün önce işlendi (<{GRUP_SOGUMA_GUN})"
    return kilit


def serbest_konu_kilidi(baslik: str, url: str, havuz: list[dict], kilit: dict[str, str],
                        son_basliklar: list[str] = ()) -> str | None:
    """Havuz DIŞINDAN gelen (eski Gemini yolu / evergreen) konu soğumaya takılıyor mu? None = serbest.

    1) URL'nin öznesi kilitli  2) başlıktaki havuz öznesi kilitli
    3) başlıkta havuzda olmayan bir katalog adı var ve aynı ad son 45 günün başlıklarında geçiyor.
    """
    a = url_anahtari(url)
    if a and a in kilit:
        return f"URL öznesi '{a}': {kilit[a]}"
    for o in basliktan_ozneler(baslik, havuz):
        if o in kilit:
            return f"başlık öznesi '{o}': {kilit[o]}"

    def sik(x):
        return re.sub(r"[^a-z0-9]", "", _norm(x))
    eski = [sik(b) for b in son_basliklar]
    for m in _KATALOG_ADI.finditer(_ham_hizala(baslik, _norm(baslik))):
        ad = sik(m.group(0))
        if len(ad) >= 4 and any(ad in e for e in eski):
            return f"katalog adı '{m.group(0)}' son {SOGUMA_GUN} günde yayınlandı"
    if a:
        ad = sik(a.split(" (")[0])
        if len(ad) >= 6 and any(ad in e for e in eski):
            return f"'{a}' son {SOGUMA_GUN} günün başlıklarında geçiyor"
    return None


def son_basliklar(yuklemeler: list[dict], gun: int = SOGUMA_GUN, simdi: datetime | None = None) -> list[str]:
    """Son `gun` günde yayınlanan başlıklar (gizli videolar dahil)."""
    esik = (simdi or _utc()) - timedelta(days=gun)
    return [k.get("title", "") for k in yuklemeler
            if k.get("title") and (_tarih(k.get("zaman")) or esik) >= esik]


def son_kategoriler(kullanim: list[dict], adet: int = KATEGORI_ARALIK) -> list[str]:
    """En son işlenen `adet` videonun kategorisi (yeni → eski). Aynı videonun çift kaydı tek sayılır."""
    cikti: list[str] = []
    gorulen: list[tuple[str, datetime]] = []
    for u in reversed(kullanim):
        if not u.get("kategori"):
            continue
        # aynı koşunun 'gecmis' + 'url' + 'yukleme' kaydı: aynı özne, 3 saat içinde → tek video
        if any(a == u["anahtar"] and abs((t - u["tarih"]).total_seconds()) < 10800 for a, t in gorulen):
            continue
        gorulen.append((u["anahtar"], u["tarih"]))
        cikti.append(u["kategori"])
        if len(cikti) >= adet:
            break
    return cikti


def kategori_agirliklari(yol: Path | None = None, simdi: datetime | None = None) -> dict[str, float]:
    """Taban ağırlık × (TAZE kanal verisi varsa) kategori medyan izlenme oranı, 0,5-2,0 bandında.

    # 19 Ara: viral_patterns.json 17 Haz'dan beri bayattı ve her koşuda Gemini'ye
    # "kanıtlı viral" diye veriliyordu. Artık >14 gün eski dosya HİÇ okunmaz.
    """
    agirlik = dict(KATEGORI_AGIRLIK)
    v = _json_oku(yol or VIRAL_DOSYASI, {})
    if not isinstance(v, dict):
        return agirlik
    t = _tarih(v.get("uretim") or v.get("guncelleme_tarihi"))
    if not t or ((simdi or _utc()) - t).days > BAYAT_GUN:
        return agirlik
    med = v.get("kategori_medyan") or {}
    degerler = [x.get("medyan") for x in med.values() if isinstance(x, dict) and x.get("n", 0) >= 5 and x.get("medyan")]
    if len(degerler) < 3:
        return agirlik
    genel = sorted(degerler)[len(degerler) // 2]
    for kat, x in med.items():
        if kat in agirlik and isinstance(x, dict) and x.get("n", 0) >= 5 and x.get("medyan") and genel > 0:
            agirlik[kat] *= min(2.0, max(0.5, x["medyan"] / genel))
    return agirlik


KULLANILMIS_CARPAN = 0.35   # 19 Ara (denetim bulgu 29): daha önce işlenmiş konunun ağırlık çarpanı


def aday_sirasi(havuz: list[dict], kilit: dict[str, str], son_kat: list[str],
                rng: random.Random | None = None, agirlik: dict[str, float] | None = None,
                kullanilmis: set | None = None) -> list[dict]:
    """Kilitsiz konuların denenme sırası: önce son kategorilerin DIŞINDAKİLER (ağırlıklı karışık),
    sonra — hepsi tükenirse — son kategorilerdekiler. Kilitli özne HİÇBİR koşulda listeye girmez.

    # 19 Ara (denetim): (1) 'olgu_yok' işaretli konular (çevrimdışı ölçümde sayısal olgusu
    # yetersiz; olgu çekimi her seferinde boşa gidip 90 sn bütçeyi yiyordu) EN SONA alınır.
    # (2) kullanilmis verilirse daha önce işlenmiş konular KULLANILMIS_CARPAN ağırlıkla
    # (soğuması bitmiş eski konu yerine hiç işlenmemiş olan önce gelsin)."""
    rng = rng or random.Random()
    agirlik = agirlik or KATEGORI_AGIRLIK
    kullanilmis = kullanilmis or set()
    serbest = [k for k in havuz if k["anahtar"] not in kilit]

    def _w(k):
        w = max(agirlik.get(k["kategori"], 0.5), 0.05)
        return w * (KULLANILMIS_CARPAN if k["anahtar"] in kullanilmis else 1.0)

    def karistir(liste):
        # ağırlıklı rastgele sıra (Efraimidis–Spirakis): anahtar = u^(1/w)
        return [k for _, k in sorted(((rng.random() ** (1.0 / _w(k)), k)
                                      for k in liste), key=lambda x: -x[0])]

    olgulu = [k for k in serbest if not k.get("olgu_yok")]
    once = karistir([k for k in olgulu if k["kategori"] not in son_kat])
    sonra = karistir([k for k in olgulu if k["kategori"] in son_kat])
    return once + sonra + karistir([k for k in serbest if k.get("olgu_yok")])


def gecmise_yaz(konu: dict, kalip: str | None = None, simdi: datetime | None = None,
                yol: Path | None = None, azami: int = 1000) -> None:
    """YALNIZ gerçekten kullanılacak konuyu geçmişe yazar (özne + tarih).

    # 19 Ara: eskiden seçilen 3 URL yazılıyor, seslendirici yalnız ilkini kullanıyordu →
    # kullanılmayan 2 konu da yanıyordu. Artık tek kayıt.
    İki biçimde yazılır (ikisi de okunur):
      "ozneler": [{"ozne", "ad", "wiki", "kategori", "kalip", "tarih"}]
      "islenen_url": [..., "https://en.wikipedia.org/wiki/Titan_(moon)#cb-2026-12-19T0930-soru"]
    """
    yol = yol or GECMIS_DOSYASI
    simdi = simdi or _utc()
    g = _json_oku(yol, {})
    if not isinstance(g, dict):
        g = {}
    urller = [u for u in (g.get("islenen_url") or []) if isinstance(u, str)]
    ozneler = [o for o in (g.get("ozneler") or []) if isinstance(o, dict)]
    wiki = konu.get("wiki") or konu.get("wiki_baslik") or ""
    url = konu.get("url") or ("https://en.wikipedia.org/wiki/" + wiki.replace(" ", "_"))
    # ek = tarih+saat+başlık kalıbı: state_push.sh 'ozneler' anahtarını düşürse bile
    # hem soğuma hem kalıp rotasyonu bu dizgeden geri kurulur
    tarihli = (f"{url.split('#')[0]}{URL_TARIH_EKI}{simdi.strftime('%Y-%m-%dT%H%M')}"
               + (f"-{kalip}" if kalip in KALIPLAR else ""))
    if tarihli not in urller:
        urller.append(tarihli)
    ozneler.append({"ozne": konu.get("anahtar") or url_anahtari(url), "ad": konu.get("ad", ""),
                    "wiki": wiki, "kategori": konu.get("kategori"), "kalip": kalip,
                    "tarih": simdi.isoformat(timespec="seconds")})
    g["islenen_url"] = urller[-azami:]
    g["ozneler"] = ozneler[-azami:]
    Path(yol).write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# BAŞLIK KALIPLARI
# ---------------------------------------------------------------------------
KALIPLAR = ["nasil_neden", "cumle", "soru", "ustunluk", "ya_olsaydi", "sayi"]
KALIP_INGILIZCE = {
    "nasil_neden": ("HOW_WHY", "starts with How or Why", "How Saturn's Rings Really Look"),
    "cumle": ("STATEMENT", "short surprising TRUE statement, no number", "Venus Spins the Wrong Way"),
    "soru": ("QUESTION", "a real question the video answers, ends with ?", "Is This Moon Still Alive?"),
    "ustunluk": ("SUPERLATIVE", "biggest/fastest/hottest… ONLY if FACTS literally says so",
                 "The Tallest Volcano We Know"),
    "ya_olsaydi": ("WHAT_IF", "starts with What If, a scene built only from FACTS", "What If You Stood on Titan?"),
    "sayi": ("NUMBER", "exactly one number copied from FACTS, landing on a comparison",
             "A Year Here Lasts 18 Hours"),
}
_INGILIZCE_KALIP = {v[0]: k for k, v in KALIP_INGILIZCE.items()}
_YA_OLSAYDI_KATEGORI = {"gezegen", "uydu", "kucuk_cisim", "olusum", "yildiz", "kalinti", "kara_delik", "otegezegen"}

_USTUNLUK = re.compile(
    r"\b(biggest|largest|smallest|fastest|slowest|hottest|coldest|brightest|darkest|oldest|youngest|"
    r"heaviest|lightest|densest|tallest|highest|deepest|closest|nearest|farthest|furthest|loudest|"
    r"strangest|weirdest|deadliest|scariest|strongest|longest|shortest|windiest|wettest|driest|"
    r"most \w+|least \w+|first|only)\b", re.I)
_USTUNLUK_ES = [  # eşanlamlı kümeler — başlıktaki üstünlük, olgu metnindeki eşdeğeriyle doğrulanır
    {"biggest", "largest", "most massive", "widest"}, {"tallest", "highest"},
    {"closest", "nearest"}, {"farthest", "furthest", "most distant"},
    {"hottest"}, {"coldest"}, {"brightest", "most luminous"}, {"fastest"}, {"oldest"}, {"smallest"},
    {"densest"}, {"heaviest", "most massive"}, {"deepest"}, {"youngest"}, {"longest"}, {"strongest", "most powerful"},
    {"first"}, {"only"},
]
_SAYI_VAR = re.compile(
    r"\d|\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|fifty|sixty|"
    r"seventy|eighty|ninety|hundred|thousand|million|billion|trillion|twice|double|triple|half|dozen)\b", re.I)
_YASAK_SOZ = re.compile(
    r"\b(secret|secretly|hidden|hiding|shocking|you won'?t believe|insane|crazy|exposed|mind[- ]?blow\w*|"
    r"just (found|discovered|revealed|spotted)|breaking|scientists (are )?(shocked|baffled|terrified|stunned)|"
    r"nasa (hid|hides|admits|confirms)|nobody (knows|talks)|they don'?t want|the truth about|terrifying|"
    r"impossible|unbelievable)\b", re.I)


def baslik_kalibi(baslik: str) -> str:
    """Başlığı 6 kalıptan birine deterministik olarak sınıflar."""
    b = (baslik or "").strip()
    # katalog adındaki rakam ("NGC 3370", "Apollo 11", "TRAPPIST-1e") sayı iddiası değildir
    b = re.sub(r"\b[A-Z][A-Za-z]*[ -]?\d[\dA-Za-z.+\-]*", "X", b)
    k = b.lower()
    if re.match(r"^(what if|what would happen|what happens if)\b", k):
        return "ya_olsaydi"
    if re.match(r"^(how|why)\b", k):
        return "nasil_neden"
    if b.endswith("?"):
        return "soru"
    if _USTUNLUK.search(k) and not re.search(r"\b(first|only)\b", k) or re.search(r"\bthe (first|only)\b", k):
        return "ustunluk"
    if _SAYI_VAR.search(k):
        return "sayi"
    return "cumle"


def son_kaliplar(kullanim: list[dict], yuklemeler: list[dict] | None = None, pencere: int = 12) -> list[str]:
    """Son videoların başlık kalıpları (eski → yeni).

    Önce haberci'nin kendi kaydı (geçmişteki 'kalip'); kayıt `pencere`den azsa öncesi
    yayınlanmış başlıkların sınıflandırmasıyla tamamlanır (kayıtta 'baslik_kalibi' varsa o).
    """
    kendi: list[tuple[datetime, str, str]] = []
    for u in kullanim:
        if u.get("kalip") in KALIPLAR:
            # aynı koşunun 'gecmis' + 'url' çift kaydı: aynı özne, 3 saat içinde
            if any(a == u["anahtar"] and abs((u["tarih"] - t).total_seconds()) < 10800 for t, _, a in kendi[-6:]):
                continue
            kendi.append((u["tarih"], u["kalip"], u["anahtar"]))
    kaliplar = [k for _, k, _ in kendi][-pencere:]
    if len(kaliplar) < pencere and yuklemeler:
        ilk = kendi[0][0] if kendi else None
        onceki = []
        for k in yuklemeler:
            t = _tarih(k.get("zaman"))
            if ilk is not None and t is not None and t >= ilk - timedelta(minutes=5):
                continue
            if k.get("title"):
                onceki.append(k.get("baslik_kalibi") if k.get("baslik_kalibi") in KALIPLAR
                              else baslik_kalibi(k["title"]))
        kaliplar = onceki[-(pencere - len(kaliplar)):] + kaliplar
    return kaliplar


def kalip_sirasi(son: list[str], kategori: str | None = None, pencere: int = 12) -> list[str]:
    """Sıradaki başlık için kalıp tercih sırası (deterministik).

    son: son videoların kalıpları, eski → yeni (bkz. son_kaliplar).
    Kural: son 2 videonun kalıbı YASAK (aynı kalıp üst üste gelmez); kalanlar son `pencere`
    videoda EN AZ kullanılandan en çok kullanılana, eşitlikte en uzun süredir kullanılmayan önce.
    """
    son = [k for k in son if k in KALIPLAR][-pencere:]
    yasak = set(son[-2:])
    adaylar = [k for k in KALIPLAR if k not in yasak]
    if kategori and kategori not in _YA_OLSAYDI_KATEGORI:
        adaylar = [k for k in adaylar if k != "ya_olsaydi"]
    if not adaylar:
        adaylar = [k for k in KALIPLAR if k != (son[-1] if son else None)]

    def puan(k):
        sayi = son.count(k)
        son_gorulme = max((i for i, x in enumerate(son) if x == k), default=-1)
        return (sayi, son_gorulme, KALIPLAR.index(k))
    return sorted(adaylar, key=puan)


def _ustunluk_destekli(baslik: str, kaynak_metin: str) -> str | None:
    """Başlıktaki üstünlük iddiası olgu metninde yoksa neden döner."""
    b, m = baslik.lower(), (kaynak_metin or "").lower()
    for kume in _USTUNLUK_ES:
        bas = [s for s in kume if re.search(r"\b" + re.escape(s) + r"\b", b)]
        if not bas:
            continue
        met = [s for s in kume if re.search(r"\b" + re.escape(s) + r"\b", m)]
        if not met:
            return f"üstünlük '{bas[0]}' olgularda yok"
        # olgu yalnız "one of the largest" diyorsa başlık da öyle demeli
        hep_biri = all(re.search(r"one of (the|its|our)( \w+){0,2} " + re.escape(s), m)
                       or re.search(r"(among|amongst) the " + re.escape(s), m) for s in met)
        if hep_biri and not re.search(r"one of|among", b):
            return f"olgu 'one of the {met[0]}' diyor, başlık kesin konuşuyor"
    for mm in re.finditer(r"\b(most|least) (\w+)", b):
        if mm.group(0) not in m and not any(mm.group(0) in " ".join(k) for k in _USTUNLUK_ES):
            return f"üstünlük '{mm.group(0)}' olgularda yok"
    return None


def baslik_kapisi(baslik: str, olgular: list[str], ozet: str = "", adlar=(), eski_basliklar=(),
                  azami: int = BASLIK_AZAMI, ek_kapi=None, ilk3_pencere: int = 30) -> str | None:
    """Başlık kapısı — None = geçti. 0 API çağrısı.

    Uzunluk · yasak tıklama tuzağı sözü · üstünlük ancak olguda varsa · SAYI KAPISI (olgu dışı
    sayı yok) · birebir/ilk-3-kelime tekrarı · ek_kapi (haberci._baslik_kapisi: G7 muğlak büyüklük).
    """
    b = (baslik or "").strip()
    if len(b) < BASLIK_ASGARI:
        return "çok kısa"
    if len(b) > azami:
        return f"{len(b)} karakter (>{azami})"
    if re.search(r"[#\"“”]|[\U0001F300-\U0001FAFF☀-➿]", b):
        return "emoji/hashtag/tırnak"
    harf = [c for c in b if c.isalpha()]
    if harf and sum(c.isupper() for c in harf) / len(harf) > 0.6:
        return "TÜMÜ BÜYÜK HARF"
    # öznenin kendi adı ("Extremely Large Telescope", "Hidden Valley") kelime kapılarına takılmasın
    adsiz = b
    for ad in sorted({a for a in adlar if a}, key=len, reverse=True):
        adsiz = re.sub(re.escape(ad), "X", adsiz, flags=re.I)
    m = _YASAK_SOZ.search(adsiz)
    if m:
        return f"yasak söz '{m.group(0)}'"
    if ek_kapi is not None:
        try:
            r = ek_kapi(adsiz)
            if r:
                return r
        except Exception:
            pass
    r = _ustunluk_destekli(b, " ".join(olgular) + " " + (ozet or ""))
    if r:
        return r
    try:
        import olgu_kaynak
        ihlal = olgu_kaynak.sayi_kapisi(b, olgular, ozet=ozet, adlar=adlar)
        if ihlal:
            return "sayı kapısı: " + ihlal[0]
    except Exception as hata:   # kapı yüklenemezse SAYILI başlığı geçirme (güvenli taraf)
        if _SAYI_VAR.search(b):
            return f"sayı kapısı çalışmadı ({type(hata).__name__}) — sayılı başlık reddedildi"
    nb = re.sub(r"[^a-z0-9 ]", "", _norm(b))
    ilk3 = " ".join(nb.split()[:3])
    for e in list(eski_basliklar)[-400:]:
        ne = re.sub(r"[^a-z0-9 ]", "", _norm(e))
        if ne == nb:
            return "birebir aynı başlık daha önce yayınlandı"
    for e in (list(eski_basliklar)[-ilk3_pencere:] if ilk3_pencere > 0 else []):
        ne = re.sub(r"[^a-z0-9 ]", "", _norm(e))
        if ilk3 and " ".join(ne.split()[:3]) == ilk3:
            return f"son {ilk3_pencere} başlıktan biriyle aynı ilk 3 kelime ('{ilk3}')"
    return None


# ---------------------------------------------------------------------------
# DETERMİNİSTİK YEDEK (Gemini yok/kota bitti/çıktı kapıdan geçmedi)
# ---------------------------------------------------------------------------
def _tur_var(turler: list[str], tur: str) -> bool:
    return tur in (turler or [])


def _ilk_deger(olgular: list[str], turler: list[str], tur: str, desen: str) -> float | None:
    for s, t in zip(olgular, turler):
        if t == tur:
            m = re.search(desen, s)
            if m:
                try:
                    return float(m.group(1).replace(",", ""))
                except ValueError:
                    return None
    return None


_TANIMLIK_SON = re.compile(
    r"(Nebula|Galaxy|Galaxies|Cluster|Supercluster|Void|Wall|Spot|Belt|Cloud|Clouds|Telescope|Observatory|"
    r"Station|Remnant|Rings|Field|Arc|Attractor|Group|Complex|Stream|Bubble|Probe|Program|Event|"
    r"Pillars of Creation|Quintet|Sextet|Loop|Way|Hexagon|Shuttle|Array|Interferometer|Mission|"
    r"Magnetosphere|Atmosphere|Corona|Core|Sun|Moon|Rover|Lander|Orbiter|Experiment|Explorer|Universe|"
    r"Bang|Background|Web|Flyby|Landing|Disaster|Transit|Eclipse|Storm|Flare|Wind|Cycle|Limit|Paradox|"
    r"Effect|Zone|Disk|Horizon|Jet|Jets)$")


_YUZEYSIZ = {"Sun", "Earth", "Jupiter", "Saturn", "Uranus", "Neptune", "Great Red Spot", "Saturn's Rings",
             "Saturn's Hexagon", "Sun's Corona"}
_KUCUK_SOZCUK = {"a", "an", "the", "of", "in", "on", "at", "to", "for", "by", "and", "or", "from", "with", "as"}


def _baslik_harfi(s: str) -> str:
    """Başlık harf düzeni: 'the largest moon of Saturn' → 'the Largest Moon of Saturn' (ilk sözcük korunur)."""
    soz = s.split()
    return " ".join(w if (i == 0 or w.lower() in _KUCUK_SOZCUK or not w[0].islower()) else w[0].upper() + w[1:]
                    for i, w in enumerate(soz))


def tanimlikli_ad(konu: dict) -> str:
    """Cümle içinde kullanılacak ad: 'the Veil Nebula', 'the Sun', ama 'Titan', 'Voyager 1'."""
    ad = konu["ad"]
    if ad.lower().startswith(("the ", "a ")) or konu.get("genel"):
        return ad
    if "'s " in ad or "’s " in ad:          # "Saturn's Rings", "Halley's Comet"
        return ad
    return "the " + ad if _TANIMLIK_SON.search(ad) else ad


_RX_OZET_USTUNLUK = re.compile(
    r"\b(?:is|was|are|were|remains) (the (?:only|first|largest|biggest|smallest|brightest|closest|nearest|"
    r"hottest|coldest|tallest|highest|deepest|oldest|farthest|fastest|densest|most \w+|"
    r"(?:second|third|fourth|fifth)[- ](?:largest|brightest|closest|smallest|most \w+))\b[^.;()]{6,70})")


def _ozet_ustunlugu(ozet: str) -> str | None:
    """Wikipedia özetinin KENDİ cümlesindeki üstünlük öbeği ('the largest moon of Saturn')."""
    ilk = " ".join(re.split(r"(?<=[.!?])\s+", (ozet or "").strip())[:3])
    m = _RX_OZET_USTUNLUK.search(ilk)
    if not m:
        return None
    obek = re.split(r", | and the | and is | and was | after | which | that | where | when | with | but | [–—-] ",
                    m.group(1))[0].strip(" –—-:")
    if len(obek.split()) < 3 or re.search(r"\b(of|in|the|a|an|by|to|for|from|on|at|its|and|or)$", obek):
        return None
    return obek


def sablon_basliklari(konu: dict, paket: dict) -> dict[str, list[str]]:
    """Yalnız öznenin adı + DOĞRULANMIŞ olgu türleriyle kurulan, yanlış olamayan başlıklar.

    Gemini yokken (kota günün 3-4. videosunda bitiyor) yayın başlığı buradan gelir; bu yüzden
    her kalıp için en az bir aday üretmeye çalışır. Soru/‘how’ biçimleri iddia taşımaz;
    sayılı ve üstünlüklü biçimler değeri/öbeği doğrudan olgu satırından ya da özetten alır.
    """
    ad = konu["ad"]
    tad = tanimlikli_ad(konu)                    # cümle içi: "the Veil Nebula"
    Tad = tad[0].upper() + tad[1:]               # cümle başı: "The Veil Nebula"
    ol, tr = paket.get("olgular", []), paket.get("turler", [])
    kat = konu.get("kategori")
    genel = bool(konu.get("genel"))
    cogul = genel and ad.lower().endswith("s") or ad.lower().endswith((" rings", " pillars", " clouds", " lakes", " geysers", " galaxies"))
    fiil, Fiil = ("are", "Are") if cogul else ("is", "Is")
    c: dict[str, list[str]] = {k: [] for k in KALIPLAR}
    # NASIL / NEDEN — soru biçimi iddia taşımaz
    if not genel:
        if _tur_var(tr, "boyut"):
            c["nasil_neden"].append(f"How Big {Fiil} {tad} Really?")
        if _tur_var(tr, "uzaklik"):
            c["nasil_neden"].append(f"How Far Away {Fiil} {tad}?")
        sic = _ilk_deger(ol, tr, "sicaklik", r"(-?[\d,]+\.?\d*)\s*K\b")
        if sic is not None:
            c["nasil_neden"].append(f"How {'Hot' if sic >= 373 else 'Cold'} {Fiil} {tad} Really?")
        if _tur_var(tr, "yorunge_suresi") and kat in ("gezegen", "otegezegen", "kucuk_cisim"):
            c["nasil_neden"].append(f"How Long Is a Year on {ad}?")
        if _tur_var(tr, "kutle") and kat != "gorev":
            c["nasil_neden"].append(f"How Heavy {Fiil} {tad} Really?")
        if _tur_var(tr, "yas"):
            c["nasil_neden"].append(f"How Old {Fiil} {tad} Really?")
        if kat == "gorev" and _tur_var(tr, "tarih"):
            c["nasil_neden"].append(f"How Far Did {tad} Really Go?")
    c["nasil_neden"].append(f"How Do {ad} Really Work?" if cogul else f"How Much Do We Know About {tad}?")
    # SORU
    c["soru"].append(f"What Exactly {Fiil} {tad}?")
    if kat in ("uydu", "gezegen", "olusum", "otegezegen") and not genel and ad not in _YUZEYSIZ:
        c["soru"].append(f"What Would You See on {ad}?")
    # 19 Ara (denetim bulgu 17): "Who Discovered X?" 56 başlığın 9'unu tutuyordu (TOI-715 b,
    # GRB 221009A gibi ekip/uydu keşiflerinde anlamsız). Yalnız olguda KİŞİ adı ("discovered by")
    # varsa ve tarihsel keşif ailelerinde; listede en sona.
    if (not genel and kat in ("uydu", "gezegen", "kucuk_cisim", "bulutsu", "galaksi", "kume")
            and any(o.startswith("discovered by:") for o in ol)):
        c["soru"].append(f"Who Discovered {tad}?")
    # YA OLSAYDI — sahne olgu bloğundan kurulur
    if not genel:
        if kat in ("uydu", "olusum", "gezegen") and ad not in _YUZEYSIZ:
            c["ya_olsaydi"].append(f"What If You Stood on {ad}?")
        if kat == "kucuk_cisim":
            c["ya_olsaydi"].append(f"What If You Landed on {ad}?")
        if kat == "otegezegen":
            c["ya_olsaydi"].append(f"What If You Lived on {ad}?")
        if kat == "yildiz" and _tur_var(tr, "yaricap_au"):
            c["ya_olsaydi"].append(f"What If {ad} Replaced the Sun?")
        if kat in ("kara_delik", "kalinti"):
            c["ya_olsaydi"].append(f"What If You Got Close to {ad}?")
        # SAYI — değer doğrudan olgu satırından
        r_g = _ilk_deger(ol, tr, "boyut", r"radius: ~?([\d,]+\.?\d*) solar radii")
        if r_g and r_g >= 3:
            c["sayi"].append(f"{Tad} Is {r_g:,.0f} Times Wider Than the Sun")
        r_d = _ilk_deger(ol, tr, "boyut", r"radius: ([\d,]+\.?\d*) Earth radii")
        if r_d and r_d >= 1.5:
            c["sayi"].append(f"{Tad} Is {r_d:.1f} Times Wider Than Earth")
        uz = _ilk_deger(ol, tr, "uzaklik", r"distance from Earth: ~?([\d,]+\.?\d*) light-years")
        if uz:
            c["sayi"].append(f"{Tad} {Fiil} {uz:,.0f} Light-Years Away")
        uzm = _ilk_deger(ol, tr, "uzaklik", r"\(([\d,]+\.?\d*) million light-years\)")
        if uzm and uzm >= 1000:
            # 19 Ara (denetim bulgu 17): "2,260 Million Light-Years" → "2.3 Billion Light-Years"
            c["sayi"].append(f"{Tad} {Fiil} {uzm / 1000:.1f} Billion Light-Years Away".replace(".0 Billion", " Billion"))
        elif uzm:
            c["sayi"].append(f"{Tad} {Fiil} {uzm:,.0f} Million Light-Years Away")
        per = _ilk_deger(ol, tr, "yorunge_suresi", r"orbital period[^:]*: ([\d,]+\.?\d*) (?:Earth )?days")
        if per and per >= 1.5 and kat in ("gezegen", "otegezegen", "kucuk_cisim"):
            c["sayi"].append(f"A Year on {ad} Lasts {per:,.1f} Days".replace(".0 Days", " Days"))
        yil = _ilk_deger(ol, tr, "tarih", r"^launched: [^(]*?\b((?:19|20)\d{2})\b")
        if yil:
            c["sayi"].append(f"{Tad} Left Earth in {yil:.0f}")
        kyil = _ilk_deger(ol, tr, "kesif", r"^discovered: [^(]*?\b(1[6-9]\d{2}|20\d{2})\b")
        if kyil:
            c["sayi"].append(f"We Found {tad} in {kyil:.0f}")
    # ÜSTÜNLÜK — Wikipedia özetinin kendi öbeği
    obek = _ozet_ustunlugu(paket.get("ozet", ""))
    if obek:
        c["ustunluk"].append(f"{Tad} {Fiil} {_baslik_harfi(obek)}")
        c["ustunluk"].append(f"{ad}: {_baslik_harfi(obek[0].upper() + obek[1:])}")
    # CÜMLE — Wikipedia kısa tanımı (editörlerin yazdığı tek satır)
    # 19 Ara (denetim bulgu 17): "Boötes Void: Region of space", "WR 124: Star in the constellation
    # Sagitta" gibi SÖZLÜK başlıkları 56'nın 13'üydü. Artık yalnız SON ÇARE ('_son_care'), genel
    # tanımlar hiç kullanılmaz; yerine iddiasız ama okunur genel başlıklar eklendi.
    tanim = (paket.get("tanim") or konu.get("tanim") or "").strip().rstrip(".")
    c["_son_care"] = []
    if (tanim and len(tanim) <= 40 and not _SAYI_VAR.search(tanim)
            and not _GENEL_TANIM.match(tanim)):
        (c["ustunluk"] if _USTUNLUK.match(tanim.lower()) else c["_son_care"]).append(
            f"{ad}: {tanim[0].upper() + tanim[1:]}")
    if kat in ("gorev", "olay"):
        c["cumle"].append(f"The Story of {tad}")
    c["cumle"].append(f"A Closer Look at {tad}")
    if kat in ("bulutsu", "galaksi", "kume", "buyuk_yapi", "kalinti", "gorev"):
        c["cumle"].append(f"Inside {tad}")
    c["_son_care"].append(f"What We Know About {tad}")
    c["_son_care"].append(f"{Tad}, Explained")
    return c


_GENEL_TANIM = re.compile(
    r"^(?:an? )?(?:star|galaxy|pulsar|quasar|nebula|region of space|moon|planet|asteroid|comet|"
    r"star cluster|globular cluster|open cluster|exoplanet|black hole|supernova remnant|"
    r"(?:\w+ )?(?:star|galaxy|nebula|cluster|quasar|pulsar))"
    r"(?: in the constellation [\w ]+| of \w+)?$", re.I)


def sablon_baslik_sec(konu: dict, paket: dict, sira: list[str], eski_basliklar=(), ek_kapi=None,
                      adlar=(), son_kalip: str | None = None) -> tuple[str, str] | None:
    """Kalıp sırasına göre kapıdan geçen ilk şablon başlık → (başlık, kalıp).

    Öncelik: (1) rotasyonun izin verdiği kalıplar, ≤45 → ≤60 → ≤80 karakter (uzun katalog adları
    için sınır yalnız YEDEKTE gevşer); (2) son 2 videoda kullanılmış ama SON videonun kalıbı
    olmayanlar; (3) en son çare son videonun kalıbı (koşu başlıksız kalmasın).
    """
    aday = sablon_basliklari(konu, paket)
    izinli = list(sira)
    diger = [k for k in KALIPLAR if k not in izinli and k != son_kalip]
    son = [k for k in KALIPLAR if k not in izinli and k not in diger]

    pencere = {"n": 30}

    def _gecer(b, azami):
        return baslik_kapisi(b, paket.get("olgular", []), ozet=paket.get("ozet", ""), adlar=adlar,
                             eski_basliklar=eski_basliklar, azami=azami, ek_kapi=ek_kapi,
                             ilk3_pencere=pencere["n"]) is None

    # 19 Ara (denetim bulgu 17): "aynı ilk 3 kelime, son 30 başlık" kuralı şablon kalıplarını
    # tüketiyordu (62 konuluk benzetimde 6-11 konu başlıksız). Önce 30'lu pencere; hiçbiri
    # geçmezse 6'lı pencere (~1,5 gün) ile yeniden denenir.
    # Aşamalar (her aşama önce 30'lu, sonra 6'lı ilk-3-kelime penceresiyle):
    #   1) rotasyonun izin verdiği + diğer kalıplar ≤45 → ≤55
    #   2) son çare genel başlıklar ≤45 → ≤55 (SON videonun kalıbıyla aynıysa atlanır)
    #   3) son videonun kalıbı dahil her şey ≤45 → ≤55 → 80 (koşu başlıksız kalmasın)
    # Uzunluk kalıp grubunun DIŞINDA: eskiden izinli kalıbın 76-79 karakterlik başlığı, öteki
    # kalıpların 45'lik başlığından önce seçiliyordu.
    def asama1():
        for azami in (BASLIK_AZAMI, 55):
            for kalip in izinli + diger:
                for b in aday.get(kalip, []):
                    if _gecer(b, azami):
                        return b, kalip

    def asama2():
        for azami in (BASLIK_AZAMI, 55):
            for b in aday.get("_son_care", []):
                if baslik_kalibi(b) != son_kalip and _gecer(b, azami):
                    return b, baslik_kalibi(b)

    def asama3():
        for azami in (BASLIK_AZAMI, 55, 80):
            for kalip in izinli + diger + son:
                for b in aday.get(kalip, []):
                    if _gecer(b, azami):
                        return b, kalip
            for b in aday.get("_son_care", []):
                if _gecer(b, azami):
                    return b, baslik_kalibi(b)

    for asama in (asama1, asama2, asama3):
        for pencere["n"] in (30, 6):
            r = asama()
            if r:
                return r
    return None


# 19 Ara (denetim bulgu 18/21/25): açı satırı ilk/yalın satırı alıyordu ("Dawn Spacecraft — launch
# mass: 2684.6 lb", "Deep Impact — dimensions: 3.3 × 1.7 …") ve başlıktan BAĞIMSIZDI; özet yedeği
# 140. karakterde sözcük ortasından kesiliyordu. Artık: (1) başlığın kalıbı/sözcükleri hangi olgu
# türünü vaat ediyorsa o tür önce; (2) yoksa izleyiciye anlamlı tür sırası; (3) teknik/ham satırlar
# (fırlatma kütlesi, boyutlar, kadir, kırmızıya kayma…) hiç; (4) özet yedeği cümle sınırında.
_ACI_TUR_SIRASI = ["boyut", "uzaklik", "sicaklik", "kutle", "yorunge_suresi", "donus", "yas", "kesif",
                   "tarih", "hiz", "parlaklik", "yaricap_au", "yogunluk", "cekim", "kacis_hizi"]
_ACI_BASLIK_TUR = [
    (re.compile(r"\b(big|wide|wider|size|radius|tall|large)\b", re.I), "boyut"),
    (re.compile(r"\b(far|light-years|away|distance)\b", re.I), "uzaklik"),
    (re.compile(r"\b(hot|cold|temperature)\b", re.I), "sicaklik"),
    (re.compile(r"\b(heavy|mass|massive)\b", re.I), "kutle"),
    (re.compile(r"\b(year|orbit)\b", re.I), "yorunge_suresi"),
    (re.compile(r"\b(day|spin|spins|rotation)\b", re.I), "donus"),
    (re.compile(r"\b(old|age)\b", re.I), "yas"),
    (re.compile(r"\b(discovered|found)\b", re.I), "kesif"),
    (re.compile(r"\b(left earth|launched|go)\b", re.I), "tarih"),
]
_ACI_TEKNIK = re.compile(r"^(launch mass|dry mass|dimensions|power|apparent magnitude|absolute magnitude|"
                         r"redshift|epoch|right ascension|declination|spectral type|inclination|"
                         r"eccentricity|argument|mean anomaly|surface pressure|albedo|cospar|norad)", re.I)


def _cumle_sinirinda(metin: str, azami: int = 160) -> str:
    """Metni sözcük ortasından kesmeden kısaltır (önce cümle, sonra sözcük sınırı)."""
    metin = (metin or "").strip()
    if len(metin) <= azami:
        return metin
    cumleler = re.split(r"(?<=[.!?])\s+", metin)
    if cumleler and len(cumleler[0]) <= azami:
        return cumleler[0]
    kes = metin[:azami].rsplit(" ", 1)[0].rstrip(",;:–—- ")
    return kes + "…"


def sablon_aci(konu: dict, paket: dict, baslik: str | None = None) -> str:
    """Senaryoya 'Headline' olarak gidecek düz olgu cümlesi; başlık verilirse başlığın vaat ettiği
    olgu türü öncelikli (başlık ile açı aynı şeyi anlatsın)."""
    ad = konu["ad"]
    tad = tanimlikli_ad(konu)
    Tad = tad[0].upper() + tad[1:]
    istenen = []
    for rx, tur in _ACI_BASLIK_TUR:
        if baslik and rx.search(baslik) and tur not in istenen:
            istenen.append(tur)
    sira = istenen + [t for t in _ACI_TUR_SIRASI if t not in istenen]
    adaylar = []
    for i, (s, t) in enumerate(zip(paket.get("olgular", []), paket.get("turler", []))):
        if t in ("ad", "not", "kadir", "kirmizi_kayma", "dismerkezlik", "egim", "basinc", "ozet"):
            continue
        govde = re.sub(r"\s*\((?:Wikipedia|NASA Exoplanet Archive|derived[^)]*)\)\s*$", "", s)
        govde = govde.split(" = ")[0].strip()
        if len(govde) > (150 if t in istenen else 100) or ":" not in govde or _ACI_TEKNIK.match(govde):
            continue
        if not re.search(r"\d\s*(?:[A-Za-z°%☉⊕]|\(\d)", govde.split(":", 1)[1]) and t not in ("kesif", "tarih"):
            continue      # birimsiz değer ("1.26–2.5×10^15", "2.726 (equatorial)") açı olamaz
        oncelik = sira.index(t) if t in sira else len(sira)
        karmasa = ("±" in govde) + ("×" in govde) + govde.count(";")
        adaylar.append((oncelik, karmasa, i, govde))
    if adaylar:
        adaylar.sort()
        ozellik, deger = [x.strip() for x in adaylar[0][3].split(":", 1)]
        deger = deger.split("; ")[0].strip()      # ikinci ölçüm/açıklama ("; (light-travel)") açıda gereksiz
        ozellik = re.sub(r"\s*\(.*?\)\s*$", "", ozellik) or ozellik
        if re.search(r"(ed|ed by|ed to earth)$", ozellik) or ozellik.startswith(("discovered", "launched", "returned")):
            return f"{Tad} — {ozellik}: {deger}."          # "launched: 1 July 2023" fiildir, özellik değil
        return f"{Tad}: its {ozellik} is {deger}."
    ilk = _cumle_sinirinda(paket.get("ozet", ""), 160)
    return ilk if ilk else f"{ad}: {paket.get('tanim') or konu.get('tanim') or 'space fact'}"

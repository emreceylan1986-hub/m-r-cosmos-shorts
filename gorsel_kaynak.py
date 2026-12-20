"""
gorsel_kaynak.py — gerçek uzay GÖRÜNTÜSÜ kaynakları + klip hafızası + atıf dosyası.

# 19 Ara 2026 — NEDEN VAR (ölçüm: 29 Kas–19 Ara, 81 CB koşusu, 243 klip):
#   kliplerin yalnız %33'ü konu denetiminden geçti; %31'i denetimin REDDETTİĞİ
#   klip olduğu hâlde "son çare" diye zorla kullanıldı. NASA yolu 132 denemenin
#   97'sinde boş döndü çünkü (a) Pexels için yazılmış sorgu ("Orion Nebula JWST
#   NASA" → 0 sonuç, "Orion Nebula" → 27) NASA'ya aynen gidiyordu, (b) arşivin
#   yalnız FOTOĞRAF tarafı soruluyordu. Aynı API'nin video tarafı (8.895 video,
#   1920×1080 mp4) ve ESA/Hubble (1.715), ESA/Webb (303), ESO (4.420) video
#   arşivleri (CC BY 4.0) hiç kullanılmıyordu.
#
# Bu modül montajci.py'ye şunları verir (hepsi ANAHTARSIZ, hepsi zaman aşımlı):
#   sorgu_sadelestir()      "Orion Nebula JWST NASA" → ["Orion Nebula", "Orion"]
#   nasa_video_adaylari()   images-api.nasa.gov media_type=video
#   esa_video_adaylari()    esawebb.org / esahubble.org / eso.org video arşivleri
#   uzak_bilgi/kare/dilim   büyük dosyayı İNDİRMEDEN (HTTP range) süre, tek kare,
#                           N saniyelik dikey dilim
#   hafiza_*                kullanilan_klipler.json (videolar arası tekrar önleme)
#   atif_yaz()              kaynak_atif_<damga>.json (CC BY atıf zorunluluğu)
#
# FAIL-SOFT: buradaki her fonksiyon hata halinde boş liste / None / False döner;
# montajci eski zincire (Pexels → NASA foto → Wikimedia) düşer. Koşu bu dosya
# yüzünden ÖLMEZ.
"""
from __future__ import annotations

import html as _html
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

try:
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:                      # pragma: no cover — montajci zaten import ediyor
    FFMPEG = "ffmpeg"

PANEL_KOK = Path(__file__).parent
UA = {"User-Agent": "MR-Studio-Montajci/1.0 (shorts montaj; anahtarsiz arsiv okuma)"}
ISTEK_ZAMAN_ASIMI = 25
HEDEF_GENISLIK = 1080
HEDEF_YUKSEKLIK = 1920


# ---------------------------------------------------------------------------
# 19 Ara (denetim): AĞ BEKLEME BÜTÇESİ + SUNUCU BAŞINA DEVRE KESİCİ
# ---------------------------------------------------------------------------
# NE: (a) koşunun görsel toplama aşamasına tek bir son tarih, (b) art arda zaman
# aşımına düşen sunucuyu o koşuda kapatan devre kesici. montajci.istek_yap ve
# buradaki _istek / uzak_* (ffmpeg) çağrılarının HEPSİ aynı deftere bakar.
# NEDEN (denetim ölçümü, sanal saat, kodun kendi zaman aşımı değerleriyle): Pexels
# asılı kalınca görsel toplama 44,6 dk (7 klipte 51,7), Pexels CDN asılıyken 62,6 dk,
# her şey asılıyken 67,9 dk sürüyordu; iş zaman aşımı 35 dk (eski sürüm 2,4-7 dk).
# Sebep: yuva başına 3 sorgu × 4 deneme × 30 sn + beklemeler, hiçbir toplam sınır yok.
# ÖLÇÜM (düzeltme sonrası, aynı sanal saat): duzelt_CB_montaj/log/d04_*.log.
# Saat time.time() ile okunur (testte sanal saate bağlanabilsin diye monotonic değil).
AG_ZAMAN_ASIMI_ESIK = 2        # art arda bu kadar zaman aşımı/bağlantı hatası → sunucu kapalı
AG_SUNUCU_HATASI_ESIK = 6      # art arda bu kadar 429/5xx → sunucu kapalı
_AG = {"son": None, "sayac": {}, "kapali": {}}


def _ag_sunucu(url: str) -> str:
    """'https://images-api.nasa.gov/search' → 'nasa.gov' (alt alan adları tek sunucu
    sayılır: api/images/videos.pexels.com birlikte kapanır)."""
    try:
        from urllib.parse import urlparse
        ag = (urlparse(str(url)).netloc or "").lower().split(":")[0]
        parca = [p for p in ag.split(".") if p]
        return ".".join(parca[-2:]) if len(parca) >= 2 else (ag or "?")
    except Exception:
        return "?"


def ag_butce_baslat(saniye: float | None) -> None:
    """Bundan sonraki ağ çağrıları için son tarih (None = sınırsız). Devre kesici
    durumu KORUNUR (kapanan sunucu acil durum akışında da kapalı kalır)."""
    _AG["son"] = (time.time() + float(saniye)) if saniye else None


def ag_sifirla() -> None:
    """Koşu başı: son tarih + devre kesici defteri temizlenir."""
    _AG["son"] = None
    _AG["sayac"].clear()
    _AG["kapali"].clear()


def ag_kalan() -> float | None:
    """Son tarihe kalan saniye (None = sınır yok)."""
    return None if _AG["son"] is None else _AG["son"] - time.time()


def ag_kapali_mi(url: str) -> bool:
    return _ag_sunucu(url) in _AG["kapali"]


def ag_izin(url: str) -> str:
    """'' = çağrı yapılabilir; değilse neden (bütçe doldu / sunucu kapalı)."""
    kalan = ag_kalan()
    if kalan is not None and kalan <= 0:
        return "ağ bütçesi doldu"
    s = _ag_sunucu(url)
    if s in _AG["kapali"]:
        return f"{s} bu koşuda kapalı ({_AG['kapali'][s]})"
    return ""


def ag_zaman_asimi(url: str, istenen):
    """İstenen zaman aşımını kalan bütçeye göre kırpar (en az 3 sn)."""
    kalan = ag_kalan()
    if kalan is None or istenen is None:
        return istenen
    sinir = max(3.0, kalan)
    if isinstance(istenen, (tuple, list)):
        return tuple(min(float(x), sinir) for x in istenen)
    return min(float(istenen), sinir)


def ag_sonuc(url: str, tur: str) -> None:
    """tur: 'ok' | 'zaman' (zaman aşımı/bağlantı) | 'sunucu' (429/5xx)."""
    s = _ag_sunucu(url)
    if tur == "ok":
        _AG["sayac"].pop(s, None)
        return
    z, h = _AG["sayac"].get(s, (0, 0))
    z, h = (z + 1, h) if tur == "zaman" else (z, h + 1)
    _AG["sayac"][s] = (z, h)
    if s not in _AG["kapali"] and (z >= AG_ZAMAN_ASIMI_ESIK or h >= AG_SUNUCU_HATASI_ESIK):
        _AG["kapali"][s] = (f"art arda {z} zaman aşımı" if z >= AG_ZAMAN_ASIMI_ESIK
                            else f"art arda {h} sunucu hatası")
        print(f"   ↳ ⚡ devre kesici: {s} bu koşuda KAPATILDI ({_AG['kapali'][s]})", flush=True)


def _istek(url: str, *, params=None, zaman_asimi: int = ISTEK_ZAMAN_ASIMI,
           denemeler: int = 2, metod: str = "get"):
    """Zaman aşımlı GET/HEAD; 429/5xx ve ağ kopmasında 1 kez daha dener.
    19 Ara (denetim): ağ bütçesi + devre kesiciye bağlı (bkz. yukarıdaki not)."""
    son = None
    for d in range(denemeler):
        engel = ag_izin(url)
        if engel:
            raise requests.ConnectionError(engel)
        try:
            y = requests.request(metod, url, params=params, headers=UA,
                                 timeout=ag_zaman_asimi(url, zaman_asimi),
                                 allow_redirects=True)
            if y.status_code in (429, 500, 502, 503, 504):
                ag_sonuc(url, "sunucu")
                if d < denemeler - 1:
                    time.sleep(3 * (d + 1))
                    continue
            else:
                ag_sonuc(url, "ok")
            return y
        except requests.RequestException as h:
            son = h
            ag_sonuc(url, "zaman")
            if d < denemeler - 1 and not ag_izin(url):
                time.sleep(3 * (d + 1))
    raise son if son else RuntimeError("istek başarısız")


# ---------------------------------------------------------------------------
# Sorgu sadeleştirme
# ---------------------------------------------------------------------------
# 19 Ara canlı ölçüm (images-api.nasa.gov): 'Betelgeuse Hubble' 0 / 'Betelgeuse' 3 ·
# 'Orion Nebula JWST NASA' 0 / 'Orion Nebula' 27 · 'Pillars of Creation JWST' 0 /
# 'Pillars of Creation' 11 · 'TRAPPIST 1e rotating' 0. NASA API kelimeleri VE'liyor;
# ajans/hareket ekleri sonucu sıfırlıyor.
_AJANS_SOZ = {"nasa", "hubble", "jwst", "webb", "esa", "eso", "cassini", "juno",
              "voyager", "spitzer", "chandra", "telescope", "james", "jpl",
              "image", "images", "photo", "real", "footage", "video", "4k", "hd"}
_HAREKET_SOZ = {"rotating", "orbiting", "spinning", "flowing", "erupting",
                "exploding", "drifting", "timelapse", "flying", "through",
                "zooming", "pulsing", "animation", "animated", "simulation",
                "moving", "swirling", "glowing", "expanding", "collapsing",
                "zoom", "flyby", "flythrough", "cinematic"}
_BOS_SOZ = {"the", "a", "an", "of", "in", "on", "and", "from", "with", "space",
            "deep", "outer", "view", "shot", "scene"}


# 19 Ara (denetim): SADELEŞTİRME TABANI + ÖZEL AD KORUMASI.
# NE/NEDEN (denetim, çalıştırılarak ölçüldü): eski sürüm özel adı anlamsız sorguya
# indiriyordu — 'Voyager 2'→'2', 'Hubble Space Telescope'→'Space', 'North America
# Nebula'→'North America', 'Herschel Crater'→'Herschel', 'Comet Borrelly'→'Comet',
# 'Wolf 359'→'Wolf', 'Saturn V'→'Saturn', 'Boötes Void'→'Bo tes'. Canlı etkisi:
# NASA '2' → "ICESat-2 Beauty Pass", 'Wolf' → "Wolf Moon Rises Over the Superdome",
# 'North America' → Meksika hava radarı haritası videonun İLK klibi oldu.
# konu_havuzu.json'da 657 çok kelimeli adın 465'i tek kelimeye iniyordu.
# KURALLAR:
#   • ajans sözcüğü öznenin KENDİSİYSE (geri kalan boş/genel: 'Voyager 2', 'Hubble
#     Space Telescope', 'Cassini', 'Very Large Telescope') ajans sözcükleri ATILMAZ
#   • kısaltma, TÜR adı (Nebula, Crater, Cluster, Void…) ya da belirteç (359, V, b)
#     düşecekse DURUR: o kelimeler kimliğin parçası
#   • tek kelimelik kademe yalnız 2 kelimelik sorgudan ve kelime genel değilse
#   • yalnız rakam / genel sözcüklerden oluşan kademe atılır
#   • ASCII dışı harf korunur ('Boötes')
_GENEL_SOZ = {"space", "very", "large", "green", "bank", "north", "south", "east",
              "west", "great", "giant", "big", "little", "small", "new", "old",
              "dark", "black", "white", "red", "blue", "yellow", "comet", "messier",
              "gliese", "star", "stars", "planet", "moon", "galaxy", "nebula",
              "cluster", "ring", "rings", "system", "solar", "world", "object",
              "first", "last", "high", "low", "hot", "cold", "ice", "gas", "sky",
              "light", "wolf", "phoenix", "eagle", "cat", "crab", "horse", "ant",
              "america", "major", "minor", "alpha", "beta", "gamma", "delta",
              "ngc", "toi", "psr", "kepler", "wasp", "hat", "ross", "luyten"}
_TUR_SOZ = {"nebula", "crater", "galaxy", "cluster", "void", "telescope", "star",
            "basin", "cloud", "clouds", "rover", "moon", "planet", "belt", "wall",
            "supercluster", "group", "remnant", "pulsar", "quasar", "comet",
            "asteroid", "observatory", "probe", "lander", "orbiter", "station",
            "mons", "planitia", "mare", "vallis", "chasma", "regio", "stream",
            "dwarf", "hole", "array", "survey", "mission", "program", "rocket",
            "arm", "bubble", "loop", "field", "object", "trunk", "creation"}
_ROMEN_RE = re.compile(r"^(?:[ivx]{1,4})$", re.I)


def ascii_katla(metin: str) -> str:
    """'Boötes' → 'Bootes' (arşiv başlıkları çoğu zaman aksansız yazıyor)."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", metin or "")
                   if not unicodedata.combining(c))


def _belirtec_mi(k: str) -> bool:
    """Kimliğin parçası olan kısa ek: sayı (359), tek harf (b), Romen rakamı (V)."""
    return (any(c.isdigit() for c in k) or len(k) == 1 or bool(_ROMEN_RE.match(k)))


def _genel_mi(kelimeler: list) -> bool:
    """Kademenin TÜM kelimeleri genel / boş / yalnız rakam / <3 harf mi?"""
    for k in kelimeler:
        kl = ascii_katla(k).lower()
        if kl in _BOS_SOZ or kl in _GENEL_SOZ or kl.isdigit() or len(kl) < 3:
            continue
        return False
    return True


def sorgu_sadelestir(sorgu: str) -> list[str]:
    """Sorgunun kademeli sade halleri (asıl sorgu HARİÇ, tekrarsız, sıralı).
    'Orion Nebula JWST NASA' → ['Orion Nebula'] · 'red giant star pulsing' →
    ['red giant star', 'red giant'] · 'Voyager 2' → [] (bkz. yukarıdaki kurallar)."""
    kelimeler = re.findall(r"[^\W_][\w*'\-]*", sorgu or "")
    if not kelimeler:
        return []
    asil = " ".join(kelimeler).lower()
    ajanssiz = [k for k in kelimeler if k.lower() not in _AJANS_SOZ]
    if _genel_mi(ajanssiz):
        ajanssiz = list(kelimeler)          # ajans sözcüğü öznenin kendisi: kırpma
    hareketsiz = [k for k in ajanssiz if k.lower() not in _HAREKET_SOZ]
    cekirdek = hareketsiz or ajanssiz or kelimeler
    kademeler = [ajanssiz, hareketsiz]
    # kademeli kısalt: sondan kelime at (özne genelde başta: "Jupiter Great Red Spot")
    for n in range(len(cekirdek) - 1, 0, -1):
        dusen = cekirdek[n]
        if ascii_katla(dusen).lower() in _TUR_SOZ or _belirtec_mi(dusen):
            break                           # tür adı / belirteç kimliğin parçası
        parca = list(cekirdek[:n])
        while parca and parca[-1].lower() in _BOS_SOZ:
            parca.pop()
        if not parca or (len(parca) == 1 and len(cekirdek) != 2):
            continue
        kademeler.append(parca)
    sonuc, goren = [], {asil}
    for parca in kademeler:
        k = " ".join(parca).strip()
        # taban: yalnız rakam/boş sözcük kalan ya da TEK genel kelimeye inen kademe atılır
        # (çok kelimeli genel stok sorgusu — 'red giant star' — Pexels için geçerlidir)
        if (not k or k.lower() in goren or (len(parca) == 1 and _genel_mi(parca))
                or all(x.lower() in _BOS_SOZ or x.isdigit() or len(x) < 3 for x in parca)):
            continue
        goren.add(k.lower())
        sonuc.append(k)
    return sonuc


def ozne_sorgulari(ozne: str, wiki_baslik: str = "") -> list[str]:
    """Arşiv (NASA/ESA/ESO/Wikimedia) araması için öznenin KİMLİĞİNİ KORUYAN yazımları:
    adın kendisi, aksansız hali, ajans/hareket eki atılmış hali, Wikipedia başlığındaki
    ayrım eki ('Mercury (planet)' → 'Mercury planet'). Kısaltma YOK — 19 Ara (denetim):
    kısaltılmış tek kelime ('Wolf', 'Phoenix', 'Saturn') yanlış gök cismi getiriyordu."""
    ozne = re.sub(r"\s+", " ", ozne or "").strip()
    if not ozne:
        return []
    adaylar = [ozne, ascii_katla(ozne)]
    kelimeler = re.findall(r"[^\W_][\w*'\-]*", ozne)
    ajanssiz = [k for k in kelimeler
                if k.lower() not in _AJANS_SOZ and k.lower() not in _HAREKET_SOZ]
    if ajanssiz and not _genel_mi(ajanssiz) and len(ajanssiz) < len(kelimeler):
        adaylar.insert(0, " ".join(ajanssiz))      # 'Orion Nebula JWST' → önce sade ad
    m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", wiki_baslik or "")
    if m and len(kelimeler) == 1 and ascii_katla(m.group(1)).lower() == ascii_katla(ozne).lower():
        adaylar.append(f"{ozne} {m.group(2)}")
    sonuc, goren = [], set()
    for a in adaylar:
        a = a.strip()
        if a and a.lower() not in goren:
            goren.add(a.lower())
            sonuc.append(a)
    return sonuc


def _kimlik_parcalari(metin: str) -> list[str]:
    """Karşılaştırma için: küçük harf, aksansız, iyelik eki atılmış, harf/rakam
    sınırından bölünmüş parçalar. 'TOI-715b' → ['toi','715','b']"""
    m = re.sub(r"['’]s\b", "", ascii_katla(metin or "").lower())
    return re.findall(r"[a-z]+|\d+", m)


def ozne_tam_eslesir(ozne: str, baslik: str) -> bool:
    """Öznenin TÜM ayırt edici parçaları (sayı ve tek harf dahil: 359, v, b, cluster)
    başlıkta TAM kelime olarak geçiyor mu? 'Wolf 359' ↔ 'Wolf-Rayet 124' → False ·
    'Saturn V' ↔ 'Pan Over Saturn' → False · 'Phoenix Cluster' ↔ 'Phoenix Workspace'
    → False · 'TOI-715 b' ↔ 'Artist concept of TOI-715b' → True."""
    gerek = [k for k in _kimlik_parcalari(ozne) if k not in _BOS_SOZ or k == "space"]
    gerek = [k for k in gerek if k not in ("the", "a", "an", "of", "in", "on", "and")]
    if not gerek:
        return False
    var = set(_kimlik_parcalari(baslik))
    return all(k in var for k in gerek)


# 19 Ara (denetim): vision'dan BAĞIMSIZ şema/grafik süzgeci (başlık/dosya adı).
# Denetim karelerinde (vision yokken) 'Wavelength (microns)' eksenli spektrum grafiği
# ve beyaz zeminli 'Counts vs Discovery Year' çubuk grafik videoya girmişti.
SEMA_SOZ_RE = re.compile(
    r"chart|graph|diagram|\bmaps?\b|\bplot|position|per year|configuration|logo|"
    r"spectr|histogram|timeline|\btable\b|infographic|schematic|label+ed|annotated|"
    r"light[ \-_]?curve|size comparison|\bto scale\b|orbits?\b.*\bdiagram|"
    r"discover(?:y|ies) (?:by|per)|\bkey\b|legend|cutaway|cross[ \-]section|"
    # 19 Ara (denetim, düzeltici): 'Counts vs Discovery Year' başlıkla yakalanmıyordu
    r"\bvs\.?(?=\s)|\bversus\b|\bcounts?\b", re.I)


def sema_mi(baslik: str) -> bool:
    return bool(SEMA_SOZ_RE.search((baslik or "").replace("_", " ")))


def anlamli_kelimeler(metin: str) -> list[str]:
    """Alaka süzgeci için: ajans/hareket/boş sözcükler atılmış, ≥3 harfli ya da
    rakam içeren kelimeler (küçük harf, aksansız). 'TOI-849b NASA' → ['toi-849b']
    19 Ara (denetim): öznenin kendisi ajans sözcüğüyse ('Voyager 2') atılmaz."""
    ham = re.findall(r"[a-z0-9*\-]+", ascii_katla(metin or "").lower())
    sonuc = []
    for k in ham:
        if k in _AJANS_SOZ or k in _HAREKET_SOZ or k in _BOS_SOZ:
            continue
        if len(k) >= 3 or any(c.isdigit() for c in k):
            sonuc.append(k)
    if not sonuc or all(k.isdigit() for k in sonuc):
        sonuc = [k for k in ham if k not in _HAREKET_SOZ and k not in _BOS_SOZ
                 and (len(k) >= 3 or any(c.isdigit() for c in k))]
    return sonuc


def _alakali_mi(kelimeler: list[str], metin: str) -> bool:
    """Öznenin anlamlı kelimelerinin TAMAMI (en çok ilk 2'si) metinde geçmeli.
    Eski kural 'herhangi biri' idi: 'liquid metallic hydrogen' → 'Artemis V SLS
    Rocket' (ölçüm: denetim bulgusu, 29 Kas–19 Ara) böyle geçiyordu.
    19 Ara (denetim): karşılaştırma aksansız yapılır ('Boötes' ↔ 'Bootes')."""
    if not kelimeler:
        return True
    m = ascii_katla(metin or "").lower()
    return all(k in m for k in kelimeler[:2])


# ---------------------------------------------------------------------------
# Uzak video: indirmeden süre / kare / dilim (HTTP range)
# ---------------------------------------------------------------------------
# 19 Ara ölçüm: 238 MB'lık GSFC ~orig.mp4'ten 60. saniyedeki tek kare 2,5 sn,
# 5 sn'lik 1080×1920 dilim 3,5 sn (dosyanın tamamı inmiyor).
_AG_SECENEK = ["-rw_timeout", "20000000"]      # 20 sn (mikro-saniye) ağ sessizliği


def _uzak_calistir(url: str, komut: list, zaman_asimi: float):
    """Uzak (http) girdili ffmpeg çağrısı — 19 Ara (denetim): ağ bütçesi + devre
    kesiciye bağlı. Sunucu kapalıysa/bütçe dolduysa HİÇ çalıştırmaz (None döner);
    zaman aşımı ya da ≥18 sn süren başarısızlık 'zaman aşımı' sayılır. Yerel dosya
    yolu (testler) için defter tutulmaz."""
    uzak = str(url).lower().startswith(("http://", "https://"))
    if uzak:
        if ag_izin(url):
            return None
        kalan = ag_kalan()
        if kalan is not None:
            zaman_asimi = max(5.0, min(zaman_asimi, kalan))
    t0 = time.time()
    try:
        r = subprocess.run(komut, capture_output=True, text=True, timeout=zaman_asimi)
    except subprocess.TimeoutExpired:
        if uzak:
            ag_sonuc(url, "zaman")
        return None
    if uzak:
        hata = (r.stderr or "").lower()
        ag_hatasi = any(x in hata for x in ("timed out", "connection refused",
                                            "failed to resolve", "network is unreachable",
                                            "connection reset", "i/o error"))
        if r.returncode != 0 and (ag_hatasi or time.time() - t0 >= 18):
            ag_sonuc(url, "zaman")
        elif r.returncode == 0:
            ag_sonuc(url, "ok")
    return r


def uzak_bilgi(url: str, zaman_asimi: int = 40) -> tuple[float, int, int]:
    """(süre_sn, genişlik, yükseklik). Okunamazsa (0, 0, 0)."""
    try:
        r = _uzak_calistir(url, [FFMPEG, "-hide_banner", *_AG_SECENEK, "-i", url],
                           zaman_asimi)
        if r is None:
            return 0.0, 0, 0
        cikti = r.stderr or ""
        if re.search(r"Duration:\s*\d+:", cikti):
            ag_sonuc(url, "ok")        # '-i' tek başına rc=1 döner; süre okunduysa ağ sağlam
        sure = 0.0
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", cikti)
        if m:
            sure = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        w = h = 0
        m = re.search(r"Video:.*?\b(\d{3,5})x(\d{3,5})\b", cikti)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
        return sure, w, h
    except Exception:
        return 0.0, 0, 0


def dikey_kirpma_filtresi(olcek_w: int = HEDEF_GENISLIK,
                          olcek_h: int = HEDEF_YUKSEKLIK) -> str:
    """Yatay/kare kaynağı ortadan 9:16 kırp + hedefe ölçekle (lanczos)."""
    return (f"crop='min(iw,ih*{HEDEF_GENISLIK}/{HEDEF_YUKSEKLIK})':ih,"
            f"scale={olcek_w}:{olcek_h}:flags=lanczos,setsar=1")


def uzak_kare_al(url: str, saniye: float, hedef_jpg: Path, genislik: int = 384,
                 zaman_asimi: int = 45) -> bool:
    """Uzak videonun `saniye` anındaki karesini, videoda GÖRÜNECEĞİ dikey
    kadrajla (9:16 kırpılmış) küçük JPEG olarak yazar. Vision QC bu kareyi görür —
    arşivin kendi kapak resmi değil, gerçekten kullanılacak dilimin karesi."""
    try:
        yuk = int(round(genislik * HEDEF_YUKSEKLIK / HEDEF_GENISLIK / 2) * 2)
        _uzak_calistir(
            url,
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *_AG_SECENEK,
             "-ss", f"{max(saniye, 0):.2f}", "-i", url, "-frames:v", "1",
             "-vf", dikey_kirpma_filtresi(genislik, yuk), "-q:v", "4", str(hedef_jpg)],
            zaman_asimi)
        return hedef_jpg.exists() and hedef_jpg.stat().st_size > 500
    except Exception:
        return False


def uzak_dilim_indir(url: str, baslangic: float, sure_sn: float, hedef_mp4: Path,
                     zaman_asimi: int = 180) -> bool:
    """Uzak videodan `baslangic`tan itibaren `sure_sn` saniyelik dilimi 1080×1920
    dikey, sessiz mp4 olarak yazar. Dosyanın tamamını indirmez."""
    try:
        r = _uzak_calistir(
            url,
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *_AG_SECENEK,
             "-ss", f"{max(baslangic, 0):.2f}", "-t", f"{sure_sn + 0.4:.2f}",
             "-i", url, "-an", "-vf", dikey_kirpma_filtresi() + ",fps=30",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
             "-pix_fmt", "yuv420p", str(hedef_mp4)],
            zaman_asimi)
        return (r is not None and r.returncode == 0 and hedef_mp4.exists()
                and hedef_mp4.stat().st_size > 20_000)
    except Exception:
        return False


def kirpma_kalitesi(w: int, h: int) -> float:
    """9:16'ya ortadan kırpınca kalan genişlik / 1080 (1,0 = şişirme yok).
    1920×1080 → 0,56 · 3840×2160 → 1,13 · 1280×720 → 0,38."""
    if w <= 0 or h <= 0:
        return 0.0
    return min(w, h * HEDEF_GENISLIK / HEDEF_YUKSEKLIK) / HEDEF_GENISLIK


def ofsetler(sure: float, dilim: float, adet: int = 2) -> list[float]:
    """Videonun içinden birbirinden uzak `adet` başlangıç noktası. Baştaki jenerik
    ve sondaki logo/kapanış kartı dışarıda kalsın diye uçlar kullanılmaz."""
    if sure <= 0:
        return [0.0]
    kullanilabilir = sure - dilim - 1.0
    if kullanilabilir <= 1.0:
        return [max(0.0, (sure - dilim) / 2)]
    if sure < 20 or adet <= 1:
        return [round(min(kullanilabilir, max(0.5, sure * 0.25)), 2)]
    oranlar = {2: (0.30, 0.68), 3: (0.22, 0.50, 0.78)}.get(adet) or tuple(
        (i + 1) / (adet + 1) for i in range(adet))
    return [round(min(kullanilabilir, max(1.0, sure * o)), 2) for o in oranlar]


# ---------------------------------------------------------------------------
# NASA VIDEO arşivi
# ---------------------------------------------------------------------------
NASA_ARAMA_URL = "https://images-api.nasa.gov/search"
NASA_VARLIK_API = "https://images-api.nasa.gov/asset"
NASA_GOKBILIM_MERKEZLERI = ("JPL", "GSFC", "MSFC", "STSCI", "ARC")
# 19 Ara ölçüm (ars_nis): 8 sorgunun ilk sayfasındaki 611 videonun yalnız 68'inde
# (%11) animasyon/b-roll sinyali var; gerisi anlatımlı yapım, röportaj, KSC/HQ
# etkinlik videosu. Aşağıdaki iki liste o ayrımı yapıyor; son söz yine vision
# QC'de (kullanılacak dilimin GERÇEK karesi puanlanır).
_NASA_RED_SOZ = ("interview", "discusses", "explains", "talks about", "briefing",
                 "press conference", "news conference", "trailer", "episode",
                 "podcast", "we asked", "nasa expert", "astronaut", "crew",
                 "launch", "liveshot", "live shot", "soundbite", "remarks",
                 "ceremony", "behind the scenes", "teaser", "promo", "music video",
                 "360", "town hall", "rollout", "splashdown", "countdown",
                 "captioned", "audio description", "en español", "employee",
                 "this week", "what's up", "whats up", "tech talk", "lecture")
_NASA_SINYAL_SOZ = ("animation", "animated", "visualization", "visualisation",
                    "b-roll", "broll", "timelapse", "time-lapse", "time lapse",
                    "simulation", "artist concept", "artist's concept", "zoom",
                    "flyover", "fly-through", "flythrough", "fly through",
                    "rotating", "rotation", "no audio", "supercomputer",
                    "hyperwall", "loop", "flyby", "movie", "sequence")


# 19 Ara (denetim): NASA kayıtlarında ASIL kredi 'secondary_creator' alanında
# (canlı örnek: PIA22355 'NRAO/AUI/NSF/NASA', PIA25163 'ESA/NASA/JPL-Caltech/GBT/…',
# GSFC 'NASA, ESA, and G. Bacon (STScI)'); eski kod hepsine 'NASA/<merkez> · Public
# domain' yazıyordu. Kredi varsa o yazılır; NASA dışı kurum içeriyorsa atıf ZORUNLU
# sayılır (atif_yaz açıklama satırında öne alır); açıklamasında (c)/copyright geçen
# kayıt kullanılmaz.
_TELIF_RE = re.compile(r"©|\(c\)\s*\d{4}|\bcopyright\b(?!\s*free)|all rights reserved", re.I)
_NASA_ICI_RE = re.compile(r"nasa|jpl|caltech|gsfc|goddard|msfc|stsci|ames|arc|jsc|ksc|"
                          r"larc|grc|svs|scientific visualization studio|conceptual image lab", re.I)


def nasa_kredi(veri: dict) -> tuple[str, bool, bool]:
    """NASA arama kaydından (atıf, atıf_zorunlu, telifli_mi)."""
    merkez = (veri.get("center") or "").strip()
    kredi = re.sub(r"\s+", " ", str(veri.get("secondary_creator")
                                     or veri.get("photographer") or "")).strip(" .;,")
    metin = f"{veri.get('description') or ''} {veri.get('description_508') or ''} {kredi}"
    telifli = bool(_TELIF_RE.search(metin))
    if not kredi:
        return (f"NASA/{merkez}" if merkez else "NASA"), False, telifli
    parcalar = [x.strip() for x in re.split(r"[/,;]|\band\b", kredi) if x.strip()]
    disari = any(not _NASA_ICI_RE.search(x) for x in parcalar)
    atif = kredi[:160] if "nasa" in kredi.lower() else f"NASA / {kredi[:150]}"
    return atif, disari, telifli


def nasa_video_adaylari(sorgu: str, azami: int = 3, dilim: float = 5.0,
                        haric: set | None = None, ofset_adet: int = 2) -> list[dict]:
    """NASA video arşivinden `sorgu` için kullanılabilir (≥1080p mp4) adaylar.
    Her aday: kimlik, url, sure, boyut, ofsetler, baslik, atif, lisans, sayfa."""
    haric = haric or set()
    try:
        y = _istek(NASA_ARAMA_URL, params={"q": sorgu, "media_type": "video",
                                           "page_size": 40})
        y.raise_for_status()
        ogeler = ((y.json().get("collection") or {}).get("items")) or []
    except Exception as h:
        print(f"   ↳ NASA video '{sorgu}' aranamadı ({str(h)[:60]})", flush=True)
        return []
    kelimeler = anlamli_kelimeler(sorgu)
    on = []
    for sira, oge in enumerate(ogeler):
        veri = (oge.get("data") or [{}])[0]
        nid = veri.get("nasa_id")
        if not nid:
            continue
        baslik = veri.get("title") or nid
        etiket = " ".join(veri.get("keywords") or [])
        aciklama = (veri.get("description") or "")[:600]
        ust = f"{baslik} {etiket}".lower()
        tum = f"{ust} {aciklama} {veri.get('description_508') or ''}".lower()
        if not _alakali_mi(kelimeler, ust):
            continue
        if any(s in tum for s in _NASA_RED_SOZ) or re.search(r"\bep\.?\s*\d", tum):
            continue
        _atif, _zorunlu, _telifli = nasa_kredi(veri)
        if _telifli:
            continue
        merkez = (veri.get("center") or "").upper()
        gokbilim = merkez.startswith(NASA_GOKBILIM_MERKEZLERI)
        sinyal = sum(2 if s in baslik.lower() else 1
                     for s in _NASA_SINYAL_SOZ if s in tum)
        # 19 Ara canlı deneme: 'Jupiter' → "Lucy: Ep 5 First Flyby" (HQ) ve
        # "2022-H1_V_EuropaClipper-4" (LRC), 'black hole' → "Hubble's 29th
        # Anniversary" döndü: özne yalnız ETİKETTE geçiyordu. Kademe:
        #   A = özne BAŞLIKTA + gökbilim merkezi (GSFC/JPL/STScI/MSFC/ARC)
        #   B = özne yalnız etikette → gökbilim merkezi VE animasyon/b-roll sinyali şart
        baslikta = _alakali_mi(kelimeler, baslik.lower())
        if baslikta and (gokbilim or sinyal >= 2):
            kademe = 0
        elif gokbilim and sinyal >= 1:
            kademe = 1
        else:
            continue
        on.append({"nid": nid, "baslik": baslik, "merkez": merkez,
                   "atif": _atif, "atif_zorunlu": _zorunlu,
                   "sinyal": sinyal, "gokbilim": gokbilim, "sira": sira,
                   "kademe": kademe, "kullanilmis": f"nasav:{nid}" in haric})
    on.sort(key=lambda a: (a["kullanilmis"], a["kademe"], -min(a["sinyal"], 4),
                           a["sira"]))
    sonuc = []
    for a in on[: azami * 3]:
        if len(sonuc) >= azami:
            break
        try:
            v = _istek(f"{NASA_VARLIK_API}/{requests.utils.quote(a['nid'])}",
                       zaman_asimi=20)
            v.raise_for_status()
            hrefler = [(i.get("href") or "") for i in
                       ((v.json().get("collection") or {}).get("items") or [])]
        except Exception:
            continue
        mp4 = [h for h in hrefler if h.lower().endswith(".mp4")]
        secim = None
        for ek in ("~large.mp4", "~orig.mp4"):          # ~medium 720p: kırpma 0,38
            secim = next((h for h in mp4 if h.endswith(ek)), None)
            if secim:
                break
        if not secim:
            continue
        url = requests.utils.requote_uri(secim.replace("http://", "https://", 1))
        sure, w, h = uzak_bilgi(url)
        if sure < dilim + 1.5 or kirpma_kalitesi(w, h) < 0.55:
            continue
        sonuc.append({
            "kimlik": f"nasav:{a['nid']}", "tur": "video", "kaynak": "nasa_video",
            "url": url, "sure": sure, "boyut": (w, h),
            "ofsetler": ofsetler(sure, dilim, ofset_adet),
            "baslik": a["baslik"],
            "atif": a["atif"], "atif_zorunlu": a["atif_zorunlu"],
            "lisans": "Public domain (NASA media usage guidelines)",
            "sayfa": f"https://images.nasa.gov/details/{requests.utils.quote(a['nid'])}",
            "kullanilmis": a["kullanilmis"],
        })
    return sonuc


# ---------------------------------------------------------------------------
# ESA/Webb · ESA/Hubble · ESO video arşivleri (CC BY 4.0 — ATIF ZORUNLU)
# ---------------------------------------------------------------------------
# Lisans (19 Ara, ars_nis): esahubble.org/copyright, esawebb.org/copyright ve
# eso.org/public/outreach/copyright → "Creative Commons Attribution 4.0
# International ... clearly and visibly credited". Kullanılan her klibin kredi
# satırı atif_yaz() ile dosyaya düşer; açıklamaya eklemek YAYIN paketinin işi.
ESA_SITELER = (
    {"ad": "esa_webb", "ara": "https://esawebb.org/videos/",
     "sayfa": "https://esawebb.org/videos/{id}/", "atif": "ESA/Webb, NASA, CSA"},
    {"ad": "esa_hubble", "ara": "https://esahubble.org/videos/",
     "sayfa": "https://esahubble.org/videos/{id}/", "atif": "ESA/Hubble, NASA"},
    {"ad": "eso", "ara": "https://www.eso.org/public/videos/",
     "sayfa": "https://www.eso.org/public/videos/{id}/", "atif": "ESO"},
)
# Başlıkta bunlardan biri varsa anlatımsız B-roll'dur (19 Ara canlı arama,
# esawebb 'nebula' → 80 sonuç: "Pan of the Crab Nebula", "Zoom into the Horsehead
# Nebula", "Transition video: ..." vs "Space Sparks Episode 14: ...").
_ESA_SINYAL = ("pan ", "pan:", "pan video", "zoom", "animation", "artist",
               "impression", "fly", "3d", "time-lapse", "timelapse", "simulation",
               "visuali", "rotating", "transition", "pullout", "crossfade",
               "fade", "sequence", "tour of", "journey", "close-up", "panning")
_ESA_RED = ("hubblecast", "esocast", "space sparks", "chasing starlight",
            "chatting", "episode", "trailer", "interview", " ft.", "press",
            "fulldome", "360", " vr", "webcast", " talk", "q&a", "annotated",
            "infographic", "explained", "explainer", "news", "livestream",
            "ceremony", "anniversary message", "greeting", "compilation")
_ESA_FORMATLAR = ("ultra_hd", "hd_1080p25_screen", "hd_1080_screen")


def _esa_sure(metin: str) -> float:
    m = re.search(r"Duration:\s*</t[hd]>\s*<td[^>]*>([^<]+)</td>", metin)
    if not m:
        return 0.0
    t = m.group(1)
    dk = re.search(r"(\d+)\s*m", t)
    sn = re.search(r"(\d+)\s*s", t)
    sa = re.search(r"(\d+)\s*h", t)
    return ((int(sa.group(1)) * 3600 if sa else 0) + (int(dk.group(1)) * 60 if dk else 0)
            + (int(sn.group(1)) if sn else 0))


def _esa_atif(metin: str, varsayilan: str) -> tuple[str, bool]:
    """(kredi satırı, yapım_mı). 'Directed by/Hosted by' içeren sayfa anlatımlı
    yapımdır (sunucu, jenerik, yazı) — B-roll değil."""
    m = re.search(r'<div class="credit">(.*?)</div>', metin, re.S)
    if not m:
        return varsayilan, False
    ham = m.group(1)
    yapim = bool(re.search(r"Directed by|Hosted by|Written by|Narration", ham))
    ham = re.split(r"<br\s*/?>|</p>", ham)[0]
    duz = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", ham))).strip()
    # videonun KENDİ müziğinin kredisi bizi ilgilendirmez (sesini kullanmıyoruz);
    # açıklamada "Music: ..." görünürse kanalın müziği sanılır. Ölçüm: eso2611b
    # kredisi "... N. Risinger (skysurvey.org). Music: Johan B. Monell (...)".
    duz = re.split(r"\s*\bMusic\s*:", duz, maxsplit=1, flags=re.I)[0]
    duz = re.sub(r"\s+([),.;])", r"\1", re.sub(r"\(\s+", "(", duz)).strip(" .;,")
    return (duz[:200] or varsayilan), yapim


def esa_video_adaylari(sorgu: str, azami: int = 3, dilim: float = 5.0,
                       haric: set | None = None, ofset_adet: int = 2,
                       siteler: tuple = ESA_SITELER) -> list[dict]:
    """ESA/Webb, ESA/Hubble, ESO video arşivlerinden anlatımsız B-roll adayları."""
    haric = haric or set()
    kelimeler = anlamli_kelimeler(sorgu)
    sonuc: list[dict] = []
    for site in siteler:
        if len(sonuc) >= azami:
            break
        try:
            y = _istek(site["ara"], params={"search": sorgu})
            y.raise_for_status()
            ciftler = re.findall(
                r'data-title="([^"]*)"[^>]*?data-url="/(?:public/)?videos/([^/"]+)/"',
                y.text, re.S)
        except Exception as h:
            print(f"   ↳ {site['ad']} '{sorgu}' aranamadı ({str(h)[:60]})", flush=True)
            continue
        on, goren = [], set()
        for sira, (baslik, vid) in enumerate(ciftler):
            if vid in goren:
                continue
            goren.add(vid)
            b = _html.unescape(baslik)
            bl = f" {b.lower()} "
            if any(r in bl for r in _ESA_RED):
                continue
            if not any(s in bl for s in _ESA_SINYAL):
                continue
            if not _alakali_mi(kelimeler, bl):
                continue
            kimlik = f"{site['ad']}:{vid}"
            on.append({"vid": vid, "baslik": b, "sira": sira, "kimlik": kimlik,
                       "kullanilmis": kimlik in haric})
        on.sort(key=lambda a: (a["kullanilmis"], a["sira"]))
        site_adet = 0
        for a in on[:6]:
            if len(sonuc) >= azami or site_adet >= 2:
                break
            try:
                s = _istek(site["sayfa"].format(id=a["vid"]), zaman_asimi=20)
                s.raise_for_status()
                sayfa = s.text
            except Exception:
                continue
            atif, yapim = _esa_atif(sayfa, site["atif"])
            if yapim:
                continue
            baglar = set(re.findall(r'https?://cdn2?\.[a-z.]+/[^"\' ]+?\.mp4', sayfa))
            url = None
            for fmt in _ESA_FORMATLAR:
                url = next((u for u in baglar if f"/{fmt}/" in u), None)
                if url:
                    break
            if not url:
                continue
            sure, w, h = uzak_bilgi(url)
            if sure <= 0:
                sure = _esa_sure(sayfa)
            if sure < dilim + 1.5 or (w and kirpma_kalitesi(w, h) < 0.55):
                continue
            sonuc.append({
                "kimlik": a["kimlik"], "tur": "video", "kaynak": site["ad"],
                "url": url, "sure": sure, "boyut": (w, h),
                "ofsetler": ofsetler(sure, dilim, ofset_adet),
                "baslik": a["baslik"],
                "atif": atif if atif else site["atif"],
                "lisans": "CC BY 4.0",
                "sayfa": site["sayfa"].format(id=a["vid"]),
                "kullanilmis": a["kullanilmis"],
            })
            site_adet += 1
    return sonuc


# ---------------------------------------------------------------------------
# Klip hafızası (videolar arası tekrar)
# ---------------------------------------------------------------------------
# 19 Ara ölçüm (denetim): Pexels kaynaklı 187 klip yuvasında 108 benzersiz klip;
# 'Iceberg San 1311 KB' 15 videoda, tek yazar kabul edilen kliplerin %66'sında.
# Aynı "Dünya" klibi 3 günde 4 farklı ötegezegen diye yayınlandı.
HAFIZA_DOSYA = PANEL_KOK / "kullanilan_klipler.json"
HAFIZA_AZAMI = 200
HAFIZA_GUN = 30


def hafiza_oku(dosya: Path | None = None) -> list[dict]:
    dosya = dosya or HAFIZA_DOSYA
    try:
        veri = json.loads(dosya.read_text(encoding="utf-8"))
        if isinstance(veri, dict):
            veri = veri.get("klipler") or []
        return [k for k in veri if isinstance(k, dict) and k.get("id")]
    except Exception:
        return []


def hafiza_yakin(kayitlar: list[dict] | None = None, gun: int = HAFIZA_GUN,
                 simdi: datetime | None = None) -> set:
    """Son `gun` gün içinde kullanılmış klip kimlikleri."""
    kayitlar = hafiza_oku() if kayitlar is None else kayitlar
    simdi = simdi or datetime.now(timezone.utc)
    esik = simdi - timedelta(days=gun)
    yakin = set()
    for k in kayitlar:
        try:
            t = datetime.fromisoformat(str(k.get("t", "")).replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
        except Exception:
            continue
        if t >= esik:
            yakin.add(k["id"])
    return yakin


def hafiza_ekle(kimlikler: list[str], video: str = "", dosya: Path | None = None,
                simdi: datetime | None = None) -> bool:
    """Kullanılan klipleri deftere yazar (son HAFIZA_AZAMI kayıt). Hata → False."""
    dosya = dosya or HAFIZA_DOSYA
    try:
        simdi = simdi or datetime.now(timezone.utc)
        kayitlar = hafiza_oku(dosya)
        damga = simdi.strftime("%Y-%m-%dT%H:%M:%SZ")
        goren = set()
        for kid in kimlikler:
            if not kid or kid in goren:
                continue
            goren.add(kid)
            kayitlar.append({"id": kid, "t": damga, "video": video})
        kayitlar = kayitlar[-HAFIZA_AZAMI:]
        gecici = dosya.with_suffix(".json.tmp")
        gecici.write_text(json.dumps(kayitlar, ensure_ascii=False, indent=1),
                          encoding="utf-8")
        os.replace(gecici, dosya)
        return True
    except Exception as h:
        print(f"   ↳ klip hafızası yazılamadı ({str(h)[:80]})", flush=True)
        return False


# ---------------------------------------------------------------------------
# Atıf dosyası
# ---------------------------------------------------------------------------
def atif_yaz(damga: str, klipler: list[dict], klasor: Path,
             muzik: dict | None = None, gorsel_denetim: str | None = None) -> Path | None:
    """shorts_ciktilari/kaynak_atif_<damga>.json — kullanılan her klibin kaynağı.
    `aciklama_satiri` alanı açıklamaya AYNEN eklenebilecek hazır metindir (CC BY
    4.0 kaynaklar için zorunlu, NASA için tavsiye).
    19 Ara (denetim): `gorsel_denetim` ('denetimli' | 'denetimsiz' | 'acil') YAYIN
    paketinin isteğiyle dosyaya yazılır (yukleyici.atif_bilgisi kayda aynen alıyor)."""
    try:
        kayitlar, zorunlu, istege_bagli = [], [], []
        for sira, k in enumerate(klipler, 1):
            lisans = str(k.get("lisans") or "")
            # CC BY (her sürüm): atıf + lisans adı ŞART. NASA/Pexels: şart değil, tavsiye.
            # 19 Ara (denetim): NASA kaydında NASA dışı kurum kredisi varsa da ŞART
            sart = lisans.upper().startswith("CC BY") or bool(k.get("atif_zorunlu"))
            kayitlar.append({
                "sira": sira, "kaynak": k.get("kaynak", "?"),
                "kimlik": k.get("kimlik", ""), "baslik": k.get("baslik", ""),
                "atif": k.get("atif", ""), "lisans": lisans,
                "sayfa": k.get("sayfa", ""), "atif_zorunlu": sart,
            })
            a = re.sub(r"\s+", " ", (k.get("atif") or "")).strip()
            if not a:
                continue
            if sart:
                if lisans.upper().startswith("CC BY"):
                    a = f"{a} ({lisans})"
                if a not in zorunlu:
                    zorunlu.append(a)
            elif a not in istege_bagli:
                istege_bagli.append(a)
        # zorunlu atıflar ÖNCE ve ASLA kırpılmaz; yer kalırsa diğerleri eklenir
        # (metin ortadan kesilmez — sığmayan isteğe bağlı atıf tümüyle atlanır).
        parcalar = list(zorunlu)
        for a in istege_bagli:
            if len("; ".join(parcalar + [a])) <= 420:
                parcalar.append(a)
        satir = ("Footage & images: " + "; ".join(parcalar)) if parcalar else ""
        if any("(CC BY" in z for z in zorunlu):
            satir += ". CC BY material was cropped and edited."
        veri = {"damga": damga, "aciklama_satiri": satir, "klipler": kayitlar}
        if gorsel_denetim:
            veri["gorsel_denetim"] = gorsel_denetim
        if muzik:
            veri["muzik"] = muzik
            if muzik.get("kaynak") == "jamendo" and muzik.get("ad"):
                veri["muzik_satiri"] = (f"Music: {muzik.get('ad')} — {muzik.get('sanatci', '')}"
                                        f" (Jamendo{', ' + muzik['lisans'] if muzik.get('lisans') else ''})")
        klasor.mkdir(exist_ok=True)
        yol = klasor / f"kaynak_atif_{damga}.json"
        yol.write_text(json.dumps(veri, ensure_ascii=False, indent=1), encoding="utf-8")
        return yol
    except Exception as h:
        print(f"   ↳ atıf dosyası yazılamadı ({str(h)[:80]})", flush=True)
        return None

"""
montajci.py — Shorts Video Montaj Üreticisi

Akış (her adım terminale yazılır):
    1) En son MP3 + senaryo TXT bulunur (ses_ciktilari/)
    2) MP3 süresi mutagen ile okunur
    3) Senaryo Gemini'ye verilir → 3 görsel arama anahtar kelimesi çıkarılır
    4) Pexels Videos API'den her keyword için 9:16 portrait HD klip indirilir
       (bulunamazsa/QC red olursa NASA arşivi → Wikimedia fotoğrafı)
    5) Her klip MP3 süresinin 1/3'üne ffmpeg ile kırpılır + 1080×1920'a normalize
    6) ffmpeg concat ile birleştirilir
    7) MP3 ses parçası ffmpeg ile mux'lenir → final 1080×1920 MP4

Çıktı: sorts_ciktilari/shorts_<damga>.mp4
"""

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterable

import imageio_ffmpeg
import requests
from mutagen.mp3 import MP3

# 🔴 2 Eki — GEÇİCİ SUNUCU HATASI KOŞUYU ÇÖKERTİYORDU. 1 Eki 17:10 koşusu:
#   Pexels  → 500 Internal Server Error
#   Wikimedia → 429 Too Many Requests
# İkisi de GEÇİCİ hata; zincirde yeniden deneme olmadığı için ikisi aynı anda
# düşünce "ne Pexels ne Wikimedia bulundu" deyip tüm koşu iptal oldu (exit 4).
# 429/5xx kalıcı değildir — birkaç saniye bekleyip tekrar denemek çözer.
_GECICI_KODLAR = (429, 500, 502, 503, 504)


def istek_yap(*a, _denemeler: int = 4, **kw):
    """requests.get + geçici hatalarda artan bekleme (3·6·12·20 sn).
    Kalıcı hatada (404, 401…) beklemeden döner. Denemeler bitince son yanıtı
    OLDUĞU GİBİ döndürür — çağıran raise_for_status() ile kendi hatasını üretir,
    yani mevcut akış değişmez, araya yalnız yeniden denemeler girer."""
    import time as _t
    son = None
    for d in range(_denemeler):
        try:
            y = requests.get(*a, **kw)
            if y.status_code in _GECICI_KODLAR:
                son = requests.HTTPError(f"{y.status_code} geçici", response=y)
                if d < _denemeler - 1:
                    bekle = min(2 ** d * 3, 20)
                    print(f"  [istek] {y.status_code} geçici — {bekle}sn sonra yeniden "
                          f"({d + 1}/{_denemeler})", flush=True)
                    _t.sleep(bekle)
                    continue
            return y
        except requests.RequestException as h:   # ağ kopması da geçicidir
            son = h
            if d < _denemeler - 1:
                bekle = min(2 ** d * 3, 20)
                print(f"  [istek] ağ hatası ({str(h)[:50]}) — {bekle}sn sonra yeniden "
                      f"({d + 1}/{_denemeler})", flush=True)
                _t.sleep(bekle)
    raise son


import bridge


PANEL_KOK = Path(__file__).parent
SES_KLASORU = PANEL_KOK / "ses_ciktilari"
GECICI_KLASOR = PANEL_KOK / "gecici_video"
CIKTI_KLASOR = PANEL_KOK / "shorts_ciktilari"

PEXELS_ARAMA_URL = "https://api.pexels.com/videos/search"
HEDEF_GENISLIK = 1080
HEDEF_YUKSEKLIK = 1920
KLIP_SAYISI = 3          # 5→3: tutarlılık (viral referans tek-özne mantığı)
ISTEK_ZAMAN_ASIMI = 30
INDIRME_ZAMAN_ASIMI = 90

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

# Altyazı artık ASS dosyasında stilli geliyor (sarı keyword highlight).
# force_style GEREKMİYOR — ASS kendi [V4+ Styles] bloğunu taşır.

KEYWORD_SISTEM_PROMPTU = """You output ONLY a JSON array of exactly 3 short
visual stock-footage search queries (1–4 English words each) for a viral
YouTube Short in the SPACE / ASTRONOMY niche, IN NARRATIVE ORDER.

═══ HARD RULE — SUBJECT FIDELITY ═══
The script names a SPECIFIC subject (a planet, moon, star, nebula, galaxy,
mission, or phenomenon). Identify the PRIMARY SUBJECT and put it in ALL
THREE queries.

- 🔴 Query 1 IS THE HOOK — the first second of the video. It MUST return MOVING
  stock footage. Stock-video libraries have NO results for agency words, so
  Query 1 must NEVER contain "NASA", "Hubble", "JWST", "Cassini", "ESA" or a
  mission name — those return stills at best, and a frozen photo on second 1
  makes the viewer swipe away.
  Query 1 = subject (or its visual category) + a MOTION word:
    rotating · orbiting · spinning · flowing · erupting · exploding ·
    drifting · timelapse · flying through · zooming
  (e.g. "Jupiter planet rotating", "asteroid flying space",
   "solar flare erupting", "nebula timelapse", "galaxy spinning")
  If the exact object has no stock footage, use its CATEGORY + motion
  ("gas giant rotating" for Jupiter, "rocky asteroid spinning" for Psyche).
- Query 2 = the real-imagery shot: EXACT subject name + "NASA"/telescope/mission
  (e.g. "Europa moon NASA", "Betelgeuse Hubble", "Orion Nebula JWST").
  This is where subject fidelity lives; a still here is acceptable.
- Query 3 = atmosphere/context that PAIRS with the subject. Slightly broader
  but still space-coherent (e.g. "deep space nebula" for a galaxy story,
  NOT "blue sky" or "stock starfield").

NEVER use a generic ground-shot (city night, blue sky, sunset) as any query.
Cosmos viewers can spot non-space stock in 1 second.

If the subject is so abstract that no real footage exists (e.g. dark matter,
multiverse), use the term + "simulation" or "animation" so we get artwork.

═══ STYLE ═══
- Real NASA/ESA/JWST/Hubble imagery beats generic "outer space".
- Motion (rotating planet, expanding nebula) beats stills.
- Avoid: people in offices, sci-fi spaceship games, logos, abstract data.

Format example for a "Betelgeuse goes supernova" video:
["red supergiant star pulsing", "Betelgeuse Hubble", "supernova explosion"]
Format example for a "Jupiter's Great Red Spot" video:
["Jupiter planet rotating", "Jupiter Great Red Spot NASA", "gas giant storm"]
"""


# ---------------------------------------------------------------------------
# Yardımcılar
# ---------------------------------------------------------------------------
def _adim(numara: int, mesaj: str) -> None:
    print(f"\n[montajcı · adım {numara}] {mesaj}", flush=True)


def _alt(mesaj: str) -> None:
    print(f"   ↳ {mesaj}", flush=True)


def _jamendo_anahtarini_oku() -> str:
    """Jamendo client_id — varsa müzik devreye girer, yoksa graceful skip.
    SADECE JAMENDO_CLIENT_ID arar. Pixabay key Jamendo'da geçersiz."""
    if os.environ.get("JAMENDO_CLIENT_ID"):
        return os.environ["JAMENDO_CLIENT_ID"]
    env = PANEL_KOK / ".env"
    if env.exists():
        for satir in env.read_text(encoding="utf-8").splitlines():
            if satir.startswith("JAMENDO_CLIENT_ID="):
                return satir.split("=", 1)[1].strip().strip('"').strip("'")
    return ""  # yoksa müzik atlanır


JAMENDO_URL = "https://api.jamendo.com/v3.0/tracks/"
MUZIK_SES_DB = "-22dB"  # arka plan TTS'in altında kalsın

# 9 Ağu: uzay/kozmik ton havuzu — canlı ölçümle seçildi (verylow tempo + ticari
# kullanıma açık ccnc=false parça VEREN terimler; çok sonuç veren başta).
KOZMIK_ARAMALAR = [
    "atmospheric drone",  # 6 parça
    "deep space",         # 5
    "sci fi ambient",     # 4
    "cinematic ambient",  # 3
    "dark ambient",       # 3
    "cosmic ambient", "futuristic ambient",
]
# 20 Tem telif dersi: bu parça (Adrev claim) bir Akasha videosunu dünya genelinde
# bloklatmıştı ve HÂLÂ arama sonuçlarında çıkıyor — asla seçilmesin.
MUZIK_KARA_LISTE = ("heart chakra", "macroform")


def jamendo_muzik_indir(arama: str, hedef_mp3: Path, client_id: str) -> bool:
    """
    Jamendo'dan arka plan müziği indir — MİSTİK, YAVAŞ, TİCARİ KULLANIMA AÇIK.

    7 Ağu 2026 — üç ayrı kök sorun düzeltildi (hepsi canlı API testiyle kanıtlı):
    1) Emre talimatı: "hareketli müzik koyma, mistik/ney olsun" → `speed=verylow`
       + sabit MISTIK_ARAMALAR havuzu (eskiden görsel anahtar kelimesinden
       türetiliyordu, "prayer ambient" gibi tempolu parça getirebiliyordu).
    2) 🔴 `license_ccby` ve `duration_between` parametreleri Jamendo tarafından
       TANINMIYOR — API "not recognized" uyarısı döndürüyor. Yani 20 Tem'de telif
       koruması diye eklenen filtre AYLARDIR HİÇ ÇALIŞMAMIŞ. Doğru yazım
       `durationbetween`; lisans filtresi ise API'de yok → sonuç KOD İÇİNDE süzülüyor.
    3) Lisans gerçeği: parçaların çoğu `ccnc=true` (ticari kullanım YASAK). Kanal
       monetize hedeflediği için bunlar kullanılamaz. Artık yalnız ccnc=false
       (ticari serbest) parçalar kabul ediliyor; ccnd=false tercih ediliyor.
    """
    if not client_id:
        return False

    def _sorgu(tags: str | None):
        p = {
            "client_id": client_id, "format": "json", "limit": 30,
            "audioformat": "mp31", "search": arama,
            "durationbetween": "25_180",          # DİKKAT: alt çizgisiz (API böyle istiyor)
            "include": "musicinfo+licenses",      # lisans süzmek için şart
            "order": "relevance",                 # "random" GEÇERSİZ (20 Tem dersi)
            "speed": "verylow",                   # 7 Ağu: hareketli müzik YASAK
        }
        if tags:
            p["tags"] = tags
        r = requests.get(JAMENDO_URL, params=p, timeout=ISTEK_ZAMAN_ASIMI)
        r.raise_for_status()
        return (r.json() or {}).get("results") or []

    def _uygun(tracks):
        """Ticari kullanıma açık + kara listede olmayan parçalar."""
        temiz = []
        for tr in tracks:
            ad = f"{tr.get('name','')} {tr.get('artist_name','')}".lower()
            if any(k in ad for k in MUZIK_KARA_LISTE):
                continue
            lic = tr.get("licenses") or {}
            # ccnc=true → NonCommercial → monetize edilen kanalda KULLANILAMAZ
            if str(lic.get("ccnc", "")).lower() == "true":
                continue
            if not (tr.get("audio") or tr.get("audiodownload")):
                continue
            temiz.append(tr)
        return temiz

    try:
        # 1) dar (mistik tag'li) → 2) gevşek (tag'siz) — ikisi de lisans süzgecinden geçer
        adaylar = _uygun(_sorgu("meditation+ambient"))
        if not adaylar:
            adaylar = _uygun(_sorgu(None))
        if not adaylar:
            print(f"   ↳ Jamendo: '{arama}' için ticari-uygun mistik parça bulunamadı")
            return False

        # ccnd=false (türev serbest) olanlar öncelikli; tekdüzelik olmasın diye ilk 5'ten rastgele
        import random as _random
        tercih = [a for a in adaylar if str((a.get("licenses") or {}).get("ccnd", "")).lower() != "true"]
        havuz = (tercih or adaylar)[:5]
        sec = _random.choice(havuz)

        mp3_url = sec.get("audio") or sec.get("audiodownload")
        indir = istek_yap(mp3_url, stream=True, timeout=INDIRME_ZAMAN_ASIMI)
        indir.raise_for_status()
        with open(hedef_mp3, "wb") as f_out:
            for parca in indir.iter_content(chunk_size=1 << 15):
                f_out.write(parca)
        lic = sec.get("licenses") or {}
        print(f"   ↳ Müzik: '{sec.get('name','?')[:40]}' — {sec.get('artist_name','?')[:20]} "
              f"(ticari:✓ ccnd={lic.get('ccnd')})")
        return True
    except (requests.RequestException, KeyError, ValueError, OSError) as e:
        print(f"   ↳ Jamendo müzik indirilemedi: {e}")
        return False


# Geriye-uyum alias'ları (eski çağrılar kırılmasın)
_pixabay_anahtarini_oku = _jamendo_anahtarini_oku
pixabay_muzik_indir = jamendo_muzik_indir


def _pexels_anahtarini_oku() -> str:
    if os.environ.get("PEXELS_API_KEY"):
        return os.environ["PEXELS_API_KEY"]
    env = PANEL_KOK / ".env"
    if env.exists():
        for satir in env.read_text(encoding="utf-8").splitlines():
            if satir.startswith("PEXELS_API_KEY="):
                return satir.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError(
        "PEXELS_API_KEY .env dosyasında veya environment'ta yok. "
        "https://www.pexels.com/api adresinden ücretsiz al."
    )


def _en_son_dosya(klasor: Path, desen: str) -> Path:
    adaylar = sorted(klasor.glob(desen), key=lambda p: p.stat().st_mtime, reverse=True)
    if not adaylar:
        raise FileNotFoundError(f"Bulunamadı: {klasor}/{desen}")
    return adaylar[0]


def _ffmpeg_calistir(args: list[str], cwd: str | None = None) -> None:
    sonuc = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    if sonuc.returncode != 0:
        raise RuntimeError(f"ffmpeg hata: {sonuc.stderr.strip()}")

# --- 29 Eki: HOOK PARLAKLIGI -------------------------------------------------
# OLCUM (31 Akasha videosu, kucuk resim YAVG'si x hook QC skoru):
#     skor <=4 (hepsi PRIVATE): medyan 40  araligi   5-58
#     skor  =5                : medyan 128 araligi  69-172
#     skor >=6                : medyan 128 araligi  69-158
# TEK BIR ORTUSME YOK: dusen her videonun karesi 59'un ALTINDA, gecen her
# videonunki 69'un USTUNDE. Hook QC'nin "dark / dimly lit / lacks visual
# intrigue" gerekcesi olculebilir bir buyuklukmus.
HOOK_PARLAKLIK_TABANI = 75.0   # bu YAVG'nin altindaki hook yukseltilir
HOOK_PARLAKLIK_AZAMI_ARTIS = 0.20   # eq=brightness tavani (~51 seviye)


def _klip_parlaklik(klip: Path, sure: float = 2.0) -> float:
    """Klibin ilk saniyelerinin ortalama YAVG'si (0-255). Olculemezse -1."""
    try:
        sonuc = subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "info", "-t", f"{sure:.1f}",
             "-i", str(klip), "-vf",
             "scale=240:-2,format=yuv420p,signalstats,"
             "metadata=print:key=lavfi.signalstats.YAVG",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=60)
        degerler = [float(p.split("=")[1]) for p in sonuc.stderr.split()
                    if p.startswith("lavfi.signalstats.YAVG=")]
        return sum(degerler) / len(degerler) if degerler else -1.0
    except Exception:
        return -1.0



# ---------------------------------------------------------------------------
# Adımlar
# ---------------------------------------------------------------------------
_DAMGA_RE = re.compile(r"_(\d{8}_\d{6})\.")


def _damga(yol: Path) -> str:
    eslesme = _DAMGA_RE.search(yol.name)
    if not eslesme:
        raise RuntimeError(f"Dosya adında zaman damgası yok: {yol.name}")
    return eslesme.group(1)


def en_son_seslendirmeyi_al() -> tuple[Path, Path, Path, float]:
    """En son MP3'ü + AYNI damgalı senaryo TXT + altyazı SRT eşleştirir."""
    mp3 = _en_son_dosya(SES_KLASORU, "seslendirme_*.mp3")
    damga = _damga(mp3)
    txt = SES_KLASORU / f"senaryo_{damga}.txt"
    ass = SES_KLASORU / f"altyazi_{damga}.ass"
    if not txt.exists():
        raise FileNotFoundError(
            f"MP3 ile eşleşen senaryo yok: {txt.name} (damga {damga})"
        )
    if not ass.exists():
        raise FileNotFoundError(
            f"MP3 ile eşleşen ASS altyazı yok: {ass.name} (damga {damga})"
        )
    sure = MP3(mp3).info.length
    return mp3, txt, ass, sure


_KEYWORD_YEDEK = ['deep space nebula', 'spiral galaxy stars', 'planet in orbit', 'cosmic dust clouds', 'milky way night sky', 'supernova explosion', 'star field zoom', 'aurora from space', 'sun solar flare', 'colorful nebula clouds']


def keywordleri_uret(senaryo: str) -> list[str]:
    try:
        yanit = bridge.gemini_metin_uret(
            prompt=f"Script:\n{senaryo}",
            sistem_promptu=KEYWORD_SISTEM_PROMPTU,
            sicaklik=0.4,
            max_token=512,
        )
        eslesme = re.search(r"\[.*?\]", yanit, re.DOTALL)
        if not eslesme:
            raise RuntimeError(f"Keyword çıkışı JSON dizi değil:\n{yanit}")
        keywords = json.loads(eslesme.group(0))
        if not isinstance(keywords, list) or len(keywords) != KLIP_SAYISI:
            raise RuntimeError(
                f"Tam {KLIP_SAYISI} keyword bekleniyordu, gelen: {keywords!r}"
            )
        return [str(k).strip() for k in keywords]
    except Exception as _h:
        import random as _r
        print(f"[montajci] keyword Gemini düştü ({str(_h)[:90]}) → niş yedek keyword", flush=True)
        return _r.sample(_KEYWORD_YEDEK, KLIP_SAYISI)


WIKIMEDIA_API = "https://commons.wikimedia.org/w/api.php"
# Kaynak görsel bu ölçünün altındaysa 1080×1920'a şişerken bozulur — alınmaz.
ASGARI_GORSEL_GENISLIK = 800
ASGARI_GORSEL_YUKSEKLIK = 1000


# 🔴🔴 29 KAS 2026 — NASA GÖRSEL ARŞİVİ: CB'NİN KÖK SORUNUNA ÇÖZÜM
# ÖLÇÜM (193 vision QC kaydı, 19-28 Kas, iki kanal):
#   Akasha     : vision skor ort 6,73 · >=6 geçen %71
#   CosmoBytes : vision skor ort 3,77 · >=6 geçen %32
# Kelime bazında: calm 9,00 · burning 9,00 · dramatic 8,83 · candle 8,00 (AK sözlüğü)
#            vs  nasa 3,24 (n=25) · moon 3,07 · planet 3,22 · nebula 3,00 ·
#                supernova 3,00 · ganymede 1,75 (CB sözlüğü)
# TEŞHİS: Pexels bir YAŞAM TARZI/DOĞA kütüphanesi — uzay stoğu YOK. AK'nin konusu
# (mum, ışık, yağmur, pencere) tam Pexels'in güçlü olduğu alan; CB'nin konusu orada
# hiç yok. Sorun sorgu YAZIMI değil, KAYNAĞIN KONUYA UYMAMASI.
# ➡️ Pexels red olunca Wikimedia'dan ÖNCE NASA arşivi denenir.
#
# TELİF: NASA/JPL görselleri kamu malı; arama yanıtında 'rights' alanı boş geliyor,
# atıf tavsiye ediliyor (zorunlu değil). Anahtar/kayıt gerekmez.
#
# ⚠️ GEMINI VISION QC BU YOLDA KOŞMUYOR — bilerek:
#   (1) NASA arşivi konuya göre insan eliyle etiketli; 'ganymede' sorgusuna dönen
#       görsel GERÇEKTEN Ganymede. QC, Pexels'in 'nebula'ya dans eden insan
#       döndürmesini yakalamak için var.
#   (2) CB'nin konusu uzay; NASA'dan gelen her kare kanalın konusunda.
#   (3) Gemini kotası dar — her 5 klipten 1'i hâlihazırda denetimsiz geçiyor;
#       ikinci bir vision çağrısı o oranı büyütür.
#   Wikimedia yolunda da QC koşmuyor, yani davranış tutarlı.
NASA_ARAMA_URL = "https://images-api.nasa.gov/search"
NASA_VARLIK_URL = "https://images-assets.nasa.gov/image"
NASA_ADAY_SAYISI = 25          # arama sayfası (alaka sırasına göre gelir)
# 29 Kas ölçümü: 'ganymede' için dikey kadraja yetecek ilk görsel aramanın
# 14. sırasındaydı (PIA02574, 1026×1748). 10'da kesilince hiç bulunamıyordu.
NASA_OLCU_AZAMI = 18           # kaç adayın metadata.json'ı okunsun (istek tasarrufu)
# Asıl süzgeç NASA_KALITE_ASGARI; bu yalnız 100×100 ikonları eler. Wikimedia'nın
# 800×1000 kuralı buraya KOYULMADI: 786×1722'lik dikey bir kare o kuralla
# reddediliyordu, oysa kırpma kalitesi 0,73 — kullanılabilir.
NASA_ASGARI_KENAR = 600
NASA_KAPSAM_ASGARI = 20        # arşivde bu kadar sonuç yoksa konu NASA'da yok demektir
# 🔴 29 Kas — NASA ARŞİVİ SADECE GÖKBİLİM DEĞİL: 'moon surface' sorgusu ilk 8
# sonucun tamamını donanım/tesis fotoğrafı döndürdü (GRC 'Fission Surface Power'
# = laboratuvarda ısı borusu, KSC tesis kareleri). Kelime süzgeci bunu geçiriyordu
# çünkü başlıkta 'surface' var. Merkez + Photojournal kimliği ayrımı temiz yapıyor:
#   gökbilim sorguları → JPL/GSFC, kimlik 'PIA…' (puan 2-3)
#   'moon surface'     → JSC/GRC/KSC, kimlik 'as11-…'/'KSC-…' (puan 0)
# Puanı 2'nin altındaki aday ALINMAZ; NASA zayıfsa Wikimedia zaten sırada.
NASA_GOKBILIM_MERKEZLERI = ("JPL", "GSFC", "MSFC", "STSCI")
NASA_ASGARI_PUAN = 2
# Photojournal'da güzel kareler kadar harita/mozaik/şema da var ('Io Culann-Tohil
# Region in Color' siyah boşluklu bir mozaik, üstünde 100 km cetveli). Bunlar
# ELENMİYOR (bazen tek seçenek) ama sona atılıyor; önce düz görsel denenir.
# 'Artist Concept' listede YOK — illüstrasyonlar çoğu zaman en güzel kareler.
NASA_SEMA_SOZCUKLERI = ("map", "montage", "mosaic", "diagram", "chart", "graph",
                        "plot ", "topograph", "schematic", "stereo", "index",
                        "sketch", "cross section", "cutaway", "comparison",
                        # 29 Kas: 'Odyssey over Martian Sunrise, 3-D Artist
                        # Concept' anaglif stereo cikti — gozlukssuz kirmizi/mavi
                        # hayalet gorunuyor. Kareyi gorene kadar fark etmedim.
                        "3-d", "3d ", "anaglyph",
                        # 'Flattening of Brown Dwarf, Jupiter and Saturn
                        # (Illustration)' uzerinde INGILIZCE yazi vardi
                        # ("9.8 hour rotation"). Infografikler boyle etiketli;
                        # "artist concept" LISTEDE YOK, onlar cogu zaman en
                        # guzel kareler ve uzerlerinde yazi olmuyor.
                        "illustration", "infographic")
NASA_AZAMI_BAYT = 20 * 1024 * 1024
# 9:16'ya kırpınca kalan genişlik / 1080. 1,0 = hiç şişirme yok.
NASA_KALITE_IDEAL = 1.0
NASA_KALITE_ASGARI = 0.55

# 🔴 29 Kas — AYNI KLİP İKİ KEZ KULLANILIYORDU.
# Ölçüm (son 25 başarılı CB koşusu): 2 koşuda (%8) üç klipten ikisi AYNI dosya.
#   run 46293678539: 'sun corona erupting' ve 'sun surface NASA' → ikisi de
#   33111 KB'lik aynı Pexels videosu (normalize sonrası da 25933 KB, parlaklık 145).
#   run 45881589128: 'TOI-715 b exoplanet animation' ve 'habitable exoplanet
#   deep space' → ikisi de 23634 KB.
# Yani 32 sn'lik videonun 21 sn'si tek çekim; seyirci için video donmuş görünüyor.
# Sebep: pexels_video_indir her keyword için arama sonucunun ilk uygun videosunu
# alıyor, daha önce ne indirdiğini bilmiyor. CB'nin uzay keyword'leri Pexels'te
# aynı küçük havuza düştüğü için çakışıyor; Akasha'da 24 koşuda HİÇ olmadı
# (AK kelime dağarcığı Pexels'in güçlü olduğu alan) — bu yüzden süzgeç CB'de.
# Aynı risk NASA tarafında DAHA yüksek: sorgular daha dar, arşiv daha küçük.
_KULLANILAN_PEXELS_IDLER = set()
_KULLANILAN_NASA_IDLER = set()


def _nasa_kirpma_kalitesi(w: int, h: int) -> float:
    """Görsel 9:16'ya ortadan kırpıldığında kalan genişliğin 1080'e oranı.
    Geniş panoramalar (1594×797) burada düşük puan alır: dikey kadrajda
    genişliğin %72'si gider, kalan parça 1080'e şişerken bulanıklaşır."""
    if w <= 0 or h <= 0:
        return 0.0
    kirpma_genislik = min(w, h * HEDEF_GENISLIK / HEDEF_YUKSEKLIK)
    return kirpma_genislik / HEDEF_GENISLIK


def _nasa_gokbilim_puani(nasa_id: str, merkez: str) -> int:
    """Bu kayıt gökbilim görseli mi, donanım/tesis fotoğrafı mı? (0-3)"""
    puan = 0
    ust = (merkez or "").upper()
    if ust.startswith(NASA_GOKBILIM_MERKEZLERI):
        puan += 2
    if (nasa_id or "").upper().startswith("PIA"):   # JPL Photojournal = gezegen arşivi
        puan += 1
    return puan


def _nasa_olculer(nasa_id: str) -> tuple:
    """metadata.json'dan (genişlik, yükseklik). Okunamazsa (0, 0)."""
    try:
        y = istek_yap(f"{NASA_VARLIK_URL}/{nasa_id}/metadata.json",
                      headers={"User-Agent": "MR-Studio-Montajci/1.0"},
                      timeout=ISTEK_ZAMAN_ASIMI, _denemeler=2)
        y.raise_for_status()
        m = y.json()
        w = int(m.get("File:ImageWidth") or m.get("EXIF:ImageWidth") or 0)
        h = int(m.get("File:ImageHeight") or m.get("EXIF:ImageHeight") or 0)
        return w, h
    except Exception:
        return 0, 0


def nasa_foto_indir(keyword: str, foto_hedef: Path) -> dict:
    """NASA görsel arşivinden keyword için en alakalı+en temiz kareyi indir."""
    import re as _re
    yanit = istek_yap(
        NASA_ARAMA_URL,
        params={"q": keyword, "media_type": "image", "page_size": NASA_ADAY_SAYISI},
        headers={"User-Agent": "MR-Studio-Montajci/1.0"},
        timeout=ISTEK_ZAMAN_ASIMI,
    )
    yanit.raise_for_status()
    koleksiyon = (yanit.json().get("collection") or {})
    toplam = int(((koleksiyon.get("metadata") or {}).get("total_hits")) or 0)
    if toplam < NASA_KAPSAM_ASGARI:
        raise RuntimeError(f"'{keyword}' NASA arşivinde yok (yalnız {toplam} sonuç).")

    # alaka: sorgudaki 4+ harfli kelimelerden biri başlık/açıklama/etikette geçmeli
    kelimeler = _re.findall(r"[a-z]{4,}", keyword.lower())
    adaylar = []
    for oge in (koleksiyon.get("items") or []):
        veri = (oge.get("data") or [{}])[0]
        orig = [l.get("href") for l in (oge.get("links") or [])
                if "~orig." in (l.get("href") or "")]
        if not orig or not veri.get("nasa_id"):
            continue
        metin = " ".join([
            veri.get("title") or "",
            veri.get("description") or "",
            " ".join(veri.get("keywords") or []),
        ]).lower()
        if kelimeler and not any(k in metin for k in kelimeler):
            continue
        puan = _nasa_gokbilim_puani(veri["nasa_id"], veri.get("center") or "")
        if puan < NASA_ASGARI_PUAN:
            continue
        adaylar.append({"nasa_id": veri["nasa_id"], "url": orig[0],
                        "title": veri.get("title") or veri["nasa_id"],
                        "center": veri.get("center") or "", "puan": puan,
                        "sema": any(w in (veri.get("title") or "").lower()
                                    for w in NASA_SEMA_SOZCUKLERI),
                        "kullanilmis": veri["nasa_id"] in _KULLANILAN_NASA_IDLER})
    if not adaylar:
        raise RuntimeError(f"'{keyword}' için NASA'da gökbilim görseli yok "
                           f"(dönenler donanım/tesis karesi).")
    # kararlı sıralama: alaka sırası korunur; aynı videoda kullanılmış kareler ve
    # şemalar sona kayar. Eleme değil sıralama: başka aday yoksa yine kullanılır.
    adaylar.sort(key=lambda a: (a["kullanilmis"], a["sema"]))

    # alaka sırasında yürü: ideal kaliteyi bulan ilk adayı AL (alaka > çözünürlük),
    # bulamazsan ölçülenler arasından en iyisini kullan.
    en_iyi = None
    for aday in adaylar[:NASA_OLCU_AZAMI]:
        w, h = _nasa_olculer(aday["nasa_id"])
        if w < NASA_ASGARI_KENAR or h < NASA_ASGARI_KENAR:
            continue
        kalite = _nasa_kirpma_kalitesi(w, h)
        if kalite < NASA_KALITE_ASGARI:
            continue
        aday.update({"w": w, "h": h, "kalite": kalite})
        # Siralama: once sema OLMAYAN, sonra yuksek kalite. 29 Kas'ta yalniz
        # kaliteye bakiyordum; 'rotating planet' icin 4000x4000'lik anaglif
        # stereo kare (kalite 2,08) temiz kareleri doveriyordu.
        if kalite >= NASA_KALITE_IDEAL and not aday["sema"] and not aday["kullanilmis"]:
            en_iyi = aday
            break
        if en_iyi is None or ((aday["kullanilmis"], aday["sema"], -kalite)
                              < (en_iyi["kullanilmis"], en_iyi["sema"], -en_iyi["kalite"])):
            en_iyi = aday
    if en_iyi is None:
        raise RuntimeError(f"'{keyword}' için NASA'da dikey kadraja yetecek görsel yok.")

    indirme = istek_yap(en_iyi["url"], stream=True, timeout=INDIRME_ZAMAN_ASIMI,
                        headers={"User-Agent": "MR-Studio-Montajci/1.0"})
    indirme.raise_for_status()
    uzunluk = int(indirme.headers.get("Content-Length") or 0)
    if uzunluk > NASA_AZAMI_BAYT:
        raise RuntimeError(f"NASA görseli fazla büyük ({uzunluk // (1 << 20)} MB).")
    yazilan = 0
    with open(foto_hedef, "wb") as f:
        for parca in indirme.iter_content(chunk_size=1 << 15):
            yazilan += len(parca)
            if yazilan > NASA_AZAMI_BAYT:      # Content-Length yoksa akışta kes
                raise RuntimeError("NASA görseli fazla büyük (akış kesildi).")
            f.write(parca)
    print(f"   ↳ NASA '{keyword}' → {en_iyi['title'][:40]} "
          f"({en_iyi['w']}×{en_iyi['h']}, kalite {en_iyi['kalite']:.2f}, "
          f"{en_iyi['center'] or 'NASA'})")
    _KULLANILAN_NASA_IDLER.add(en_iyi["nasa_id"])
    return {"keyword": keyword, "url": en_iyi["url"],
            "boyut": (en_iyi["w"], en_iyi["h"]), "kaynak": "nasa",
            "title": en_iyi["title"], "nasa_id": en_iyi["nasa_id"]}



def wikimedia_foto_indir(keyword: str, foto_hedef: Path) -> dict:
    """Wikimedia Commons'tan keyword için en alakalı portrait fotoğrafı indir."""
    sonuc = istek_yap(
        WIKIMEDIA_API,
        params={
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": f"{keyword} filetype:bitmap",
            "gsrnamespace": "6",
            "gsrlimit": 8,
            "prop": "imageinfo",
            "iiprop": "url|size|mime",
            "iiurlwidth": "1080",
        },
        headers={"User-Agent": "MR-Studio-Montajci/1.0 (https://urunya.com)"},
        timeout=ISTEK_ZAMAN_ASIMI,
    )
    sonuc.raise_for_status()
    sayfalar = (sonuc.json().get("query") or {}).get("pages") or {}
    # en iyi: yüksekliği genişliğinden büyük (portrait), JPG/PNG
    aday = None
    for s in sayfalar.values():
        ii = (s.get("imageinfo") or [{}])[0]
        if not ii:
            continue
        mime = ii.get("mime", "")
        if not mime.startswith("image/"):
            continue
        w, h = ii.get("width", 0), ii.get("height", 0)
        # 15 Eyl: o video 379×391'lik bir görselle çıktı; 1080×1920'a şişince hem
        # bulanıklaştı hem yatayda %42 kırpıldı. Alt sınır kondu.
        if w < ASGARI_GORSEL_GENISLIK or h < ASGARI_GORSEL_YUKSEKLIK:
            continue
        if h <= w:
            continue
        if aday is None or h > aday["h"]:
            aday = {"url": ii.get("thumburl") or ii.get("url"), "w": w, "h": h, "title": s.get("title", "")}
    if not aday:
        raise RuntimeError(f"'{keyword}' için Wikimedia portrait foto yok.")
    indirme = istek_yap(
        aday["url"], stream=True, timeout=INDIRME_ZAMAN_ASIMI,
        headers={"User-Agent": "MR-Studio-Montajci/1.0"},
    )
    indirme.raise_for_status()
    with open(foto_hedef, "wb") as f:
        for parca in indirme.iter_content(chunk_size=1 << 15):
            f.write(parca)
    return {"keyword": keyword, "url": aday["url"], "boyut": (aday["w"], aday["h"]), "kaynak": "wikimedia", "title": aday["title"]}


def foto_video_yap(foto: Path, hedef: Path, sure_sn: float) -> None:
    """Tek foto → Ken Burns zoom'lu video (Pexels alternatifi)."""
    _ffmpeg_calistir(
        [
            "-loop", "1",
            "-i", str(foto),
            "-t", f"{sure_sn:.3f}",
            "-vf",
            f"scale={HEDEF_GENISLIK*2}:{HEDEF_YUKSEKLIK*2}:force_original_aspect_ratio=increase,"
            f"crop={HEDEF_GENISLIK*2}:{HEDEF_YUKSEKLIK*2},"
            # 14 Eyl: zoom 0,0007 → 30fps'te saniyede %2,1; 8 saniyelik klipte
            # gözle fark edilmiyordu, foto DONMUŞ görünüyordu. 3 katına çıkarıldı.
            f"zoompan=z='min(zoom+0.0022,1.35)':d=1:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"s={HEDEF_GENISLIK}x{HEDEF_YUKSEKLIK}:fps=30,setsar=1",
            "-r", "30", "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p",
            str(hedef),
        ]
    )


# 🔴 15 Eyl — QC EŞİĞİ HOOK İÇİN GEVŞETİLDİ. 14 Eyl 21:13 koşusunda Pexels ÜÇ
# klibi de buldu ama QC üçünü de reddetti ("konuyla eşleşmedi") → üçü de Wikimedia
# fotoğrafına düştü, video baştan sona hareketsiz çıktı. Sebep: QC "bu GERÇEKTEN
# Io mu?" diye soruyor; Io'nun stok videosu yok, uzay temalı genel klip 4-5 alıyor.
# Hook için hareketli+ilgili, durağan+birebir'den iyidir. 0-3 (alakasız: dans eden
# insan, ofis) hâlâ RED; 4+ kabul.
QC_ESIK_HOOK = 4      # ilk klip: hareket önceliği
QC_ESIK_DIGER = 6     # 2. ve 3. klip: özne sadakati


def _gorsel_qc_gecer_mi(klip_yolu: Path, keyword: str, baslik: str = "",
                        esik: int = QC_ESIK_DIGER) -> bool:
    """Klibin ilk karesini Gemini Vision'a sor — konuyla eşleşir mi?"""
    try:
        import gorsel_qc
        import imageio_ffmpeg
        import subprocess, tempfile
        ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        tmp_png = Path(tempfile.mktemp(suffix=".png"))
        # 1. saniyenin karesini al
        subprocess.run(
            [ffmpeg_bin, "-y", "-ss", "1", "-i", str(klip_yolu),
             "-vframes", "1", "-q:v", "2", str(tmp_png)],
            capture_output=True, timeout=20,
        )
        if not tmp_png.exists():
            return True  # frame çıkmazsa kontrolsüz geç
        sonuc = gorsel_qc.gorsel_konuyla_eslesir_mi(tmp_png, keyword, baslik, esik_skor=esik)
        tmp_png.unlink(missing_ok=True)
        return sonuc
    except Exception as h:
        print(f"   ↳ QC atlandı: {str(h)[:80]}")
        return True


def gorsel_kaynak_indir(keyword: str, hedef: Path, sure_sn: float, api_key: str, sira: int = 2,
                         baslik: str = "") -> dict:
    """
    Sıra: Pexels video → NASA foto → Wikimedia foto → son çare Pexels(QC-red).
    Faz 7: Gemini Vision QC — Pexels klibi konuyla eşleşmiyorsa fotoğrafa düşer.
    29 Kas: araya NASA arşivi girdi (CB'de Pexels uzay klibi bulamıyor, ölçüm
    yukarıda NASA_ARAMA_URL başlığında). Hiçbiri olmazsa Pexels'i ZORLA kullanır.
    """
    # 1. Pexels deneme (QC ile)
    pexels_bilgi = None
    qc_passed = True
    try:
        pexels_bilgi = pexels_video_indir(keyword, hedef, api_key)
        _esik = QC_ESIK_HOOK if sira == 1 else QC_ESIK_DIGER
        if hedef.exists() and not _gorsel_qc_gecer_mi(hedef, keyword, baslik, _esik):
            print(f"   ↳ Pexels '{keyword}' konuyla eşleşmedi (QC red) — NASA denenecek")
            # Backup'a kaydet, sonra zorla geri yüklemek için
            backup = hedef.with_suffix(".pexels_backup.mp4")
            import shutil as _sh
            _sh.copy(str(hedef), str(backup))
            qc_passed = False
            hedef.unlink(missing_ok=True)
    except (requests.RequestException, RuntimeError) as e:
        print(f"   ↳ Pexels '{keyword}' bulunamadı ({str(e)[:80]}) → NASA denenecek")
        qc_passed = False

    if qc_passed and pexels_bilgi:
        return pexels_bilgi

    foto = hedef.with_suffix(".jpg")

    # 2. NASA arşivi (29 Kas) — Pexels'te uzay stoğu yok, NASA'da var.
    #    Wikimedia'dan ÖNCE denenir: NASA konuya göre etiketli ve çözünürlüğü yüksek.
    #    Wikimedia'nın "portrait olmayan görseli alma" filtresi BURAYA UYGULANMAZ;
    #    NASA kareleri kare/yatay geliyor, kadraj kaybı _nasa_kirpma_kalitesi ile
    #    ölçülüyor ve Ken Burns zaten 1080×1920'ye çeviriyor.
    try:
        bilgi = nasa_foto_indir(keyword, foto)
        foto_video_yap(foto, hedef, sure_sn)
        bilgi["sure"] = sure_sn
        bilgi["fotograf"] = f"NASA: {bilgi.get('title','?')[:30]}"
        return bilgi
    except Exception as e:
        print(f"   ↳ NASA '{keyword}' fail ({str(e)[:80]}) → Wikimedia denenecek")

    # 3. Wikimedia deneme
    try:
        bilgi = wikimedia_foto_indir(keyword, foto)
        foto_video_yap(foto, hedef, sure_sn)
        bilgi["sure"] = sure_sn
        bilgi["fotograf"] = f"Wikimedia: {bilgi.get('title','?')[:30]}"
        return bilgi
    except Exception as e:
        print(f"   ↳ Wikimedia '{keyword}' de fail ({str(e)[:80]})")

    # 4. Son çare: Pexels backup'ı zorla kullan (QC red olsa bile)
    backup = hedef.with_suffix(".pexels_backup.mp4")
    if backup.exists():
        print(f"   ↳ Son çare: Pexels QC-red klibi zorla kullan")
        import shutil as _sh
        _sh.move(str(backup), str(hedef))
        # 18 Eki: pexels_bilgi doluysa QC-red isareti KAYBOLUYORDU; artik her
        # durumda isaretlenir, boylece montaj bu klibi hook'a koymaz.
        _zorla = dict(pexels_bilgi) if pexels_bilgi else {"sure": sure_sn}
        _zorla["fotograf"] = f"Pexels(QC-red): {keyword}"
        _zorla["qc_red"] = True
        _zorla.setdefault("boyut", (HEDEF_GENISLIK, HEDEF_YUKSEKLIK))
        return _zorla

    # 5. Hiç bulunamadıysa exception
    raise RuntimeError(f"'{keyword}' için ne Pexels ne NASA ne Wikimedia bulundu")


def pexels_video_indir(keyword: str, hedef: Path, api_key: str) -> dict:
    yanit = istek_yap(
        PEXELS_ARAMA_URL,
        params={"query": keyword, "orientation": "portrait", "size": "medium", "per_page": 8},
        headers={"Authorization": api_key},
        timeout=ISTEK_ZAMAN_ASIMI,
    )
    yanit.raise_for_status()
    veri = yanit.json()
    videolar = veri.get("videos") or []
    if not videolar:
        raise RuntimeError(f"'{keyword}' için Pexels'te portrait video yok.")

    # 24 Ağu FIX — "en yüksek çözünürlüğü al" kuralı pipeline'ı öldürüyordu.
    # Çıktı zaten 1080×1920; Pexels 4K (2160×3840) rendition sunduğunda o indiriliyor,
    # sonra ffmpeg onu küçültmek için dakikalarca uğraşıyordu. Ölçülen vaka
    # (Akasha run 23 Ağu 20:08): 4K klip → normalize 4+5+6 dk, xfade 5,5 dk,
    # 762 MB ara dosya, altyazı gömme sırasında 35 dk timeout → koşu İPTAL, slot kayıp.
    # Yeni kural: 1080×1920'yi KARŞILAYAN EN KÜÇÜK rendition; yoksa eldeki en büyüğü.
    HEDEF_YUKSEKLIK = 1920
    AZAMI_YUKSEKLIK = 2560   # üstü ffmpeg'i dakikalarca meşgul ediyor

    def _rendition(v):
        portre = [f for f in v.get("video_files", [])
                  if f.get("width", 0) < f.get("height", 0)]   # portrait emniyet
        if not portre:
            return None
        yeterli = [f for f in portre if f.get("height", 0) >= HEDEF_YUKSEKLIK]
        return (min(yeterli, key=lambda f: f.get("height", 0)) if yeterli
                else max(portre, key=lambda f: f.get("height", 0)))

    en_iyi_dosya = en_iyi_video = None
    yedek_dosya = yedek_video = None
    kullanilmis_dosya = kullanilmis_video = None
    for v in videolar:
        secim = _rendition(v)
        if not secim:
            continue
        if v.get("id") in _KULLANILAN_PEXELS_IDLER:
            # 29 Kas: bu klip aynı videoda zaten kullanıldı. Tamamen eleme YOK —
            # başka hiçbir aday kalmazsa tekrar, klipsiz kalmaktan iyidir.
            if kullanilmis_dosya is None and secim.get("height", 0) <= AZAMI_YUKSEKLIK:
                kullanilmis_dosya, kullanilmis_video = secim, v
            continue
        if secim.get("height", 0) <= AZAMI_YUKSEKLIK:
            en_iyi_dosya, en_iyi_video = secim, v
            break
        # Sadece devasa rendition sunan video → yedeğe al, önce başka video dene
        if yedek_dosya is None:
            yedek_dosya, yedek_video = secim, v
    # Sıra bilinçli: kullanılmış ama NORMAL boyutlu klip, 4K rendition'dan ÖNCE
    # gelir. Tekrar kusurdur ama 4K yolu ölçülmüş bir koşu iptaline yol açıyor
    # (23 Ağu: normalize 4+5+6 dk, altyazıda 35 dk timeout, slot kayıp).
    if en_iyi_dosya is None and kullanilmis_dosya is not None:
        print(f"  [montajcı] '{keyword}' için kullanılmamış klip kalmadı → "
              f"tekrar kaçınılamadı", flush=True)
        en_iyi_dosya, en_iyi_video = kullanilmis_dosya, kullanilmis_video
    if en_iyi_dosya is None and yedek_dosya is not None:
        print(f"  [montajcı] uygun boyutta klip yok → {yedek_dosya.get('width')}×"
              f"{yedek_dosya.get('height')} ile devam (render yavaş olabilir)", flush=True)
        en_iyi_dosya, en_iyi_video = yedek_dosya, yedek_video

    if not en_iyi_dosya:
        raise RuntimeError(f"'{keyword}' için portrait dosyası yok.")

    indirme = istek_yap(en_iyi_dosya["link"], stream=True, timeout=INDIRME_ZAMAN_ASIMI)
    indirme.raise_for_status()
    with open(hedef, "wb") as f:
        for parca in indirme.iter_content(chunk_size=1 << 15):
            f.write(parca)
    if en_iyi_video.get("id") is not None:
        _KULLANILAN_PEXELS_IDLER.add(en_iyi_video["id"])

    return {
        "keyword": keyword,
        "url": en_iyi_dosya["link"],
        "boyut": (en_iyi_dosya.get("width"), en_iyi_dosya.get("height")),
        "sure": en_iyi_video.get("duration"),
        "fotograf": en_iyi_video.get("user", {}).get("name", "?"),
    }


def klip_kirp_normalize(kaynak: Path, hedef: Path, sure_sn: float) -> None:
    """
    Kaynağı 1080×1920'a normalize eder + KEN BURNS yavaş içe-zoom (statik
    stok bile sinematik/dinamik görünür → retention). TAM `sure_sn` saniye;
    kaynak yetmezse -stream_loop -1 ile döngüye alınır.
    """
    filtre = (
        f"scale={HEDEF_GENISLIK}:{HEDEF_YUKSEKLIK}:force_original_aspect_ratio=increase,"
        f"crop={HEDEF_GENISLIK}:{HEDEF_YUKSEKLIK},"
        # 🔴 15 Eyl — ÇİFT ZOOM KALDIRILDI. Buradaki zoompan, foto_video_yap'ın
        # Ken Burns'ünün ÜSTÜNE biniyordu (1,35 × 1,15 ≈ 1,55 kat) ve kareyi
        # kırpıyordu → Emre: "bu video ekrana sığmamış". Hareket zaten kaynakta:
        # Pexels klibi hareketli, foto ise Ken Burns almış durumda.
        f"fps=30,setsar=1"
    )
    _ffmpeg_calistir(
        [
            "-stream_loop", "-1",
            "-i", str(kaynak),
            "-t", f"{sure_sn:.3f}",
            "-vf", filtre,
            "-r", "30",
            "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p",
            str(hedef),
        ]
    )


def klipleri_birlestir(klipler: list[Path], hedef: Path) -> None:
    liste = GECICI_KLASOR / "concat_list.txt"
    liste.write_text("\n".join(f"file '{p.resolve()}'" for p in klipler), encoding="utf-8")
    _ffmpeg_calistir(
        [
            "-f", "concat", "-safe", "0",
            "-i", str(liste),
            "-c", "copy",
            str(hedef),
        ]
    )


def altyazi_yak(video: Path, ass: Path, hedef: Path) -> None:
    """
    ASS altyazıyı videoya GÖMER (libass). ASS kendi stilini (sarı keyword
    highlight) taşır — force_style gerekmez. Türkçe/boşluklu path sorununu
    aşmak için dosyalar geçici klasöre ASCII adla kopyalanır.
    """
    yerel_ass = GECICI_KLASOR / "altyazi_aktif.ass"
    shutil.copyfile(ass, yerel_ass)
    yerel_video = GECICI_KLASOR / "altyazi_girdi.mp4"
    shutil.copyfile(video, yerel_video)
    yerel_cikti = GECICI_KLASOR / "altyazi_cikti.mp4"
    _ffmpeg_calistir(
        [
            "-i", "altyazi_girdi.mp4",
            "-vf", "ass=altyazi_aktif.ass",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-an",
            "altyazi_cikti.mp4",
        ],
        cwd=str(GECICI_KLASOR),
    )
    shutil.move(str(yerel_cikti), str(hedef))


def ses_mux(video: Path, mp3: Path, hedef: Path, muzik: Path | None = None) -> None:
    """
    Video + TTS sesi (+ varsa arka plan müziği) → final MP4.
    Arka plan müzik TTS'in -22dB altında, aynı süreye kırpılır.
    """
    if muzik and muzik.exists():
        _ffmpeg_calistir(
            [
                "-i", str(video),
                "-i", str(mp3),
                "-i", str(muzik),
                "-filter_complex",
                f"[2:a]volume={MUZIK_SES_DB},aloop=loop=-1:size=2e+09[bg];"
                "[1:a][bg]amix=inputs=2:duration=first:dropout_transition=2[aout]",
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest",
                "-movflags", "+faststart",
                str(hedef),
            ]
        )
    else:
        _ffmpeg_calistir(
            [
                "-i", str(video),
                "-i", str(mp3),
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest",
                "-movflags", "+faststart",
                str(hedef),
            ]
        )


# ---------------------------------------------------------------------------
# Ana akış
# ---------------------------------------------------------------------------
def main() -> int:
    try:
        GECICI_KLASOR.mkdir(exist_ok=True)
        CIKTI_KLASOR.mkdir(exist_ok=True)

        _adim(1, "En son seslendirme bulunuyor...")
        mp3, txt, ass, sure_sn = en_son_seslendirmeyi_al()
        damga = _damga(mp3)  # final MP4 kaynak MP3 ile aynı damgayı taşısın
        _alt(f"MP3:    {mp3.name}")
        _alt(f"TXT:    {txt.name}")
        _alt(f"ASS:    {ass.name}")
        _alt(f"Süre:   {sure_sn:.2f} saniye")

        senaryo = txt.read_text(encoding="utf-8").strip()
        # 18 Eki — KONU BAGLAMI. `baslik` parametresi main()'den HIC gecilmiyordu;
        # vision QC klibi yalniz arama kelimesiyle kiyasliyor, AI gorsel ureteci de
        # konuyu bilmiyordu. Senaryonun ilk cumlesi konu olarak gecirilir.
        _konu = (re.split(r"(?<=[.!?])\s+", senaryo.strip())[0] or senaryo)[:180]
        klip_basina = sure_sn / KLIP_SAYISI

        _adim(2, "Pexels API anahtarı kontrol ediliyor...")
        api_key = _pexels_anahtarini_oku()
        _alt(f"PEXELS_API_KEY uzunluğu: {len(api_key)} karakter ✓")

        _adim(3, "Senaryo Gemini'ye → 3 görsel arama keyword'ü...")
        keywords = keywordleri_uret(senaryo)
        for k in keywords:
            _alt(k)

        _adim(4, f"Görsel kaynak (Pexels → NASA → Wikimedia) — klip başına {klip_basina:.2f} sn...")
        ham_klipler: list[Path] = []
        kaynak_foto_mu: list[bool] = []
        zayif_hook_mu: list[bool] = []   # 18 Eki: fotograf VEYA QC-red klip
        for sira, kw in enumerate(keywords, 1):
            ham = GECICI_KLASOR / f"ham_{damga}_{sira}.mp4"
            bilgi = gorsel_kaynak_indir(kw, ham, klip_basina, api_key, sira=sira,
                                        baslik=_konu)
            ham_klipler.append(ham)
            _kaynak = str(bilgi.get("fotograf", ""))
            # 29 Kas: NASA da fotograf → Ken Burns; hareketsiz oldugu icin hook
            # adayi SAYILMAZ (olcum: tum klipleri red olan n=7 video Hook QC
            # 5,43 ve %29'u private). Hareketli Pexels klibi varsa o basa gelir.
            _foto = _kaynak.startswith(("Wikimedia:", "NASA:", "AI-Gemini:"))
            _qcred = bool(bilgi.get("qc_red")) or _kaynak.startswith("Pexels(QC-red):")
            kaynak_foto_mu.append(_foto)
            zayif_hook_mu.append(_foto or _qcred)
            _alt(
                f"#{sira} '{kw}' → {bilgi['boyut'][0]}×{bilgi['boyut'][1]}, "
                f"kaynak: {bilgi.get('fotograf','?')} "
                f"({ham.stat().st_size/1024:.0f} KB)"
            )

        # 🔴 14 Eyl — HOOK HAREKETLİ OLMALI. Emre: "videoların en başları hareketsiz
        # fotoğraflarla ilk izleyeni sıkıyor". Ölçüm: son 6 koşuda #1 klip HER
        # SEFERİNDE Wikimedia fotoğrafıydı (267/620/696 KB), #2 gerçek videoydu
        # (3.021/23.634 KB). Sebep: keyword prompt'u Query 1'e "NASA/teleskop"
        # zorunlu kılıyordu ve stok video kütüphanesinde o terimlerde video YOK.
        # Prompt düzeltildi; bu da son savunma: prompt tutmazsa bile ilk klip
        # fotoğrafsa, ilk HAREKETLİ klip ile yer değiştirir. Anlatı sırası en az
        # bozulsun diye tam sıralama değil, TEK TAKAS yapılır.
        # 🔴 18 Eki — HOOK ZAYIFSA TAKAS (eski: yalniz fotograf kontrolu).
        # Olcum: Akasha son 40 videonun 6'si (%15), CB'nin 3'u (%8) hook QC'den
        # (<5) dusup PRIVATE kaldi. Kosu loglarinda iki sebep var:
        #   (a) #1 klip hareketsiz fotograf,
        #   (b) #1 klip vision QC'nin REDDETTIGI ama "son care" diye zorla
        #       kullanilan alakasiz stok klip. 17 Eki 20:10 kosusu:
        #       'underwater light rays sunset' 3/10 red → zorla kullanildi →
        #       hook QC "Background water video is generic and unrelated to
        #       spirituality" 3/10 → PRIVATE.
        # Kapi kendi sorununu uretiyordu: klibi eliyor, sonra basa koyuyordu.
        # 29 Eki: artik "ilk saglam" degil, saglamlar arasindan EN PARLAK secilir.
        parlakliklar = [_klip_parlaklik(k) for k in ham_klipler]
        for _i, (_k, _p) in enumerate(zip(ham_klipler, parlakliklar), 1):
            _alt(f"#{_i} parlaklik: {_p:.0f}/255"
                 + ("  ⚠️ taban altinda" if 0 <= _p < HOOK_PARLAKLIK_TABANI else ""))
        # 🔴 19 Kas 2026 OLCUM (23 video, QC skoru + gercek #1 YAVG + canli gizlilik):
        #   KARANLIK (<75): n=10  QC ort 7,0  ·  TABAN USTU (>=75): n=13  QC ort 5,6
        #   #1 parlaklik ↔ Hook QC korelasyonu: r = -0,19  (ILISKI YOK, hafif TERS)
        #   CB'de karanlik 9 video → GIZLENEN 0. CB'de gizlenen tek video 109/255
        #   (taban USTU): "ordinary Earth clouds instead of space" = ALAKA sorunu.
        #   Takas etkisi: CB takassiz QC 7,1 → takasli 6,0 (AK'de 6,0 → 5,2).
        # 29 Eki'nin 75 tabani KUCUK RESIM YAVG'sine dayaniyordu; kucuk resim videonun
        # ORTASINDAN aliniyor, hook'un karesi orada yok → taban yanlis temele oturmus.
        # Uzay icerigi zaten karanliktir (41/255 → 8/10 ornekleri var).
        # Artik takas yalniz #1 GERCEKTEN kullanilamazsa (QC-red / fotograf).
        if zayif_hook_mu and zayif_hook_mu[0]:
            # 17 Kas 2026 OLCUM (AKASHA 29 kosu): takas yapilan kosularda gizlenme
            # 6/9 = %67, takassizlarda 1/20 = %5. Gizlenme gerekceleri KARANLIK degil
            # SIKICI: "Generic bokeh", "Generic beach landscape", "Boring shot of a bird".
            # Sebep: Query 1 = INSAN/duygu, Query 2 = ATMOSFER/DOGA (peyzaj), Query 3 =
            # SEMBOL. "En parlak" secmek peyzaji basa aliyordu — montajci talimatinin
            # ("yakin cekim insan yuzu > genis peyzaj") tam tersi.
            # Artik ALAKA onceligi: taban ustu adaylar arasindan EN DUSUK INDEKS.
            # Hicbiri taban ustu degilse eski davranis (en parlak) korunur.
            _adaylar = [i for i, z in enumerate(zayif_hook_mu) if not z]
            _yeterli = [i for i in _adaylar
                        if parlakliklar[i] >= HOOK_PARLAKLIK_TABANI]
            saglam = (_yeterli[0] if _yeterli
                      else (max(_adaylar, key=lambda i: parlakliklar[i])
                            if _adaylar else None))
            if saglam == 0:
                saglam = None   # zaten en iyisi basta, takasa gerek yok
            if saglam is not None:
                ham_klipler[0], ham_klipler[saglam] = ham_klipler[saglam], ham_klipler[0]
                zayif_hook_mu[0], zayif_hook_mu[saglam] = (
                    zayif_hook_mu[saglam], zayif_hook_mu[0])
                if saglam < len(kaynak_foto_mu):
                    kaynak_foto_mu[0], kaynak_foto_mu[saglam] = (
                        kaynak_foto_mu[saglam], kaynak_foto_mu[0])
                parlakliklar[0], parlakliklar[saglam] = (
                    parlakliklar[saglam], parlakliklar[0])
                _alt(f"🔄 hook kurtarma: #{saglam+1} basa alindi "
                     f"(parlaklik {parlakliklar[0]:.0f})")
            else:
                _alt("⚠️ uygun hook yok — ilk klip kaliyor")

        _adim(5, f"Her klip 1080×1920'a kırpılıp normalize ediliyor...")
        normal_klipler: list[Path] = []
        for sira, ham in enumerate(ham_klipler, 1):
            normal = GECICI_KLASOR / f"normal_{damga}_{sira}.mp4"
            klip_kirp_normalize(ham, normal, klip_basina)
            normal_klipler.append(normal)
            _alt(f"#{sira} → {normal.name} ({normal.stat().st_size/1024:.0f} KB)")

        _adim(6, "Klipler ffmpeg concat ile birleştiriliyor...")
        birlesik = GECICI_KLASOR / f"birlesik_{damga}.mp4"
        klipleri_birlestir(normal_klipler, birlesik)
        _alt(f"birlesik → {birlesik.name} ({birlesik.stat().st_size/1024:.0f} KB)")

        _adim(7, "ASS altyazı (sarı keyword highlight) videoya gömülüyor...")
        altyazili = GECICI_KLASOR / f"altyazili_{damga}.mp4"
        altyazi_yak(birlesik, ass, altyazili)
        _alt(f"altyazılı → {altyazili.name} ({altyazili.stat().st_size/1024:.0f} KB)")

        _adim(8, "Arka plan müzik — önce Suno kütüphane, sonra Jamendo CC fallback...")
        muzik_yolu = GECICI_KLASOR / f"bgm_{damga}.mp3"
        muzik_var = False

        # 1. öncelik: Suno Pro elle üretilmiş kütüphane (suno_tracks/*.mp3)
        try:
            import suno_kutuphane
            suno_yolu = suno_kutuphane.track_sec(keywords[0] if keywords else None)
            if suno_yolu and Path(suno_yolu).exists():
                # NOT: 'shutil' modül seviyesinde import edili — local 'import shutil'
                # kullanma; Python local-scope shadowing modül sonundaki shutil.rmtree'yi
                # bozar (UnboundLocalError).
                import shutil as _shutil
                _shutil.copy(suno_yolu, muzik_yolu)
                muzik_var = True
                _alt(f"Müzik (Suno): {Path(suno_yolu).name} → {muzik_yolu.name}")
        except Exception as h:
            _alt(f"Suno kütüphane atlandı: {h}")

        # 2. fallback: Jamendo CC API
        if not muzik_var:
            muzik_key = _jamendo_anahtarini_oku()
            if not muzik_key:
                _alt("Müzik atlandı: Jamendo key yok + Suno kütüphane boş.")
            else:
                # 9 Ağu: görsel anahtar kelimesinden türetme KALDIRILDI (tempolu parça
                # getirebiliyordu). Sabit ton havuzu + speed=verylow; ticari-uygun havuz
                # dar olduğu için bir terim boş dönerse SIRADAKİNİ dener.
                import random as _rnd
                _havuz = _rnd.sample(KOZMIK_ARAMALAR, len(KOZMIK_ARAMALAR))
                muzik_var = False
                for muzik_arama in _havuz[:4]:
                    _alt(f"DEBUG: Jamendo arama sorgusu='{muzik_arama}'")
                    if jamendo_muzik_indir(muzik_arama, muzik_yolu, muzik_key):
                        muzik_var = True
                        break
                if muzik_var:
                    _alt(f"Müzik (Jamendo): '{muzik_arama}' → {muzik_yolu.name} ({muzik_yolu.stat().st_size/1024:.0f} KB)")
                else:
                    _alt(f"Müzik atlandı: Jamendo aramasından dosya gelmedi.")

        _adim(9, "TTS + müzik mux'lanıyor → final MP4...")
        final = CIKTI_KLASOR / f"shorts_{damga}.mp4"
        ses_mux(altyazili, mp3, final, muzik_yolu if muzik_var else None)
        boyut_mb = final.stat().st_size / (1024 * 1024)
        _alt(f"FİNAL: {final.name} ({boyut_mb:.2f} MB)")

        print(f"\n[montajcı] HAZIR ✓  → {final}")
        return 0

    except FileNotFoundError as hata:
        print(f"[montajcı] Veri eksik: {hata}", file=sys.stderr)
        return 2
    except requests.RequestException as hata:
        print(f"[montajcı] Pexels/HTTP hatası: {hata}", file=sys.stderr)
        return 3
    except RuntimeError as hata:
        print(f"[montajcı] Çalışma hatası: {hata}", file=sys.stderr)
        return 4
    except OSError as hata:
        print(f"[montajcı] Dosya/sistem hatası: {hata}", file=sys.stderr)
        return 5
    finally:
        if GECICI_KLASOR.exists():
            shutil.rmtree(GECICI_KLASOR, ignore_errors=True)
            print(f"[montajcı] Geçici klasör temizlendi: {GECICI_KLASOR.name}", flush=True)


if __name__ == "__main__":
    sys.exit(main())

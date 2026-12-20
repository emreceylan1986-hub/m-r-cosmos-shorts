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

19 Ara 2026 — akış yenilendi (yukarıdaki 3-5. adımlar yalnız ACİL DURUM yolunda geçerli):
    3) süreye göre klip planı (5-8 klip, ilk klip hook ≤3 sn, kesmeler altyazı sınırında)
       + TEK Gemini çağrısıyla özne/kategori/N çekim sorgusu (cümle sırasına bağlı)
    4) adaylar: Pexels (sorgu başına 2-3) + NASA video + ESA/ESO video + NASA foto
       + Wikimedia → TEK toplu vision çağrısı → seçim (reddedilen klip zorla
       kullanılmaz; onaylı klibin farklı bölümü tercih edilir)
    5) normalize (foto = Ken Burns), birleştir, altyazı + hook yazısı (fonts/Anton),
       müzik (tekrarsız), ses karışımı (duck + loudnorm -14 LUFS)
    ek çıktılar: shorts_ciktilari/kaynak_atif_<damga>.json (atıf — CC BY için zorunlu),
                 kullanilan_klipler.json, muzik_gecmisi.json (tekrar hafızaları)
    Yeni zincir çökerse eski 3 kliplik akış (gorsel_kaynak_indir) devreye girer.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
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


def _ag():
    """gorsel_kaynak'taki ağ bütçesi/devre kesici defteri (yüklenemezse None →
    istek_yap 19 Ara öncesi gibi çalışır; koşu bu yüzden ölmez)."""
    try:
        import gorsel_kaynak as _gk
        return _gk
    except Exception:
        return None


def _ag_butce_bitti() -> bool:
    """19 Ara (denetim): akış (stream) indirmesi sürerken görsel toplama bütçesi doldu mu?
    istek_yap yalnız BAĞLANTI/sessizlik zaman aşımını sınırlar; damla damla gelen (yavaş
    ama kopmayan) bir indirme okuma zaman aşımına hiç düşmeden bütçeyi aşabilirdi.
    Bütçe kurulu değilse (None) her zaman False — 19 Ara öncesi davranış."""
    gk = _ag()
    try:
        kalan = gk.ag_kalan() if gk is not None else None
    except Exception:
        return False
    return kalan is not None and kalan <= 0


def istek_yap(*a, _denemeler: int = 4, **kw):
    """requests.get + geçici hatalarda artan bekleme (3·6·12·20 sn).
    Kalıcı hatada (404, 401…) beklemeden döner. Denemeler bitince son yanıtı
    OLDUĞU GİBİ döndürür — çağıran raise_for_status() ile kendi hatasını üretir,
    yani mevcut akış değişmez, araya yalnız yeniden denemeler girer.

    # 19 Ara (denetim): AĞ BÜTÇESİ + DEVRE KESİCİ (gorsel_kaynak.ag_*).
    # NE: (a) görsel toplama için tek son tarih — dolunca ağ çağrısı yapılmadan
    #     hata döner, zaman aşımı kalan süreye kırpılır; (b) aynı sunucu art arda
    #     2 kez zaman aşımına/bağlantı hatasına düşerse o koşuda kapatılır.
    # NEDEN: Pexels asılıyken görsel toplama 44,6 dk sürüyordu (iş sınırı 35 dk):
    #     6 yuva × 3 sorgu × (4 deneme × 30 sn + 21 sn bekleme), toplam sınır yoktu.
    # ÖLÇÜM (sanal saat, düzeltme sonrası; duzelt_CB_montaj/log/d04_*.log):
    #     pexels_asili 44,6 dk → 0,6 dk · pexels_cdn_asili 62,6 → 0,5 ·
    #     hepsi_asili 67,9 → 5,1 · arsiv_asili 23,2 → 4,6 · uzak ffmpeg asılı 4,0 dk."""
    import time as _t
    gk = _ag()
    url = a[0] if a else kw.get("url", "")
    son = None
    for d in range(_denemeler):
        if gk is not None:
            engel = gk.ag_izin(url)
            if engel:
                raise requests.ConnectionError(f"{engel} — istek yapılmadı")
            if "timeout" in kw:
                kw["timeout"] = gk.ag_zaman_asimi(url, kw["timeout"])
        try:
            y = requests.get(*a, **kw)
            if y.status_code in _GECICI_KODLAR:
                son = requests.HTTPError(f"{y.status_code} geçici", response=y)
                if gk is not None:
                    gk.ag_sonuc(url, "sunucu")
                if d < _denemeler - 1 and not (gk is not None and gk.ag_izin(url)):
                    bekle = min(2 ** d * 3, 20)
                    print(f"  [istek] {y.status_code} geçici — {bekle}sn sonra yeniden "
                          f"({d + 1}/{_denemeler})", flush=True)
                    _t.sleep(bekle)
                    continue
            elif gk is not None:
                gk.ag_sonuc(url, "ok")
            return y
        except requests.RequestException as h:   # ağ kopması da geçicidir
            son = h
            if gk is not None:
                gk.ag_sonuc(url, "zaman")
            if d < _denemeler - 1 and not (gk is not None and gk.ag_izin(url)):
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
# 🔴 19 Ara 2026 — TEMPO. KLIP_SAYISI=3 artık yalnız ACİL DURUM yolunda (yeni
# toplama zinciri çökerse eski 3 kliplik akış) ve trailer_uret'te kullanılıyor.
# ÖLÇÜM (17 koşu, 15–19 Ara): video ort 32,6 sn = 3 × 10,86 sn, yalnız 2 sert
# kesme; 9 yayınlanmış videoda scene>0,3 kesme sayısı 0-2; izleyici ortalama
# 6,5 sn izleyip çıkıyor (14 günlük KPI: 3326 izlenme / 363 dk) — yani çoğu
# izleyici İKİNCİ görüntüyü hiç görmüyordu. Artık klip sayısı süreye bağlı:
# klip başına ~4,5 sn, en az 5 en çok 8 klip, ilk klip (hook) ≤3 sn; kesmeler
# altyazı cümle/blok sınırlarına oturur (klip_plani). 32,6 sn → 7 klip, 6 kesme.
KLIP_HEDEF_SN = 4.5
KLIP_ASGARI = 5
KLIP_AZAMI = 8
HOOK_ASGARI_SN = 1.8
HOOK_AZAMI_SN = 3.0
HOOK_HEDEF_SN = 2.5
# 19 Ara (denetim): iki altyazı bloğu arasında bu kadar sessizlik = cümle/duraklama
# sınırı (klip_plani kesmeyi buraya oturtur). Ölçüm: Aria ASS'lerinde 0,19-0,29 sn.
CUMLE_DURAK_SN = 0.12
KLIP_ASGARI_SN = 2.2      # hiçbir klip bundan kısa olmasın (göz kesmeyi okuyamaz)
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

# 🔴 19 Ara 2026 — N ÇEKİM, HER BİRİ KENDİ CÜMLESİNE BAĞLI (tek Gemini çağrısı).
# Eski istem "exactly 3" sorgu istiyordu ve Query 2'ye "NASA/Hubble/JWST" eklemeyi
# ZORUNLU kılıyordu; o sorgu Pexels'e de NASA'ya da aynen gidiyordu. Ölçüm (canlı,
# images-api.nasa.gov): 'Betelgeuse Hubble' 0 sonuç / 'Betelgeuse' 3 · 'Orion
# Nebula JWST NASA' 0 / 'Orion Nebula' 27. Artık:
#   • "subject"  = öznenin sade adı → NASA/ESA/Wikimedia aramaları BUNUNLA yapılır
#   • "category" = görsel kategorisi → özne arşivde yoksa buna düşülür
#   • "shots"    = N adet stok-video sorgusu, anlatı sırasıyla, ajans kelimesi YOK
# Çağrı sayısı değişmedi (1), yalnız çıktı zenginleşti.
CEKIM_SISTEM_PROMPTU = """You plan the visuals of a viral YouTube Short in the
SPACE / ASTRONOMY niche. You receive the script and a numbered list of SHOTS
(the words spoken during each shot, in order). Output ONLY one JSON object:

{"subject": "...", "category": "...", "shots": ["...", "..."]}

- "subject": the PRIMARY subject's plain proper name, 1-3 words, exactly as an
  astronomer would type it into an image archive search box ("Betelgeuse",
  "Orion Nebula", "TRAPPIST-1", "Great Red Spot", "Sagittarius A*").
  NO agency / telescope / mission words, NO adjectives, NO motion words.
- "category": what it LOOKS like, 1-3 generic words ("red supergiant star",
  "gas giant", "spiral galaxy", "exoplanet", "black hole", "nebula", "comet").
- "shots": one stock-footage search query per SHOT, same count and same order
  as the SHOTS list. Each query is 2-4 English words and shows what THAT
  sentence talks about (if the sentence compares the subject to the Sun, the
  query is about the Sun; if it mentions a storm, show a storm on that planet).

═══ RULES FOR "shots" ═══
- Stay on the subject: every query contains the subject or its category.
- Stock-video libraries have NO results for agency words: NEVER write "NASA",
  "Hubble", "JWST", "Webb", "ESA", "Cassini" or any mission name in a query.
- Shot 1 IS THE HOOK (first second of the video): it must return MOVING
  footage. Shot 1 = subject or category + one MOTION word:
    rotating · orbiting · spinning · flowing · erupting · exploding ·
    drifting · timelapse · flying through · zooming
  ("Jupiter planet rotating", "solar flare erupting", "galaxy spinning").
  If the exact object has no stock footage use its CATEGORY + motion
  ("gas giant rotating", "rocky asteroid spinning").
- No two queries may be identical. Vary the angle: close-up, wide, surface,
  orbit, environment, scale comparison.
- NEVER a generic ground shot (city night, blue sky, sunset, people, office).
- Abstract subject (dark matter, multiverse): use the term + "simulation" or
  "animation".

Example (5 shots, "Betelgeuse goes supernova"):
{"subject": "Betelgeuse", "category": "red supergiant star",
 "shots": ["red giant star pulsing", "giant star surface boiling",
           "sun compared giant star", "supernova explosion",
           "nebula after supernova"]}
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

# 🔴 19 Ara 2026 — MÜZİK ÇEŞİTLİLİĞİ + KANALA UYGUN TÜR.
# ÖLÇÜM (29 Kas–19 Ara, müzikli 69 CB videosu): 'Blissful Sky — AudioSphere' 43/69,
# ikinci sırada 'Guided Relaxation (Meditation ambient)' 11, 'Chakra Balance' 2.
# Sebep (kod): arama terimi ne olursa olsun her sorguya tags='meditation+ambient'
# ekleniyordu ve havuz ilk 5 parçaydı — bu ayar Akasha'dan (mistik/ney talimatı)
# kalma; uzay kanalında kara delik videosuna meditasyon parçası düşüyordu.
# Artık: (a) etiket kanala göre (sinematik/uzay), 'meditation' yok,
#        (b) adı meditasyon/rahatlama olan parça elenir,
#        (c) son MUZIK_TEKRAR_YASAK videoda kullanılan parça tekrar seçilmez
#            (muzik_gecmisi.json — state commit'ine eklenmesi YAYIN paketinden istendi),
#        (d) havuz ilk 5 → ilk 20.
# Emre'nin 7 Ağu "hareketli müzik koyma" talimatı KORUNUYOR: speed=verylow ilk
# tercih; yalnız taze parça kalmazsa 'verylow+low' (yavaş) açılır, daha hızlısı yok.
# Parametre adları Jamendo belgesinden doğrulandı (developer.jamendo.com/v3.0/tracks,
# 19 Ara): fuzzytags = VEYA'lı etiket, speed çok değerli ('+' ile), vocalinstrumental
# ∈ {vocal, instrumental}. Canlı çağrı anahtarsız SINANAMADI; bu yüzden her kademe
# boş dönerse bir öncekine (7 Ağu'dan beri canlıda çalışan etiketsiz sorguya) düşer.
MUZIK_ETIKETLER = "cinematic+soundtrack+space+ambient+epic"
MUZIK_TUR_KARA_LISTE = ("meditation", "meditate", "relaxation", "relaxing", "chakra",
                        "guided", "yoga", "sleep", "healing", "reiki", "spa ",
                        "zen ", "mindful", "lullaby", "prayer", "mantra")
MUZIK_GECMIS_DOSYA = PANEL_KOK / "muzik_gecmisi.json"
MUZIK_TEKRAR_YASAK = 12        # son 12 videoda (3 gün) çalan parça seçilmez
MUZIK_GECMIS_AZAMI = 60
MUZIK_HAVUZ = 20
_SON_MUZIK: dict = {}          # son indirilen parça (atıf dosyası + log için)


def muzik_gecmisi_oku() -> list:
    try:
        veri = json.loads(MUZIK_GECMIS_DOSYA.read_text(encoding="utf-8"))
        return [k for k in veri if isinstance(k, dict) and k.get("id")]
    except Exception:
        return []


def muzik_gecmisi_ekle(kayit: dict) -> None:
    """19 Ara (denetim / yönetici kararı): aynı parça yeniden kullanıldıysa yeni satır
    AÇILMAZ — eski kaydı silinip güncel `t` ile SONA yazılır (parça başına tek kayıt,
    son kayıt = son videonun parçası). Çağrı yeri de değişti: kayıt artık indirme
    anında değil, müzikli final video ÜRETİLDİKTEN sonra yazılır (main, adım 9) —
    müziksiz biten videoda deftere hiçbir şey yazılmaz."""
    try:
        if not kayit.get("id"):
            return
        gecmis = [k for k in muzik_gecmisi_oku() if str(k.get("id")) != str(kayit["id"])]
        gecmis.append(kayit)
        gecici = MUZIK_GECMIS_DOSYA.with_suffix(".json.tmp")
        gecici.write_text(json.dumps(gecmis[-MUZIK_GECMIS_AZAMI:], ensure_ascii=False,
                                     indent=1), encoding="utf-8")
        os.replace(gecici, MUZIK_GECMIS_DOSYA)
    except Exception as h:
        print(f"   ↳ müzik geçmişi yazılamadı ({str(h)[:60]})", flush=True)


def jamendo_muzik_indir(arama: str, hedef_mp3: Path, client_id: str,
                        tekrara_izin: bool = True) -> bool:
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

    def _sorgu(etiket: str | None, hiz: str = "verylow", enstrumantal: bool = False):
        p = {
            "client_id": client_id, "format": "json", "limit": 40,
            "audioformat": "mp31", "search": arama,
            "durationbetween": "25_180",          # DİKKAT: alt çizgisiz (API böyle istiyor)
            "include": "musicinfo+licenses",      # lisans süzmek için şart
            "order": "relevance",                 # "random" GEÇERSİZ (20 Tem dersi)
            "speed": hiz,                         # 7 Ağu: hareketli müzik YASAK
        }
        if etiket:
            p["fuzzytags"] = etiket               # 19 Ara: VEYA'lı etiket (belge doğrulandı)
        if enstrumantal:
            p["vocalinstrumental"] = "instrumental"
        # 19 Ara (denetim): devre kesiciye bağlı tek deneme — Jamendo asılıysa
        # 3 kademe × 4 terim × 2 tur × 30 sn (12 dk) beklenmesin, 2. zaman aşımında kapanır
        r = istek_yap(JAMENDO_URL, params=p, timeout=ISTEK_ZAMAN_ASIMI, _denemeler=1)
        r.raise_for_status()
        govde = r.json() or {}
        uyari = str(((govde.get("headers") or {}).get("warnings")) or "")
        if uyari:      # 7 Ağu dersi: tanınmayan parametre SESSİZCE yok sayılıyor
            print(f"   ↳ Jamendo uyarısı: {uyari[:120]}", flush=True)
        return govde.get("results") or []

    def _uygun(tracks):
        """Ticari kullanıma açık + kara listede olmayan parçalar."""
        temiz = []
        for tr in tracks:
            ad = f"{tr.get('name','')} {tr.get('artist_name','')} ".lower()
            if any(k in ad for k in MUZIK_KARA_LISTE):
                continue
            # 19 Ara: tür süzgeci — uzay videosuna meditasyon/rahatlama parçası girmesin
            if any(k in ad for k in MUZIK_TUR_KARA_LISTE):
                continue
            lic = tr.get("licenses")
            # ccnc=true → NonCommercial → monetize edilen kanalda KULLANILAMAZ
            # 19 Ara (denetim): KAPALI BAŞARISIZLIK. Eski süzgeç yalnız ccnc=='true'yu
            # eliyordu; ölçüm (sahte API, 30'ar seçim): yalnız ND parça → 30/30 ND
            # seçildi, ShareAlike → 30/30, lisans alanı HİÇ yok → 30/30 kabul. Video
            # müziği kırpıp sese karıştırıyor = türev; ND buna izin vermez, SA videoyu
            # aynı lisansa zorlar. Artık üç bayrağın üçü de AÇIKÇA 'false' olmalı
            # (yalnız CC BY / CC0); alan yoksa ya da okunamıyorsa parça reddedilir.
            # Uygun parça kalmazsa video müziksiz çıkar (ND'ye düşülmez).
            # 19 Ara (denetim, düzeltici): bayrak `licenses` alanında yoksa parçanın
            # license_ccurl'ünden okunur ('…/licenses/by-nc-sa/3.0/' → nc, sa); iki kaynak
            # çelişirse KISITLAYICI olan geçerlidir. İkisinden de okunamayan bayrak → red.
            _url_m = re.search(r"creativecommons\.org/licenses/([a-z\-]+)/",
                               str(tr.get("license_ccurl") or "").lower())
            _url_p = set(_url_m.group(1).split("-")) if _url_m else None
            _serbest = True
            for _b in ("nc", "nd", "sa"):
                _v = (str(lic.get("cc" + _b, "")).strip().lower()
                      if isinstance(lic, dict) else "")
                if _v not in ("true", "false"):
                    _v = "" if _url_p is None else ("true" if _b in _url_p else "false")
                if _v != "false" or (_url_p is not None and _b in _url_p):
                    _serbest = False
                    break
            if not _serbest:
                continue
            if not (tr.get("audio") or tr.get("audiodownload")):
                continue
            temiz.append(tr)
        return temiz

    try:
        son_kullanilan = {str(k.get("id")) for k in
                          muzik_gecmisi_oku()[-MUZIK_TEKRAR_YASAK:]}
        # 19 Ara kademeler: 1) kanal etiketli + enstrümantal → 2) etiketsiz (7 Ağu'dan
        # beri canlıda çalışan sorgu) → 3) etiketsiz + 'low' hız (yalnız taze parça
        # hâlâ yoksa). Her kademede ÖNCE son 12 videoda çalmamış parça aranır.
        kademeler = ((MUZIK_ETIKETLER, "verylow", True),
                     (None, "verylow", False),
                     (None, "verylow+low", False))
        taze, tumu = [], []
        for etiket, hiz, enst in kademeler:
            try:
                adaylar = _uygun(_sorgu(etiket, hiz, enst))
            except (requests.RequestException, ValueError) as _h:
                print(f"   ↳ Jamendo kademe atlandı ({str(_h)[:60]})", flush=True)
                continue
            tumu = tumu or adaylar
            taze = [a for a in adaylar if str(a.get("id")) not in son_kullanilan]
            if taze:
                break
        if not taze and not (tekrara_izin and tumu):
            print(f"   ↳ Jamendo: '{arama}' için "
                  f"{'taze' if tumu else 'ticari-uygun'} parça bulunamadı")
            return False
        adaylar = taze or tumu

        # ccnd=false (türev serbest) olanlar öncelikli; tekdüzelik olmasın diye ilk
        # MUZIK_HAVUZ'dan rastgele (19 Ara: 5 → 20)
        import random as _random
        # 19 Ara (denetim): 'ccnd tercih' kaldırıldı — ND/SA artık _uygun'da eleniyor
        havuz = adaylar[:MUZIK_HAVUZ]
        sec = _random.choice(havuz)

        mp3_url = sec.get("audio") or sec.get("audiodownload")
        indir = istek_yap(mp3_url, stream=True, timeout=INDIRME_ZAMAN_ASIMI)
        indir.raise_for_status()
        with open(hedef_mp3, "wb") as f_out:
            for parca in indir.iter_content(chunk_size=1 << 15):
                f_out.write(parca)
        lic = sec.get("licenses") or {}
        print(f"   ↳ Müzik: '{sec.get('name','?')[:40]}' — {sec.get('artist_name','?')[:20]} "
              f"(ticari:✓ ccnd={lic.get('ccnd')}"
              f"{'' if taze else ' · ⚠️ tekrar: taze parça yok'})")
        _SON_MUZIK.clear()
        _SON_MUZIK.update({
            "id": str(sec.get("id") or ""), "ad": sec.get("name", ""),
            "sanatci": sec.get("artist_name", ""), "arama": arama,
            "lisans": sec.get("license_ccurl", ""), "kaynak": "jamendo",
            "sayfa": sec.get("shareurl", ""),
            "t": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        # 19 Ara (denetim): geçmiş kaydı burada DEĞİL, final video çıktıktan sonra yazılır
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


def _klip_parlaklik(klip: Path, sure: float = 2.0, bas: float = 0.0) -> float:
    """Klibin ilk saniyelerinin ortalama YAVG'si (0-255). Olculemezse -1.
    19 Ara: `bas` — klibin GERCEKTEN kullanilacak diliminin baslangici."""
    try:
        sonuc = subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "info",
             *(["-ss", f"{bas:.2f}"] if bas > 0 else []), "-t", f"{sure:.1f}",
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



# 19 Ara (denetim): İNEN DOSYA DOĞRULAMASI.
# NE: indirilen klipten bir kare çözülebiliyor mu diye bakılır (boyut tabanı + kare).
# NEDEN: Pexels CDN'i HTML hata sayfası ya da moov'suz/yarım dosya döndürdüğünde
# dosya 'skor 8' ile kabul edilip adım 5'te ffmpeg 'moov atom not found' ile koşuyu
# öldürüyordu (rc=4, video yok; denetim: d03 S6 ve S6c). Kusur origin/main'de de vardı;
# klip sayısı 3 → 5-8 olunca olasılık arttı.
VIDEO_ASGARI_BAYT = 20_000


def _video_dosyasi_saglam_mi(yol: Path, bas: float = 0.0) -> bool:
    try:
        if not Path(yol).exists() or Path(yol).stat().st_size < VIDEO_ASGARI_BAYT:
            return False
        return _klip_parlaklik(Path(yol), 1.0, bas) >= 0
    except Exception:
        return False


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
# 19 Ara: 20 → 3. ÖLÇÜM (29 Kas–19 Ara, 97 NASA hatası): 41'i arşivde 1-19 sonuç
# OLDUĞU HALDE bu eşiğe takıldı ('Pillars of Creation' 11, 'Betelgeuse' 3 gerçek
# sonuç). 20 eşiği ham Pexels sorgusuyla gelen alakasız isabetleri eliyordu; o iş
# artık (a) sade özne adıyla arama, (b) öznenin başlık/etikette geçme şartı,
# (c) toplu vision QC ile yapılıyor.
NASA_KAPSAM_ASGARI = 3         # arşivde bu kadar sonuç yoksa konu NASA'da yok demektir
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


def _sema_mi(baslik: str) -> bool:
    """Başlık şema/grafik/harita/infografik mi? NASA_SEMA_SOZCUKLERI + 19 Ara
    (denetim) gorsel_kaynak.SEMA_SOZ_RE (spectrum, per year, position, chart…)."""
    b = (baslik or "").lower()
    if any(w in b for w in NASA_SEMA_SOZCUKLERI):
        return True
    try:
        import gorsel_kaynak as _gk
        return _gk.sema_mi(baslik)
    except Exception:
        return False


# 19 Ara (denetim, düzeltici): başlığı şema demeyen grafik. Gerçek uçtan uca koşuda
# (canlı NASA, vision yok) PIA09715 'Exoplanet Forecast: Hot and Wet' — 'Wavelength
# (microns)' eksenli spektrum grafiği — iki klipte kullanıldı; başlık süzgeci kaçırdı,
# zemini koyu olduğu için beyaz zemin süzgeci de. Açıklamanın İLK cümlesi ele veriyor:
# "This plot of data from NASA Spitzer…". Yalnız ilk cümleye bakılır (gövdede geçen
# 'spectrum' gibi sözcükler gerçek fotoğrafı yanlışlıkla elemesin).
_ACIKLAMA_SEMA_RE = re.compile(
    r"\b(plot|graph|chart|diagram|schematic|infographic|light curve|data points?|"
    r"spectrum|spectra|histogram|timeline|map of)\b", re.I)


def _aciklama_sema_mi(aciklama: str) -> bool:
    ilk = re.split(r"(?<=[.!?])\s", (aciklama or "").strip(), maxsplit=1)[0][:240]
    return bool(_ACIKLAMA_SEMA_RE.search(ilk))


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


def nasa_foto_adaylari(keyword: str, azami: int = 1, haric: set | None = None) -> list:
    """NASA görsel arşivinden keyword için en alakalı+en temiz kareler (indirmeden).
    19 Ara: nasa_foto_indir'in arama/ölçme yarısı; toplu vision QC için birden çok
    aday döndürebilsin diye ayrıldı. Sıra = tercih sırası (ilk öge eski davranışın
    seçeceği kare)."""
    import re as _re
    haric = haric or set()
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
    # 19 Ara: yukarıdaki kural 'herhangi bir kelime, açıklamada bile olsa' idi;
    # "liquid metallic hydrogen" → "First Components of Artemis V SLS Rocket",
    # "supernova explosion" (Halley videosu) → "Ancient Supernova Revealed" böyle
    # geçti (denetim bulgusu). Ek şart: öznenin anlamlı kelimeleri BAŞLIK ya da
    # ETİKETTE geçmeli (gorsel_kaynak._alakali_mi).
    try:
        import gorsel_kaynak as _gk
        _anlamli = _gk.anlamli_kelimeler(keyword)
        _alaka = _gk._alakali_mi
    except Exception:
        _anlamli, _alaka = [], (lambda k, m: True)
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
        if not _alaka(_anlamli, f"{veri.get('title') or ''} "
                                f"{' '.join(veri.get('keywords') or [])}"):
            continue
        puan = _nasa_gokbilim_puani(veri["nasa_id"], veri.get("center") or "")
        if puan < NASA_ASGARI_PUAN:
            continue
        # 19 Ara (denetim): asıl kredi (secondary_creator) + telif işaretli kayıt elenir
        try:
            _atif, _atif_zorunlu, _telifli = _gk.nasa_kredi(veri)
        except Exception:
            _atif, _atif_zorunlu, _telifli = (
                f"NASA/{veri.get('center')}" if veri.get("center") else "NASA"), False, False
        if _telifli:
            continue
        _kucuk = [l.get("href") for l in (oge.get("links") or [])
                  if "~medium." in (l.get("href") or "")
                  or "~small." in (l.get("href") or "")]
        adaylar.append({"nasa_id": veri["nasa_id"], "url": orig[0],
                        "title": veri.get("title") or veri["nasa_id"],
                        "center": veri.get("center") or "", "puan": puan,
                        "onizleme_url": (_kucuk[0] if _kucuk else None),
                        "atif": _atif, "atif_zorunlu": _atif_zorunlu,
                        "sema": (_sema_mi(veri.get("title") or "")
                                 or _aciklama_sema_mi(veri.get("description") or "")),
                        "kullanilmis": (veri["nasa_id"] in _KULLANILAN_NASA_IDLER
                                        or f"nasa:{veri['nasa_id']}" in haric)})
    if not adaylar:
        raise RuntimeError(f"'{keyword}' için NASA'da gökbilim görseli yok "
                           f"(dönenler donanım/tesis karesi).")
    # kararlı sıralama: alaka sırası korunur; aynı videoda kullanılmış kareler ve
    # şemalar sona kayar. Eleme değil sıralama: başka aday yoksa yine kullanılır.
    adaylar.sort(key=lambda a: (a["kullanilmis"], a["sema"]))

    # alaka sırasında yürü: ideal kaliteyi bulan ilk adayı AL (alaka > çözünürlük),
    # bulamazsan ölçülenler arasından en iyisini kullan.
    olculen = []
    ideal_sayisi = 0
    for aday in adaylar[:NASA_OLCU_AZAMI]:
        w, h = _nasa_olculer(aday["nasa_id"])
        if w < NASA_ASGARI_KENAR or h < NASA_ASGARI_KENAR:
            continue
        kalite = _nasa_kirpma_kalitesi(w, h)
        if kalite < NASA_KALITE_ASGARI:
            continue
        # Siralama: once sema OLMAYAN, sonra yuksek kalite. 29 Kas'ta yalniz
        # kaliteye bakiyordum; 'rotating planet' icin 4000x4000'lik anaglif
        # stereo kare (kalite 2,08) temiz kareleri doveriyordu.
        aday.update({"w": w, "h": h, "kalite": kalite,
                     "ideal": (kalite >= NASA_KALITE_IDEAL and not aday["sema"]
                               and not aday["kullanilmis"])})
        olculen.append(aday)
        if aday["ideal"]:
            ideal_sayisi += 1
            if ideal_sayisi >= max(1, azami):
                break
    if not olculen:
        raise RuntimeError(f"'{keyword}' için NASA'da dikey kadraja yetecek görsel yok.")
    # Kararlı sıralama = eski seçim kuralı: ideal adaylar alaka sırasıyla en önde
    # (ilk ideal kazanır); ideal yoksa (kullanılmış, şema, -kalite) en küçüğü.
    olculen.sort(key=lambda a: (not a["ideal"], a["kullanilmis"], a["sema"],
                                0 if a["ideal"] else -a["kalite"]))
    return olculen[:max(1, azami)]


def _nasa_foto_dosya_indir(aday: dict, foto_hedef: Path) -> None:
    indirme = istek_yap(aday["url"], stream=True, timeout=INDIRME_ZAMAN_ASIMI,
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


def nasa_foto_indir(keyword: str, foto_hedef: Path) -> dict:
    """NASA görsel arşivinden keyword için en alakalı+en temiz kareyi indir."""
    en_iyi = nasa_foto_adaylari(keyword, azami=1)[0]
    _nasa_foto_dosya_indir(en_iyi, foto_hedef)
    print(f"   ↳ NASA '{keyword}' → {en_iyi['title'][:40]} "
          f"({en_iyi['w']}×{en_iyi['h']}, kalite {en_iyi['kalite']:.2f}, "
          f"{en_iyi['center'] or 'NASA'})")
    _KULLANILAN_NASA_IDLER.add(en_iyi["nasa_id"])
    return {"keyword": keyword, "url": en_iyi["url"],
            "boyut": (en_iyi["w"], en_iyi["h"]), "kaynak": "nasa",
            "title": en_iyi["title"], "nasa_id": en_iyi["nasa_id"],
            # 19 Ara (denetim): acil durum akışında atıf kayda taşınsın
            "atif": en_iyi.get("atif") or "NASA",
            "atif_zorunlu": bool(en_iyi.get("atif_zorunlu")),
            "lisans": "Public domain (NASA media usage guidelines)",
            "sayfa": f"https://images.nasa.gov/details/{en_iyi['nasa_id']}"}



# 🔴 19 Ara 2026 — WIKIMEDIA "YALNIZ DİKEY" SÜZGECİ GEVŞETİLDİ.
# ÖLÇÜM (15–19 Ara, 31 deneme): 29'u "portrait foto yok" ile boş döndü. Sebep:
# yalnız h>w VE ≥800×1000 kabul ediliyordu; gökbilim görselleri çoğunlukla
# kare/yatay. Artık NASA yolundaki ölçüt kullanılıyor: 9:16'ya kırpınca kalan
# genişlik / 1080 ≥ NASA_KALITE_ASGARI (0,55). Küçük resim de GENİŞLİĞE değil
# YÜKSEKLİĞE göre isteniyor (yatay görselin 1080 px genişlikteki küçüğü dikey
# kırpılınca ~600 px'e düşüyordu). 15 Eyl'ün alt sınırı (379×391 vakası) kırpma
# ölçütünün içinde: o görselin kalitesi 0,20.
# Şema/harita/logo süzgeci (NASA_SEMA_SOZCUKLERI) bu yolda da uygulanır
# (cb_izle: M87 videosunda altyazı infografiğin kendi etiketlerine biniyordu).
WIKIMEDIA_SERBEST_LISANS = ("public domain", "pd", "cc0", "cc by", "cc-by", "no restrictions")
WIKIMEDIA_RED_SOZCUKLERI = ("logo", "icon", "flag", "symbol", "emblem", "patch",
                            "insignia", "stamp", "coin", "poster", "cover",
                            "screenshot", "portrait of", "signature", ".svg")


def wikimedia_foto_adaylari(keyword: str, azami: int = 1, haric: set | None = None) -> list:
    """Wikimedia Commons'tan keyword için dikey kadraja YETEN görseller (indirmeden)."""
    haric = haric or set()
    # 🔴 19 Ara — "ARAMA MEŞGUL" HATASI SESSİZCE "FOTO YOK" SAYILIYORDU.
    # ÖLÇÜM (canlı, art arda 12 sorgu): 6'sı HTTP 200 + gövdede
    #   {"error":{"code":"cirrussearch-too-busy-error","info":"Search is currently
    #   too busy. Please try again later."}}
    # döndü; aynı sorgu 1-2 sn sonra 12 sonuç verdi. raise_for_status bunu görmez
    # (durum 200), kod da boş `pages` okuyup "dikey kadraja yetecek foto yok" diyordu
    # → zincir gereksiz yere son çareye düşüyordu. Gövdede hata varsa beklenip
    # yeniden denenir (en çok 3 deneme, 2 sn + 4 sn).
    import time as _t
    govde: dict = {}
    for _deneme in range(3):
        sonuc = istek_yap(
            WIKIMEDIA_API,
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrsearch": f"{keyword} filetype:bitmap",
                "gsrnamespace": "6",
                "gsrlimit": 12,
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                # 19 Ara: yüksekliğe göre küçük resim (kutu 3840×1920)
                "iiurlwidth": "3840",
                "iiurlheight": str(HEDEF_YUKSEKLIK),
            },
            headers={"User-Agent": "MR-Studio-Montajci/1.0 (https://urunya.com)"},
            timeout=ISTEK_ZAMAN_ASIMI,
        )
        sonuc.raise_for_status()
        try:
            govde = sonuc.json() or {}
        except ValueError:
            govde = {}
        _hata = (govde.get("error") or {}).get("code") if isinstance(govde, dict) else None
        if not _hata:
            break
        if _deneme == 2:
            raise RuntimeError(f"Wikimedia araması hata verdi ({_hata}) — 3 denemede de")
        print(f"   ↳ Wikimedia '{_hata}' — {2 * (_deneme + 1)} sn sonra yeniden", flush=True)
        _t.sleep(2 * (_deneme + 1))
    sayfalar = (govde.get("query") or {}).get("pages") or {}
    try:
        import gorsel_kaynak as _gk
        _anlamli = _gk.anlamli_kelimeler(keyword)
        _alaka = _gk._alakali_mi
    except Exception:
        _anlamli, _alaka = [], (lambda k, m: True)
    adaylar = []
    for s in sorted(sayfalar.values(), key=lambda x: x.get("index", 99)):
        ii = (s.get("imageinfo") or [{}])[0]
        if not ii:
            continue
        mime = ii.get("mime", "")
        # 19 Ara (denetim): PNG artık ALINMAZ. Commons'ta PNG çoğunlukla çizim/şema/
        # konum haritası (canlı: 'File:Wolf 359 star position ru lite.png',
        # 'File:Number 2 Watermark.jpg' türü adaylar vision yokken videoya girebiliyordu).
        if mime != "image/jpeg":
            continue
        w, h = ii.get("width", 0), ii.get("height", 0)
        baslik = s.get("title", "")
        bl = baslik.lower()
        if any(k in bl for k in WIKIMEDIA_RED_SOZCUKLERI):
            continue
        # 19 Ara (denetim): şema/grafik/harita adı taşıyan dosya vision'a bırakılmaz,
        # burada elenir (eskiden yalnız sıralamada sona atılıyordu)
        if _sema_mi(baslik):
            continue
        if not _alaka(_anlamli, bl.replace("_", " ")):
            continue
        # 15 Eyl: o video 379×391'lik bir görselle çıktı; 1080×1920'a şişince hem
        # bulanıklaştı hem yatayda %42 kırpıldı. Alt sınır kondu.
        kalite = _nasa_kirpma_kalitesi(w, h)
        if kalite < NASA_KALITE_ASGARI or min(w, h) < NASA_ASGARI_KENAR:
            continue
        meta = ii.get("extmetadata") or {}
        lisans = re.sub(r"<[^>]+>", "", str((meta.get("LicenseShortName") or {}).get("value", ""))).strip()
        sanatci = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str((meta.get("Artist") or {}).get("value", "")))).strip()
        # yalnız atıfla (ya da atıfsız) serbest kullanılabilenler: kamu malı / CC0 /
        # CC BY. "Aynı lisansla paylaş" (BY-SA, GFDL), NC ve ND şartlı görseller ve
        # lisansı okunamayanlar ALINMAZ (monetize kanal; ölçüm: 'EHT Sagittarius
        # A*.jpg' CC BY-SA 4.0 ilk sürümde geçiyordu).
        _lis = lisans.lower()
        if (not _lis or not any(k in _lis for k in WIKIMEDIA_SERBEST_LISANS)
                or re.search(r"\b(sa|nc|nd)\b|gfdl|sharealike|share alike", _lis)):
            continue
        # 19 Ara (denetim): CC BY atıf şartı YAZAR adı ister; Artist alanı boşsa atıf
        # 'Wikimedia Commons' diye eksik kalıyordu → böyle CC BY dosyası alınmaz
        # (kamu malı / CC0 yazarsız da kullanılabilir).
        if re.search(r"\bcc[ \-]?by\b", _lis) and not sanatci:
            continue
        kimlik = f"wiki:{baslik}"
        adaylar.append({
            "url": ii.get("thumburl") or ii.get("url"), "w": w, "h": h,
            "title": baslik, "kalite": kalite,
            "sema": any(k in bl for k in NASA_SEMA_SOZCUKLERI),
            "kullanilmis": kimlik in haric, "kimlik": kimlik,
            "lisans": lisans or "Wikimedia Commons",
            "atif": (f"{sanatci[:80]} / Wikimedia Commons" if sanatci
                     else "Wikimedia Commons"),
            "sayfa": ii.get("descriptionurl", ""),
        })
    if not adaylar:
        raise RuntimeError(f"'{keyword}' için Wikimedia'da dikey kadraja yetecek foto yok.")
    adaylar.sort(key=lambda a: (a["kullanilmis"], a["sema"], -min(a["kalite"], 1.0)))
    return adaylar[:max(1, azami)]


def _foto_dosya_indir(url: str, foto_hedef: Path, azami_bayt: int = 0) -> None:
    indirme = istek_yap(
        url, stream=True, timeout=INDIRME_ZAMAN_ASIMI,
        headers={"User-Agent": "MR-Studio-Montajci/1.0"},
    )
    indirme.raise_for_status()
    yazilan = 0
    with open(foto_hedef, "wb") as f:
        for parca in indirme.iter_content(chunk_size=1 << 15):
            yazilan += len(parca)
            if azami_bayt and yazilan > azami_bayt:
                raise RuntimeError("görsel fazla büyük (akış kesildi).")
            if _ag_butce_bitti():              # 19 Ara (denetim): yavaş akış bütçeyi aşmasın
                raise RuntimeError("görsel toplama bütçesi doldu (indirme kesildi).")
            f.write(parca)


def wikimedia_foto_indir(keyword: str, foto_hedef: Path) -> dict:
    """Wikimedia Commons'tan keyword için en alakalı, dikey kadraja yeten fotoğrafı indir."""
    aday = wikimedia_foto_adaylari(keyword, azami=1)[0]
    _foto_dosya_indir(aday["url"], foto_hedef)
    return {"keyword": keyword, "url": aday["url"], "boyut": (aday["w"], aday["h"]), "kaynak": "wikimedia", "title": aday["title"],
            # 19 Ara (denetim): acil durum akışında CC BY atfı yazarsız kalıyordu
            "atif": aday.get("atif", "Wikimedia Commons"), "lisans": aday.get("lisans", ""),
            "sayfa": aday.get("sayfa", "")}


# 🔴 19 Ara 2026 — KEN BURNS ONARIMI (foto klipler TAMAMEN donuktu).
# KÖK SEBEP: eski filtre `-loop 1` girdisi + zoompan=z='min(zoom+0.0022,1.35)':d=1.
# d=1 iken zoompan her GİRDİ karesi için 1 çıktı karesi üretir ve `zoom` değişkeni
# her girdi karesinde 1'e sıfırlanır; döngülü girdide bu "her kare z=1,0022"
# demektir. ÖLÇÜM: 10,86 sn'lik klipte 326 karenin 326'sı aynı (ffmpeg 6.0 ve
# imageio-ffmpeg 7.1); yayındaki M83 videosunun ilk 23 saniyesi hareketsiz.
# 14 Eyl notu belirtiyi "yavaş" sanıp katsayıyı 3'e katlamıştı; asıl sebep sıfırlanma.
# ÇÖZÜM: TEK kare girdi (-loop yok) + d=<toplam kare>; zoom/kaydırma çıktı kare
# sayacı `on`'a bağlı kapalı ifade — birikime gerek yok, sıfırlanacak durum yok.
# Hareket klip BİTENE KADAR sürer (eski ifade düzelse bile 5,3 sn'de tavana vurup
# kalan sürede donacaktı). Yön dönüşümlü: aynı videoda art arda iki foto klibi
# aynı hareketi yapmasın, aynı foto ikinci kez kullanılırsa farklı görünsün.
# Tavan 1,20: 15 Eyl'de 1,35×1,15 çift zoom "ekrana sığmamış" şikâyeti almıştı.
KEN_BURNS_HAREKETLER = ("yakinlas", "uzaklas", "saga", "sola", "yukari")
KEN_BURNS_ZOOM = 1.20
KEN_BURNS_KAYDIRMA_ZOOM = 1.14


def _ken_burns_ifade(hareket: str, kare: int) -> tuple[str, str, str]:
    """(z, x, y) zoompan ifadeleri. p = 0→1 ilerleme (çıktı karesi sayacı `on`)."""
    p = f"(on/{max(kare - 1, 1)})"
    merkez_x, merkez_y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if hareket == "uzaklas":
        return f"{KEN_BURNS_ZOOM}-{KEN_BURNS_ZOOM - 1:.4f}*{p}", merkez_x, merkez_y
    if hareket == "saga":
        return f"{KEN_BURNS_KAYDIRMA_ZOOM}", f"(iw-iw/zoom)*{p}", merkez_y
    if hareket == "sola":
        return f"{KEN_BURNS_KAYDIRMA_ZOOM}", f"(iw-iw/zoom)*(1-{p})", merkez_y
    if hareket == "yukari":
        return f"{KEN_BURNS_KAYDIRMA_ZOOM}", merkez_x, f"(ih-ih/zoom)*(1-{p})"
    return f"1+{KEN_BURNS_ZOOM - 1:.4f}*{p}", merkez_x, merkez_y      # yakinlas


def foto_video_yap(foto: Path, hedef: Path, sure_sn: float,
                   hareket: str = "yakinlas") -> None:
    """Tek foto → Ken Burns hareketli video (Pexels alternatifi)."""
    kare = max(2, int(round(sure_sn * 30)))
    z, x, y = _ken_burns_ifade(hareket, kare)
    _ffmpeg_calistir(
        [
            "-i", str(foto),
            "-frames:v", str(kare),
            "-vf",
            f"scale={HEDEF_GENISLIK*2}:{HEDEF_YUKSEKLIK*2}:force_original_aspect_ratio=increase,"
            f"crop={HEDEF_GENISLIK*2}:{HEDEF_YUKSEKLIK*2},"
            # 14 Eyl: zoom 0,0007 → 30fps'te saniyede %2,1; 8 saniyelik klipte
            # gözle fark edilmiyordu, foto DONMUŞ görünüyordu. 3 katına çıkarıldı.
            # 19 Ara: asıl sebep hız değil sıfırlanmaydı — bkz. yukarıdaki not.
            f"zoompan=z='{z}':d={kare}:"
            f"x='{x}':y='{y}':"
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
    ⚠️ 19 Ara: bu fonksiyon artık ANA YOL DEĞİL. main() → gorselleri_topla()
    kullanır (toplu QC, NASA/ESA video, QC-red zorlaması yok). Burası yalnız
    (a) yeni zincir beklenmedik biçimde çökerse ACİL DURUM yolu, (b) trailer_uret.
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
    # 19 Ara: NASA/Wikimedia'ya ham Pexels sorgusu gitmesin. Ölçüm: 'Orion Nebula
    # JWST NASA' 0 sonuç, 'Orion Nebula' 27. Önce asıl sorgu, sonra kademeli sade
    # halleri (gorsel_kaynak.sorgu_sadelestir). Modül yüklenemezse eski davranış.
    try:
        import gorsel_kaynak as _gk
        _sorgular = [keyword] + _gk.sorgu_sadelestir(keyword)[:3]
    except Exception:
        _sorgular = [keyword]
    for _sorgu in _sorgular:
        try:
            bilgi = nasa_foto_indir(_sorgu, foto)
            foto_video_yap(foto, hedef, sure_sn)
            bilgi["sure"] = sure_sn
            bilgi["fotograf"] = f"NASA: {bilgi.get('title','?')[:30]}"
            return bilgi
        except Exception as e:
            print(f"   ↳ NASA '{_sorgu}' fail ({str(e)[:80]}) → "
                  f"{'sade sorgu' if _sorgu != _sorgular[-1] else 'Wikimedia'} denenecek")

    # 3. Wikimedia deneme
    for _sorgu in _sorgular:
        try:
            bilgi = wikimedia_foto_indir(_sorgu, foto)
            foto_video_yap(foto, hedef, sure_sn)
            bilgi["sure"] = sure_sn
            bilgi["fotograf"] = f"Wikimedia: {bilgi.get('title','?')[:30]}"
            return bilgi
        except Exception as e:
            print(f"   ↳ Wikimedia '{_sorgu}' de fail ({str(e)[:80]})")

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
    # 19 Ara (denetim): inen dosya gerçekten video mu? (HTML hata sayfası / moov'suz
    # dosya adım 5'te koşuyu rc=4 ile öldürüyordu — bkz. _video_dosyasi_saglam_mi)
    if not _video_dosyasi_saglam_mi(hedef):
        hedef.unlink(missing_ok=True)
        raise RuntimeError(f"'{keyword}' için inen Pexels dosyası bozuk (video okunamadı).")
    if en_iyi_video.get("id") is not None:
        _KULLANILAN_PEXELS_IDLER.add(en_iyi_video["id"])

    return {
        "keyword": keyword,
        "url": en_iyi_dosya["link"],
        "boyut": (en_iyi_dosya.get("width"), en_iyi_dosya.get("height")),
        "sure": en_iyi_video.get("duration"),
        "fotograf": en_iyi_video.get("user", {}).get("name", "?"),
    }


# ===========================================================================
# 🔴 19 Ara 2026 — TEMPO PLANI + CÜMLEYE BAĞLI ÇEKİMLER + TOPLU GÖRSEL SEÇİMİ
# ===========================================================================
# Bu blok main()'in yeni ana yoludur. Sırasıyla:
#   klip_plani()            süre → 5-8 klip, hook ≤3 sn, kesmeler altyazı sınırında
#   dilim_metinleri()       her klip sırasında SÖYLENEN metin
#   cekim_sorgulari_uret()  TEK Gemini çağrısı → özne + kategori + N sorgu
#   gorselleri_topla()      tüm adaylar → TEK vision çağrısı → seçim → indirme
# Eski akış (klip başına Pexels→QC→NASA foto→Wikimedia→QC-red zorla) silinmedi:
# gorsel_kaynak_indir() olarak duruyor ve yeni zincir çökerse devreye girer.

_ASS_ETIKET_RE = re.compile(r"\{[^}]*\}")


def _ass_zamani_sn(t: str) -> float:
    h, d, sn = t.strip().split(":")
    return int(h) * 3600 + int(d) * 60 + float(sn)


def _ass_satirlari(ass_yolu: Path) -> list:
    """ASS Dialogue satırları → [(bas_sn, bit_sn, düz_metin, stil)], zaman sırasıyla.
    ASS'i SENARYO paketi yazar; burada yalnız Dialogue alanlarına güvenilir."""
    satirlar = []
    try:
        for satir in Path(ass_yolu).read_text(encoding="utf-8", errors="ignore").splitlines():
            if not satir.startswith("Dialogue:"):
                continue
            p = satir.split(",", 9)
            if len(p) < 10:
                continue
            metin = _ASS_ETIKET_RE.sub("", p[9]).replace("\\N", " ").replace("\\n", " ")
            metin = re.sub(r"\s+", " ", metin).strip()
            if not metin:
                continue
            satirlar.append((_ass_zamani_sn(p[1]), _ass_zamani_sn(p[2]), metin, p[3].strip()))
    except Exception:
        return []
    satirlar.sort(key=lambda x: x[0])
    return satirlar


def _ana_altyazi_satirlari(ass_yolu: Path) -> list:
    """Hook/başlık stilindeki satırlar hariç, en kalabalık stilin satırları."""
    tum = _ass_satirlari(ass_yolu)
    if not tum:
        return []
    sayim: dict = {}
    for s in tum:
        sayim[s[3]] = sayim.get(s[3], 0) + 1
    ana = max(sayim, key=sayim.get)
    return [s for s in tum if s[3] == ana]


def klip_plani(sure_sn: float, ass_yolu: Path | None = None) -> list:
    """Klip süreleri listesi (toplamı = sure_sn). İlk klip hook (≤HOOK_AZAMI_SN).
    Kesmeler önce CÜMLE başlangıcına, olmazsa altyazı BLOĞU başlangıcına oturur;
    yakında sınır yoksa eşit aralıklı kalır. ASS okunamazsa tamamen eşit aralık."""
    sure_sn = float(sure_sn)
    if sure_sn < 2 * KLIP_ASGARI_SN:
        return [sure_sn]
    n = int(round(sure_sn / KLIP_HEDEF_SN))
    n = max(KLIP_ASGARI, min(KLIP_AZAMI, n))
    # çok kısa seslerde klipler 2,2 sn'nin altına düşmesin
    n = max(2, min(n, int((sure_sn - HOOK_HEDEF_SN) // KLIP_ASGARI_SN) + 1))

    cumle_bas, blok_bas = [], []
    try:
        satirlar = _ana_altyazi_satirlari(ass_yolu) if ass_yolu else []
        for i, (bas, _bit, _metin, _stil) in enumerate(satirlar):
            if i == 0:
                continue
            blok_bas.append(bas)
            # 19 Ara (denetim): yeni ASS kenar noktalamasını sildiği için '.?!' ile
            # biten blok hiç bulunmuyordu (cümle sınırı 0). Anlatıcının DURAKLAMASI
            # (önceki bloğun bitişi ile bu bloğun başı arasındaki boşluk) da sınırdır:
            # ölçüm — Aria ASS'lerinde cümle/yan cümle arası 0,19-0,29 sn, cümle içi
            # bloklar 0 sn (bitişik). Eski biçimli ASS'te noktalama kuralı aynen çalışır.
            if (re.search(r"[.!?…][\"')\]]*$", satirlar[i - 1][2])
                    or bas - satirlar[i - 1][1] >= CUMLE_DURAK_SN):
                cumle_bas.append(bas)
    except Exception:
        cumle_bas, blok_bas = [], []

    def _en_yakin(hedef, adaylar, tolerans, alt, ust):
        uygun = [t for t in adaylar if alt <= t <= ust and abs(t - hedef) <= tolerans]
        return min(uygun, key=lambda t: abs(t - hedef)) if uygun else None

    # hook kesmesi: 1,8–3,0 sn penceresinde cümle sınırı > blok sınırı > 2,5
    hook = (_en_yakin(HOOK_HEDEF_SN, cumle_bas, 9, HOOK_ASGARI_SN, HOOK_AZAMI_SN)
            or _en_yakin(HOOK_HEDEF_SN, blok_bas, 9, HOOK_ASGARI_SN, HOOK_AZAMI_SN)
            or HOOK_HEDEF_SN)
    kesmeler = [hook]
    adim = (sure_sn - hook) / (n - 1)
    for k in range(1, n - 1):
        ideal = hook + k * adim
        alt = kesmeler[-1] + KLIP_ASGARI_SN
        ust = sure_sn - (n - 1 - k) * KLIP_ASGARI_SN
        if alt > ust:
            break
        ideal = min(max(ideal, alt), ust)
        t = (_en_yakin(ideal, cumle_bas, 1.3, alt, ust)
             or _en_yakin(ideal, blok_bas, 0.7, alt, ust)
             or ideal)
        kesmeler.append(t)
    sinirlar = [0.0] + kesmeler + [sure_sn]
    sureler = [round(sinirlar[i + 1] - sinirlar[i], 3) for i in range(len(sinirlar) - 1)]
    return [s for s in sureler if s > 0.05]


def dilim_metinleri(sureler: list, ass_yolu: Path | None, senaryo: str) -> list:
    """Her klip süresince söylenen metin (Gemini'ye 'bu çekimde ne anlatılıyor')."""
    n = len(sureler)
    sinirlar = [0.0]
    for s in sureler:
        sinirlar.append(sinirlar[-1] + s)
    metinler = [[] for _ in range(n)]
    satirlar = _ana_altyazi_satirlari(ass_yolu) if ass_yolu else []
    if satirlar:
        for bas, bit, metin, _stil in satirlar:
            orta = (bas + bit) / 2
            for i in range(n):
                if sinirlar[i] <= orta < sinirlar[i + 1] or (i == n - 1 and orta >= sinirlar[i]):
                    metinler[i].append(metin)
                    break
    if not any(metinler):
        # ASS yok/boş: senaryo kelimelerini süreyle orantılı paylaştır
        kelimeler = senaryo.split()
        toplam = sinirlar[-1] or 1.0
        for i in range(n):
            a = int(len(kelimeler) * sinirlar[i] / toplam)
            b = int(len(kelimeler) * sinirlar[i + 1] / toplam)
            metinler[i] = kelimeler[a:b]
    return [" ".join(m).strip() for m in metinler]


_OZNE_DURAK = {"the", "a", "an", "is", "are", "was", "has", "have", "this", "that",
               "it", "its", "why", "how", "what", "when", "where", "and", "but",
               "of", "in", "on", "at", "to", "for", "with", "from", "by", "if",
               "scientists", "astronomers", "nasa", "one", "every", "there",
               # 19 Ara (denetim): soru/şablon başlık kelimeleri özne sanılıyordu —
               # 'Did you know Betelgeuse…' → 'Did' (hook yazısı 'DID'), 'How Big Is
               # Copernicus Crater Really?' → 'Big', 'What Makes TOI-715 b…' → 'Makes TOI-715'
               "did", "do", "does", "you", "know", "big", "makes", "make", "truth",
               "about", "really", "so", "can", "could", "would", "will", "meet",
               "inside", "here", "these", "those", "who", "which", "just", "not",
               "no", "only", "even", "ever", "never", "light", "strange", "secret",
               "real", "reason", "happens", "happen", "we", "our", "your", "i",
               "imagine", "look", "watch", "see", "new", "first", "some", "most",
               "all", "any", "on", "as", "be", "than", "then", "now", "day", "year"}


def _ozne_tahmin(*metinler: str) -> str:
    """Gemini yokken özne adı: metnin başındaki özel ad öbeği.
    'TOI-849b survivor core is…' → 'TOI-849b' · 'Bootes Void spans…' → 'Bootes Void'.
    ⚠️ 19 Ara (denetim): bu bir TAHMİNDİR ve yalnız haberler.json'da ozne_ad YOKSA
    kullanılır (bkz. _haber_oku / cekim_sorgulari_uret). 'Ad — etiket: değer' biçimli
    başlıkta ad kısmı aynen alınır; ondalıklı katalog adı ('PSO J318.5-22') ve gezegen
    harfi ('51 Pegasi b') bölünmez."""
    for metin in metinler:
        m = re.match(r"^\s*(.{2,60}?)\s+[—–]\s+\S", metin or "")
        if m and not re.search(r"[!?]|\.\s", m.group(1)):
            return re.sub(r"\s+", " ", m.group(1)).strip()
        kelimeler = re.findall(r"[A-Za-z0-9*'\-]+(?:\.\d[\w\-]*)?", metin or "")
        obek = []
        for i, k in enumerate(kelimeler[:10]):
            ozel = k[0].isupper() or any(c.isdigit() for c in k)
            if k.lower() in _OZNE_DURAK:
                if obek:
                    break
                continue
            if ozel and not obek and k.isdigit():
                continue                    # öbek çıplak sayıyla başlamaz ('8 minutes')
            if ozel:
                obek.append(k.rstrip("'s") if k.endswith("'s") else k)
                if len(obek) >= 3:
                    break
            elif obek:
                # ötegezegen harfi: '51 Pegasi b', 'TOI-715 b'
                if (len(k) == 1 and k in "bcdefgh"
                        and any(c.isdigit() for c in " ".join(obek))):
                    obek.append(k)
                break
        if obek:
            return " ".join(obek)
    return ""


# 19 Ara (denetim): KONU paketinin haberler.json[0]'a yazdığı hazır alanlar.
# NE: ozne_ad ('Herschel Crater'), konu_kategori (15 aile), wiki_baslik okunur.
# NEDEN: montaj özneyi başlıktan TAHMİN ediyordu; 18 gerçek konunun 9'unda ozne_ad'dan
# farklı çıktı ('Herschel Crater'→'Herschel' → NASA'dan Herschel UZAY TELESKOBU
# görüntüleri geldi, hook yazısı 'HERSCHEL'; 'Ice Giants'→''; 'TOI-1452 b'→'TOI-1452').
# 'baslik' artık açı cümlesi ya da 'Ad — etiket: değer' olabiliyor; nesne adı için
# kaynak ozne_ad'dır. Kategori sözlüğü arşiv aramasında yalnız YEDEK sorgudur.
_KONU_KATEGORI_SORGU = {
    "gezegen": "planet", "uydu": "moon", "yildiz": "star", "otegezegen": "exoplanet",
    "galaksi": "galaxy", "bulutsu": "nebula", "kalinti": "supernova remnant",
    "kume": "star cluster", "kara_delik": "black hole", "gorev": "spacecraft",
    "buyuk_yapi": "galaxy cluster", "kucuk_cisim": "asteroid",
    # olusum / kavram / olay: tek bir görsel karşılığı yok → kategori sorgusu yapılmaz
}


def _haber_oku() -> dict:
    """haberler.json[0] → {"baslik","ozne","kategori","wiki"} (yalnız OKUR; yoksa boş)."""
    bos = {"baslik": "", "ozne": "", "kategori": "", "wiki": ""}
    try:
        veri = json.loads((PANEL_KOK / "haberler.json").read_text(encoding="utf-8"))
        h = (veri.get("haberler") or [{}])[0]
        if not isinstance(h, dict):
            return bos
        ozne = re.sub(r"\s+", " ", str(h.get("ozne_ad") or "")).strip()
        kat = str(h.get("konu_kategori") or "").strip().lower()
        sorgu = _KONU_KATEGORI_SORGU.get(kat, "")
        if kat == "kucuk_cisim" and "comet" in ozne.lower():
            sorgu = "comet"
        return {"baslik": str(h.get("baslik") or "").strip(), "ozne": ozne[:60],
                "kategori": sorgu, "wiki": str(h.get("wiki_baslik") or "").strip()}
    except Exception:
        return bos


def cekim_sorgulari_uret(senaryo: str, metinler: list, konu_basligi: str = "",
                         ozne_ad: str = "", konu_kategori: str = "") -> dict:
    """TEK Gemini çağrısı → {"ozne", "kategori", "sorgular"[N], "ozne_kaynak"}.
    Gemini düşerse niş yedek sorgular (koşu ölmez).
    19 Ara (denetim): özne önceliği ozne_ad (haberler.json) → Gemini 'subject' →
    başlıktan tahmin; kategori önceliği Gemini 'category' → konu_kategori sözlüğü.
    Gemini çağrı sayısı DEĞİŞMEDİ (1)."""
    n = len(metinler)
    import random as _r
    ozne_ad = re.sub(r"\s+", " ", ozne_ad or "").strip()

    def _tamamla(sorgular: list, kategori: str) -> list:
        temiz, goren = [], set()
        for q in sorgular:
            q = re.sub(r"\s+", " ", str(q or "")).strip()
            if q and q.lower() not in goren:
                goren.add(q.lower())
                temiz.append(q)
        yedek = ([f"{kategori} space", f"{kategori} close up"] if kategori else []) + \
            _r.sample(_KEYWORD_YEDEK, len(_KEYWORD_YEDEK))
        for q in yedek:
            if len(temiz) >= n:
                break
            if q.lower() not in goren:
                goren.add(q.lower())
                temiz.append(q)
        return temiz[:n]

    def _ozne(gemini_ozne: str = "") -> tuple:
        if ozne_ad:
            return ozne_ad, "haber"
        if gemini_ozne:
            return gemini_ozne, "gemini"
        return _ozne_tahmin(konu_basligi, senaryo), "tahmin"

    try:
        cekimler = "\n".join(f'{i}. "{m or "(pause)"}"' for i, m in enumerate(metinler, 1))
        yanit = bridge.gemini_metin_uret(
            prompt=(f"Topic title: {konu_basligi or '-'}\n"
                    + (f"Primary subject: {ozne_ad}\n" if ozne_ad else "")
                    + f"\nScript:\n{senaryo}\n\n"
                    f"SHOTS ({n}):\n{cekimler}\n\n"
                    f'Return the JSON object with exactly {n} entries in "shots".'),
            sistem_promptu=CEKIM_SISTEM_PROMPTU,
            sicaklik=0.4,
            max_token=700,
        )
        eslesme = re.search(r"\{.*\}", yanit, re.DOTALL)
        if not eslesme:
            raise RuntimeError(f"çekim çıktısı JSON nesnesi değil: {yanit[:120]!r}")
        veri = json.loads(eslesme.group(0))
        sorgular = veri.get("shots")
        if not isinstance(sorgular, list) or not sorgular:
            raise RuntimeError(f"'shots' listesi yok: {veri!r}"[:160])
        ozne = re.sub(r"\s+", " ", str(veri.get("subject") or "")).strip()
        kategori = re.sub(r"\s+", " ", str(veri.get("category") or "")).strip()
        if len(sorgular) != n:
            print(f"[montajci] Gemini {len(sorgular)} çekim döndürdü, {n} bekleniyordu "
                  f"→ kırpıldı/tamamlandı", flush=True)
        _o, _kaynak = _ozne(ozne)
        return {"ozne": _o, "ozne_kaynak": _kaynak,
                "kategori": kategori or konu_kategori,
                "sorgular": _tamamla(sorgular, kategori or konu_kategori),
                "gemini": True}
    except Exception as _h:
        print(f"[montajci] çekim sorgusu Gemini düştü ({str(_h)[:90]}) → niş yedek sorgular",
              flush=True)
        _o, _kaynak = _ozne("")
        return {"ozne": _o, "ozne_kaynak": _kaynak, "kategori": konu_kategori,
                "sorgular": _tamamla([], konu_kategori), "gemini": False}


# --- Pexels adayları (indirmeden) -------------------------------------------
# 19 Ara: eski pexels_video_indir 8 sonuç çekip İLK uygun adayı indiriyor, QC
# reddederse 2.-8. adaya hiç bakmadan fotoğrafa/son çareye düşüyordu (denetim:
# 212 vision çağrısının 132'si red). Artık sorgu başına ilk birkaç adayın küçük
# resmi toplu QC'ye girer; reddedilen ilk adayın yerine 2. ya da 3. aday seçilebilir.
PEXELS_SAYFA = 15
PEXELS_ADAY_HOOK = 3
PEXELS_ADAY_DIGER = 2


def pexels_adaylari(keyword: str, api_key: str, per_page: int = PEXELS_SAYFA) -> list:
    """Pexels'te keyword için dikey video adayları (dosya indirilmez)."""
    # 19 Ara (denetim): 4 deneme × 30 sn → 2 deneme × 15 sn (bkz. istek_yap notu)
    yanit = istek_yap(
        PEXELS_ARAMA_URL,
        params={"query": keyword, "orientation": "portrait", "size": "medium",
                "per_page": per_page},
        headers={"Authorization": api_key},
        timeout=15, _denemeler=2,
    )
    yanit.raise_for_status()
    videolar = (yanit.json() or {}).get("videos") or []
    AZAMI_YUKSEKLIK = 2560      # 24 Ağu dersi: 4K rendition render'ı dakikalarca uzatıyor
    adaylar = []
    for v in videolar:
        portre = [f for f in v.get("video_files", [])
                  if f.get("width", 0) < f.get("height", 0) and f.get("link")]
        if not portre or v.get("id") is None:
            continue
        yeterli = [f for f in portre if f.get("height", 0) >= HEDEF_YUKSEKLIK]
        secim = (min(yeterli, key=lambda f: f.get("height", 0)) if yeterli
                 else max(portre, key=lambda f: f.get("height", 0)))
        yapimci = (v.get("user") or {}).get("name", "?")
        adaylar.append({
            "kimlik": f"pexels:{v['id']}", "pexels_id": v["id"], "tur": "video",
            "kaynak": "pexels", "url": secim["link"],
            "boyut": (secim.get("width"), secim.get("height")),
            "sure": float(v.get("duration") or 0), "onizleme_url": v.get("image"),
            "baslik": keyword, "fotograf": yapimci, "yapimci": yapimci,
            "atif": f"{yapimci} / Pexels", "lisans": "Pexels License",
            "sayfa": v.get("url", ""),
            "dev": secim.get("height", 0) > AZAMI_YUKSEKLIK,
        })
    return adaylar


def _kucuk_resim_yap(kaynak: Path, hedef_jpg: Path, dikey_kirp: bool) -> bool:
    """Görseli vision için küçült (384 px genişlik). dikey_kirp=True → videoda
    görüneceği 9:16 kadraja kırpılmış hali (yatay NASA/Wikimedia fotoğrafı)."""
    try:
        vf = ("crop='min(iw,ih*9/16)':ih,scale=384:-2" if dikey_kirp else "scale=384:-2")
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                        "-i", str(kaynak), "-frames:v", "1", "-vf", vf,
                        "-q:v", "4", str(hedef_jpg)], capture_output=True, timeout=40)
        return hedef_jpg.exists() and hedef_jpg.stat().st_size > 300
    except Exception:
        return False


def _serit_onizleme(video: Path, sure_sn: float, hedef_jpg: Path) -> Path | None:
    """İndirilmiş dilimin %20 ve %80'inden iki kare, yan yana tek görsel (384×341).
    Tek kare, dilimin ortasında beliren yazı/sunucu/bilgi kartını kaçırıyordu."""
    try:
        t1, t2 = max(0.2, sure_sn * 0.2), max(0.6, sure_sn * 0.8)
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
             "-ss", f"{t1:.2f}", "-i", str(video), "-ss", f"{t2:.2f}", "-i", str(video),
             "-filter_complex", "[0:v]scale=192:-2[a];[1:v]scale=192:-2[b];[a][b]hstack=inputs=2",
             "-frames:v", "1", "-q:v", "4", str(hedef_jpg)],
            capture_output=True, timeout=40)
        if hedef_jpg.exists() and hedef_jpg.stat().st_size > 300:
            return hedef_jpg
        return hedef_jpg if _kucuk_resim_yap(video, hedef_jpg, dikey_kirp=False) else None
    except Exception:
        return None


def _onizleme_hazirla(ornek: dict, hedef_jpg: Path) -> Path | None:
    """Vision QC'nin göreceği kare. Uzak video → kullanılacak dilimin GERÇEK karesi;
    Pexels → API küçük resmi; fotoğraf → 9:16 kırpılmış küçük hali."""
    aday = ornek["aday"]
    try:
        import gorsel_kaynak as _gk
        if aday["tur"] == "video" and aday["kaynak"] != "pexels":
            return hedef_jpg if _gk.uzak_kare_al(aday["url"], (ornek.get("ofset") or 0) + 1.0,
                                                 hedef_jpg) else None
        url = aday.get("onizleme_url") or (aday.get("url") if aday["tur"] == "foto" else None)
        if not url:
            return None
        ham = hedef_jpg.with_suffix(".ham")
        # istek_yap: 429/5xx'te bekleyip yeniden dener (canlı denemede Wikimedia
        # küçük resmi bir kez geçici hatayla düşüp aday puansız kalmıştı)
        # 19 Ara (denetim): Pexels CDN asılıyken 13 önizleme × (3 × 25 sn + bekleme)
        # ≈ 18 dk gidiyordu → Pexels'te 2 deneme × 12 sn (devre kesici 2. zaman
        # aşımında sunucuyu kapatır; kalan önizlemeler anında atlanır)
        _pex = aday.get("kaynak") == "pexels"
        y = istek_yap(url, timeout=(12 if _pex else 20), stream=True,
                      _denemeler=(2 if _pex else 3),
                      headers={"User-Agent": "MR-Studio-Montajci/1.0"})
        y.raise_for_status()
        yazilan = 0
        with open(ham, "wb") as f:
            for parca in y.iter_content(chunk_size=1 << 15):
                yazilan += len(parca)
                if yazilan > 25 * 1024 * 1024 or _ag_butce_bitti():  # 19 Ara (denetim)
                    return None
                f.write(parca)
        tamam = _kucuk_resim_yap(ham, hedef_jpg, dikey_kirp=(aday["tur"] == "foto"))
        ham.unlink(missing_ok=True)
        return hedef_jpg if tamam else None
    except Exception:
        return None


HAVUZ_NASA_VIDEO = 2          # özne başına en çok kaç NASA videosu (× 2 ofset)
HAVUZ_ESA_VIDEO = 3
HAVUZ_NASA_FOTO = 3
HAVUZ_WIKI_FOTO = 2
HAVUZ_VIDEO_AZAMI_DILIM = 3   # aynı uzak videodan en çok kaç farklı dilim
FOTO_AZAMI_KULLANIM = 2
HAVUZ_SURE_BUTCESI_SN = 240   # havuz toplama bu süreyi aşarsa kalan kaynaklar atlanır
# Vision çağrısı hiç yapılamazsa (kota/anahtar) kullanılacak sözde puanlar: özne
# adına göre etiketli arşiv kaynakları Pexels'in denetimsiz ilk adayından güvenilir
# (ölçüm: CB'de Pexels adaylarının %62-70'i konuyla eşleşmiyor).
# NASA videosu 5: anlatımlı yapım olabildiği için denetimsizken yalnız başka onaylı
# aday yoksa kullanılır (ESA/ESO adayları başlık süzgeciyle yalnız B-roll).
QC_SOZDE_PUAN = {"nasa_video": 5, "esa_webb": 7, "esa_hubble": 7, "eso": 7,
                 "nasa": 6, "wikimedia": 6}
# 🔴 19 Ara (denetim): DENETİMSİZ KİPTE ARŞİV PUANI ARAMANIN NASIL EŞLEŞTİĞİNE BAĞLI.
# NE: yukarıdaki puanları yalnız TAM özne adıyla bulunan VE başlığında öznenin tüm
# ayırt edici parçaları (sayı/harf dahil) geçen aday alır ('tam'). Kategoriyle ya da
# başlığı özneyi taşımadan gelen aday QC_SOZDE_ZAYIF alır: Pexels ilk adayının (6)
# altında, hook eşiğinde (4) — yalnız yedek. Şema başlıklı foto 3 (kullanılmaz).
# NEDEN (denetim, canlı arşiv + zincir): vision yokken 'Wolf 359' için 'Wolf-Rayet
# 124' (ESA, sözde 7) hook dahil ilk 4 klibi doldurdu; 'Phoenix Cluster' → Mars
# aracı 'Phoenix Workspace', 'Saturn V' → 'Pan Over Saturn'; ötegezegen videosuna
# spektrum grafiği ve beyaz zeminli çubuk grafik girdi. Vision kotası koşuların
# %46-66'sında bittiği için bu kip NORMAL çalışma koşulu.
QC_SOZDE_ZAYIF = 4
QC_SOZDE_SEMA = 3
# vision'dan bağımsız 'beyaz zemin' süzgeci (grafik/tablo/belge taraması): foto
# önizlemesinin (9:16 kırpılmış) ortalama parlaklığı (_klip_parlaklik, 0-255) YA DA
# neredeyse-beyaz (R,G,B ≥ 225) piksel payı.
# ÖLÇÜM (19 Ara denetim düzeltmesi, duzelt_CB_montaj/log2/p_parlak.log): denetimdeki
# 'Counts vs Discovery Year' çubuk grafiği ort 244, beyaz pay %94; 20 gerçek NASA
# fotoğrafının (Europa buzu, Enceladus, Venüs, Ay yüzeyi, Mars, SDO Güneş, Mavi Bilye)
# en parlağı ort 139, en yüksek beyaz pay %10 (Venüs). Eşikler ikisinin arasında.
FOTO_BEYAZ_ZEMIN_ESIK = 170.0
FOTO_BEYAZ_PAY_ESIK = 0.40


def _beyaz_zemin_mi(jpg: Path, parlaklik: float | None = None) -> bool:
    """Foto (önizleme ya da indirilmiş dosya) beyaz zeminli grafik/belge gibi mi?
    Ölçülemezse False (fail-soft: eski davranış — foto elenmez)."""
    try:
        if parlaklik is not None and parlaklik > FOTO_BEYAZ_ZEMIN_ESIK:
            return True
        from PIL import Image
        with Image.open(jpg) as im:
            im = im.convert("RGB")
            im.thumbnail((270, 480))
            w, h = im.size
            hw = int(h * 9 / 16)
            if hw < w:                                  # dikey kadrajda görünecek orta bant
                im = im.crop(((w - hw) // 2, 0, (w - hw) // 2 + hw, h))
            pikseller = list(im.getdata())
        if not pikseller:
            return False
        beyaz = sum(1 for r, g, b in pikseller if min(r, g, b) >= 225)
        return beyaz / len(pikseller) >= FOTO_BEYAZ_PAY_ESIK
    except Exception:
        return False
# 🔴 19 Ara (denetim): AĞ SÜRE BÜTÇELERİ (gorsel_kaynak.ag_butce_baslat).
GORSEL_TOPLAM_BUTCE_SN = 480      # görsel toplamanın TAMAMI (arama+önizleme+indirme)
PEXELS_ARAMA_BUTCE_SN = 120       # Pexels arama aşaması; dolunca kalan yuvalar havuza kalır
ACIL_DURUM_BUTCE_SN = 150         # yeni zincir çökerse eski akışa tanınan ağ süresi
# 🔴 19 Ara (denetim): BİR KAYNAK VİDEODA EN ÇOK KAÇ KEZ (kip ayırmadan).
# ÖLÇÜM: tek onaylı klip 6/6 yuvayı dolduruyordu; gerçek kaynaklı koşuda ESA klibi
# 7 klibin 4'ünde, bu sırada kullanılmamış NASA fotoğrafı duruyordu. Tavan dolunca
# önce kullanılmamış onaylı adaylar, sonra 4-5 puanlı (genel uzay) adaylar denenir;
# tavan yalnız BAŞKA HİÇBİR 4+ puanlı aday kalmadıysa aşılır ('zorunlu' kipi).
KAYNAK_AZAMI_KULLANIM = 3
# 🔴 19 Ara — AŞIRI KARANLIK KLİP (hook dışı klipler dahil).
# ÖLÇÜM: 243 klibin 174'ü 75/255 tabanının altında — uzay içeriği doğal olarak
# karanlık, 41/255 karesi 8/10 hook puanı alabiliyor (19 Kas notu), o yüzden taban
# 75 DEĞİL. Ama Bootes Void videosu baştan sona 28/255'lik tek klipti ve bazı
# videolar siyah karede bitiyor. İki eşik:
#   < KARANLIK_RED   → kare fiilen siyah; klip kullanılmaz, yerine başka aday/dilim
#   < KARANLIK_TABAN → klip kalır ama gamma ile hafifçe açılır (en çok ~%35)
# ÖLÇEK NOTU (ölçüldü, test_CB_montaj/t08): _klip_parlaklik'in YAVG'si TV aralığında —
# TAM SİYAH kare 16 verir (0 değil), #030303 düz renk 19. O yüzden "fiilen siyah"
# eşiği 19,5; 30'un altı (Bootes Void 28'di) gamma ile açılır.
KARANLIK_SIYAH = 16.0
KARANLIK_RED = 19.5
KARANLIK_TABAN = 30.0


def _havuz_topla(ozne: str, kategori: str, dilim: float, yakin: set,
                 wiki_baslik: str = "") -> list:
    """Özne düzeyinde gerçek görüntü havuzu: NASA video → ESA/ESO video → NASA foto
    → Wikimedia foto. Her kaynak önce özne adıyla, boşsa kategoriyle sorulur.
    19 Ara (denetim): özne adı KISALTILMAZ (gorsel_kaynak.ozne_sorgulari); her adaya
    'eslesme' yazılır: 'tam' (özne adıyla bulundu + başlıkta öznenin tüm parçaları
    var) | 'ad' (özne adıyla bulundu, başlık tutmuyor) | 'kategori'."""
    import time as _t
    havuz: list = []
    if not ozne and not kategori:
        return havuz
    try:
        import gorsel_kaynak as _gk
    except Exception as h:
        print(f"   ↳ gorsel_kaynak yüklenemedi ({str(h)[:60]}) — havuz boş", flush=True)
        return havuz
    sorgular = []
    ozne_sorgu = _gk.ozne_sorgulari(ozne, wiki_baslik)[:3] if ozne else []
    for q in ozne_sorgu + ([kategori] if kategori else []):
        if q and q.lower() not in [x.lower() for x in sorgular]:
            sorgular.append(q)
    _ozne_kume = {q.lower() for q in ozne_sorgu}
    t0 = _t.time()

    def _sure_var():
        return (_t.time() - t0) < HAVUZ_SURE_BUTCESI_SN

    def _dene(ad, fonk, azami):
        bulunan = []
        for q in sorgular:
            if not _sure_var():
                print(f"   ↳ havuz süre bütçesi doldu — {ad} atlandı", flush=True)
                break
            try:
                bulunan = fonk(q, azami)
            except Exception as h:
                print(f"   ↳ {ad} '{q}' yok ({str(h)[:70]})", flush=True)
                bulunan = []
            if bulunan:
                for a in bulunan:
                    if q.lower() not in _ozne_kume:
                        a["eslesme"] = "kategori"
                    else:
                        a["eslesme"] = ("tam" if _gk.ozne_tam_eslesir(
                            ozne, a.get("baslik") or a.get("title") or "") else "ad")
                print(f"   ↳ {ad} '{q}' → {len(bulunan)} aday "
                      f"({', '.join(a['eslesme'] for a in bulunan)})", flush=True)
                break
        return bulunan

    havuz += _dene("NASA video", lambda q, a: _gk.nasa_video_adaylari(
        q, azami=a, dilim=dilim, haric=yakin), HAVUZ_NASA_VIDEO)
    havuz += _dene("ESA/ESO video", lambda q, a: _gk.esa_video_adaylari(
        q, azami=a, dilim=dilim, haric=yakin), HAVUZ_ESA_VIDEO)

    def _nasa_foto(q, a):
        return [{
            "kimlik": f"nasa:{x['nasa_id']}", "tur": "foto", "kaynak": "nasa",
            "url": x["url"], "onizleme_url": x.get("onizleme_url") or x["url"],
            "boyut": (x["w"], x["h"]), "baslik": x["title"],
            "atif": x.get("atif") or (f"NASA/{x['center']}" if x.get("center") else "NASA"),
            "atif_zorunlu": bool(x.get("atif_zorunlu")),
            "lisans": "Public domain (NASA media usage guidelines)",
            "sayfa": f"https://images.nasa.gov/details/{x['nasa_id']}",
            "sema": x.get("sema", False),
            "kullanilmis": x.get("kullanilmis", False),
        } for x in nasa_foto_adaylari(q, azami=a, haric=yakin)]

    def _wiki_foto(q, a):
        return [{
            "kimlik": x["kimlik"], "tur": "foto", "kaynak": "wikimedia",
            "url": x["url"], "onizleme_url": x["url"], "boyut": (x["w"], x["h"]),
            "baslik": x["title"], "atif": x["atif"], "lisans": x["lisans"],
            "sayfa": x.get("sayfa", ""), "sema": x.get("sema", False),
            "kullanilmis": x.get("kullanilmis", False),
        } for x in wikimedia_foto_adaylari(q, azami=a, haric=yakin)]

    havuz += _dene("NASA foto", _nasa_foto, HAVUZ_NASA_FOTO)
    havuz += _dene("Wikimedia foto", _wiki_foto, HAVUZ_WIKI_FOTO)
    return havuz


# aynı klibin AYNI bölümü yeniden kullanılmak zorundaysa sırayla uygulanan
# (yakınlaştırma, yatay ayna) çiftleri — art arda aynı görüntü gibi durmasın.
# Ayna güvenli: onaylı kliplerde yazı/logo olmaz (vision QC onları reddediyor).
# 19 Ara (denetim): AYNA KALDIRILDI. Yukarıdaki varsayım vision yokken (koşuların
# yarısı) geçersiz ve gök cisimlerini ters gösteriyor: denetim karelerinde klip
# üzerindeki yazı ters, ESA 'Fomalhaut' görüntüsü aynalı çıktı. Artık yalnız farklı
# yakınlık (1,12 / 1,25 / 1,18 / 1,06); ikinci öge (ayna) her zaman False.
_TEKRAR_KADRAJ = ((1.12, False), (1.25, False), (1.18, False), (1.06, False))


def _yeni_ofset(aday: dict, kullanilan: list, dilim: float) -> float | None:
    """Aynı videonun DAHA ÖNCE kullanılmamış bir bölümü. Yoksa None."""
    sure = float(aday.get("sure") or 0)
    if sure < dilim + 0.5:
        return None
    try:
        import gorsel_kaynak as _gk
        secenekler = _gk.ofsetler(sure, dilim, 5) if aday["kaynak"] != "pexels" else []
    except Exception:
        secenekler = []
    if aday["kaynak"] == "pexels":
        # stok klip: 0'dan başlayarak dilim dilim ilerle
        adim = dilim + 0.3
        secenekler = [round(k * adim, 2) for k in range(int(sure // adim))
                      if k * adim + dilim <= sure]
    uzak = [o for o in secenekler
            if all(abs(o - k) >= dilim + 0.2 for k in kullanilan)]
    if not uzak:
        return None
    # kullanılanlara en uzak olanı seç (farklı görünsün)
    return max(uzak, key=lambda o: min([abs(o - k) for k in kullanilan] or [0]))


def gorselleri_topla(sorgular: list, ozne: str, kategori: str, konu: str,
                     sureler: list, api_key: str, damga: str,
                     wiki_baslik: str = "") -> list:
    """19 Ara (denetim): ağ süre bütçesini kurup _gorselleri_topla_ic'i çağırır.
    Bütçe (GORSEL_TOPLAM_BUTCE_SN) dolunca ağ çağrıları anında hata döner; o ana
    kadar inmiş dosyalarla seçim tamamlanır ya da RuntimeError ile acil akışa düşülür."""
    try:
        import gorsel_kaynak as _gk
        _gk.ag_butce_baslat(GORSEL_TOPLAM_BUTCE_SN)
    except Exception:
        _gk = None
    try:
        return _gorselleri_topla_ic(sorgular, ozne, kategori, konu, sureler, api_key,
                                    damga, wiki_baslik)
    finally:
        if _gk is not None:
            _gk.ag_butce_baslat(None)


def _gorselleri_topla_ic(sorgular: list, ozne: str, kategori: str, konu: str,
                         sureler: list, api_key: str, damga: str,
                         wiki_baslik: str = "") -> list:
    """N klip için görsel seç + indir. Dönüş: klip kayıtları listesi (sıra = anlatı).

    Kayıt: {ham: Path, foto_jpg: Path|None, hareket, bas, yakinlas, foto: bool,
            qc_red: bool, skor, aday: {...}, etiket: str, kaynak_boyut}

    SIRA (19 Ara — QC-red klip artık ZORLA kullanılmıyor):
      1. yuvanın kendi Pexels adayları (sorgu başına ilk 2-3 aday; 0 sonuçta sade sorgu)
         ↔ havuzdaki NASA/ESA gerçek videosu (puanı ≥1 yüksekse o öne geçer)
      2. NASA foto → Wikimedia foto (Ken Burns)   [önceki klip de fotoysa 3 ve 4 öne]
      3. başka yuvanın kullanılmamış onaylı klibi
      4. videoda ZATEN onaylanıp kullanılmış klibin FARKLI bölümü / fotoğrafın farklı hareketi
      5. 4-5 puanlı (genel uzay) klip
      6. yalnız videoda 4+ puanlı HİÇBİR aday yoksa: en yüksek puanlı reddedilmiş klip
    Vision QC: tüm adaylar TEK Gemini çağrısında (gorsel_qc.toplu_puanla)."""
    import gorsel_kaynak as _gk
    import gorsel_qc as _qc
    n = len(sorgular)
    azami_sure = max(sureler) + 0.5
    yakin = _gk.hafiza_yakin()
    if yakin:
        _alt(f"klip hafızası: son {_gk.HAFIZA_GUN} günde kullanılmış {len(yakin)} klip sona atılacak")
    onizleme_klasor = GECICI_KLASOR / "onizleme"
    onizleme_klasor.mkdir(exist_ok=True)
    ornekler: list = []

    # --- A) Pexels: yuva başına adaylar ------------------------------------
    # 19 Ara (denetim): Pexels araması süre bütçeli + devre kesicili. Sunucu
    # kapandıysa ya da PEXELS_ARAMA_BUTCE_SN dolduysa kalan yuvalar için arama
    # YAPILMAZ (havuz / onaylı klibin tekrarı / acil akış devralır).
    import time as _t
    goren = set()
    _pex_t0 = _t.time()
    _pex_acik = True
    for i, sorgu in enumerate(sorgular):
        adaylar, kullanilan_sorgu = [], sorgu
        if _pex_acik:
            _neden = ("sunucu yanıt vermiyor" if _gk.ag_kapali_mi(PEXELS_ARAMA_URL)
                      else f"arama bütçesi {PEXELS_ARAMA_BUTCE_SN} sn doldu"
                      if _t.time() - _pex_t0 > PEXELS_ARAMA_BUTCE_SN else "")
            if _neden:
                _pex_acik = False
                _alt(f"⚡ Pexels araması bu koşuda kapatıldı ({_neden}) → kalan "
                     f"{len(sorgular) - i} yuva havuzdan/tekrardan dolacak")
        for q in ([sorgu] + _gk.sorgu_sadelestir(sorgu)[:2]) if _pex_acik else []:
            try:
                adaylar = [a for a in pexels_adaylari(q, api_key) if a["kimlik"] not in goren]
            except Exception as h:
                print(f"   ↳ Pexels '{q}' aranamadı ({str(h)[:70]})", flush=True)
                adaylar = []
                if _gk.ag_kapali_mi(PEXELS_ARAMA_URL) or _gk.ag_izin(PEXELS_ARAMA_URL):
                    break
            if adaylar:
                kullanilan_sorgu = q
                break
        if kullanilan_sorgu != sorgu:
            _alt(f"#{i+1} Pexels '{sorgu}' boş → sade sorgu '{kullanilan_sorgu}' "
                 f"({len(adaylar)} aday)")
        # kararlı sıralama: yakın zamanda kullanılan, klip süresine yetmeyen (döngüye
        # girip sıçrama yapar) ve 4K-yalnız adaylar sona
        adaylar.sort(key=lambda a: (a["kimlik"] in yakin,
                                    0 < a["sure"] < sureler[i], a["dev"]))
        for sira, a in enumerate(adaylar[: (PEXELS_ADAY_HOOK if i == 0 else PEXELS_ADAY_DIGER)]):
            goren.add(a["kimlik"])
            ornekler.append({"aday": a, "ofset": 0.0, "yuva": i, "hedef": sorgu,
                             "yuva_sira": sira, "skor": None, "kullanildi": False})

    # --- B) özne havuzu: NASA/ESA video + NASA/Wikimedia foto ----------------
    hedef_metin = " — ".join(x for x in (ozne, kategori) if x) or konu[:80]
    try:
        for a in _havuz_topla(ozne, kategori, azami_sure, yakin, wiki_baslik):
            if a["tur"] == "video":
                for o in a.get("ofsetler") or [0.0]:
                    ornekler.append({"aday": a, "ofset": o, "yuva": None, "hedef": hedef_metin,
                                     "yuva_sira": 0, "skor": None, "kullanildi": False})
            else:
                ornekler.append({"aday": a, "ofset": None, "yuva": None, "hedef": hedef_metin,
                                 "yuva_sira": 0, "skor": None, "kullanildi": False})
    except Exception as h:
        print(f"   ↳ havuz toplanamadı ({str(h)[:80]}) — yalnız Pexels ile devam", flush=True)
    if not ornekler:
        raise RuntimeError("hiçbir kaynaktan görsel adayı gelmedi")

    # --- C) önizlemeler + D) TEK vision çağrısı ------------------------------
    # 19 Ara ÖLÇÜM (canlı uçtan uca deneme, 'exoplanet'): NASA arşiv videoları
    # çoğunlukla ANLATIMLI yapım — dilimin ortasında "Image Enhancement" ara başlığı,
    # "Planet: Pi Mensae c / Mass: 4.82..." bilgi kartı ve teleskop donanımı çıktı.
    # Tek kare (dilimin 1. saniyesi) bunları kaçırıyordu. Artık arşiv dilimi ÖNCE
    # indirilir (zaten kullanılacak dosya — ikinci kez inmez) ve vision'a dilimin
    # %20 ve %80'inden İKİ kare yan yana tek görsel olarak gider (ek çağrı/görsel yok).
    _t0 = _t.time()
    for k, o in enumerate(ornekler):
        a = o["aday"]
        if a["tur"] == "video" and a["kaynak"] != "pexels":
            o["onizleme"] = None
            if _t.time() - _t0 > HAVUZ_SURE_BUTCESI_SN:
                o["bozuk"] = True                    # süre bütçesi doldu: bu dilim yok sayılır
                continue
            ham = GECICI_KLASOR / f"uzak_{damga}_{k:02d}.mp4"
            try:
                tamam = _gk.uzak_dilim_indir(a["url"], o.get("ofset") or 0.0, azami_sure, ham)
            except Exception:
                tamam = False
            if not tamam:
                o["bozuk"] = True
                continue
            o["ham_hazir"] = ham
            o["onizleme"] = _serit_onizleme(ham, azami_sure, onizleme_klasor / f"o_{k:02d}.jpg")
        else:
            o["onizleme"] = _onizleme_hazirla(o, onizleme_klasor / f"o_{k:02d}.jpg")
    # 19 Ara (denetim): önizleme parlaklığı — (a) fotoğrafta 'beyaz zemin' süzgeci
    # (grafik/tablo; vision'dan bağımsız), (b) hook seçiminde 'aydınlık' ölçüsü.
    for o in ornekler:
        o["onizleme_parlaklik"] = -1.0
        if not o.get("onizleme"):
            continue
        try:
            o["onizleme_parlaklik"] = _klip_parlaklik(Path(o["onizleme"]), 1.0)
        except Exception:
            pass
        if (o["aday"]["tur"] == "foto"
                and _beyaz_zemin_mi(Path(o["onizleme"]), o["onizleme_parlaklik"])):
            o["bozuk"] = True
            o["onizleme"] = None
            _alt(f"foto elendi (beyaz zemin {o['onizleme_parlaklik']:.0f}/255 — grafik/"
                 f"belge görünümü): {str(o['aday'].get('baslik', ''))[:40]}")
    puanlanacak = [o for o in ornekler if o["onizleme"]]
    skorlar = []
    if puanlanacak:
        try:
            skorlar = _qc.toplu_puanla(
                [{"yol": o["onizleme"], "hedef": o["hedef"]} for o in puanlanacak], konu)
        except Exception as h:
            print(f"   ↳ toplu vision çağrılamadı ({str(h)[:80]})", flush=True)
            skorlar = []
    for o, sk in zip(puanlanacak, skorlar):
        o["skor"] = sk
    denetimli = any(o["skor"] is not None for o in ornekler)
    if not denetimli:
        _alt("⚠️ vision denetimi YAPILAMADI (kota/anahtar) → denetimsiz kip: yalnız "
             "başlığı özneyle TAM eşleşen arşiv adayı öncelikli, diğer arşiv adayları "
             "yedek; Pexels yalnız ilk aday")
        for o in ornekler:
            _a = o["aday"]
            k = _a["kaynak"]
            if k == "pexels":
                o["skor"] = 6 if o["yuva_sira"] == 0 else 3
            elif _a.get("sema") or _sema_mi(str(_a.get("baslik") or "")):
                # 19 Ara (denetim): kaynak süzgecinden geçse de başlığı şema/grafik/konum
                # haritası diyen arşiv adayı denetimsiz kipte kullanılmaz (sözde 3 < eşik)
                o["skor"] = QC_SOZDE_SEMA
            elif _a.get("eslesme") == "tam":
                o["skor"] = QC_SOZDE_PUAN.get(k, 6)
            elif k == "nasa_video":
                # 19 Ara (denetim, düzeltici): NASA videoları anlatımlı yapım — gerçek
                # koşuda 'TESS Rounds Up its First Planets' klibi başka gezegenin veri
                # panelini ('Planet: Pi Mensae c · Size 2.04 Earth radii') ekrana getirdi.
                # Özneyle TAM eşleşmeyen NASA videosu denetimsiz kipte kullanılmaz (3);
                # ESA/ESO B-roll'u (yazısız) yedek olarak kalır.
                o["skor"] = QC_SOZDE_SEMA
            else:
                o["skor"] = min(QC_SOZDE_ZAYIF, QC_SOZDE_PUAN.get(k, 6))
            o["denetimsiz"] = True
    for o in ornekler:
        a = o["aday"]
        _alt(f"aday [{a['kaynak']:10}] {'#'+str(o['yuva']+1) if o['yuva'] is not None else 'havuz'} "
             f"skor {o['skor'] if o['skor'] is not None else '—'}"
             f"{'*' if o.get('denetimsiz') else ''}"
             f"{' [' + a['eslesme'] + ']' if a.get('eslesme') else ''}"
             f"{' ELENDİ' if o.get('bozuk') else ''} · {str(a.get('baslik',''))[:38]}"
             + (f" @{o['ofset']:.0f}sn" if o.get("ofset") else ""))

    # --- E) seçim + indirme --------------------------------------------------
    def _esik(i):
        return QC_ESIK_HOOK if i == 0 else QC_ESIK_DIGER

    def _onayli(o, i):
        return o["skor"] is not None and o["skor"] >= _esik(i) and not o.get("bozuk")

    def _video(o):
        return o["aday"]["tur"] == "video"

    def _kim(o):
        return o["aday"]["kimlik"]

    kullanim: dict = {}        # kimlik → kullanılan ofsetler (foto: hareket adları)
    rezerve: dict = {}         # yuva → o yuvanın kendi en iyi onaylı Pexels örneği
    for j in range(n):
        kendi = [o for o in ornekler if o["yuva"] == j and _onayli(o, j)]
        if kendi:
            rezerve[j] = max(kendi, key=lambda o: (o["skor"], -o["yuva_sira"]))
    dosya_onbellek: dict = {}  # kimlik → indirilmiş ham dosya (Pexels) / jpg (foto)
    kayitlar: list = []

    def _sirala(i: int, onceki: dict | None) -> list:
        """Yuva i için tercih sırasıyla (örnek, kip) listesi. kip: 'yeni'|'tekrar'|'red'."""
        onceki_kim = onceki["aday"]["kimlik"] if onceki else None
        onceki_foto = bool(onceki and onceki.get("foto"))
        serbest = [o for o in ornekler if not o["kullanildi"] and not o.get("bozuk")]
        # 20 Ara (son doğrulama): yakın zamanda (HAFIZA_GUN) kullanılmış klip, ONAYLI
        # kullanılmamış aday varken seçilmez — önceden yalnız eşitlik bozucuydu ve
        # 1 saat arayla iki videoda 8 klipten 2'si aynı çıktı (8 puanlı eski > 7 puanlı yeni).
        # Onaylı yeni aday yoksa eski klip yine kullanılabilir (fail-soft).
        kendi = sorted([o for o in serbest if o["yuva"] == i and _onayli(o, i)],
                       key=lambda o: (_kim(o) in yakin, -o["skor"], o["yuva_sira"]))
        hv = [o for o in serbest if o["yuva"] is None and _video(o) and _onayli(o, i)
              and len(kullanim.get(_kim(o), [])) < HAVUZ_VIDEO_AZAMI_DILIM
              and all(abs((o["ofset"] or 0) - k) >= sureler[i] for k in kullanim.get(_kim(o), []))]
        hv.sort(key=lambda o: (len(kullanim.get(_kim(o), [])), _kim(o) in yakin,
                               _kim(o) == onceki_kim, -o["skor"]))   # 20 Ara: yakin öne alındı
        bir = []
        # gerçek görüntü önceliği: havuz videosu ≥1 puan üstünse öne geçer
        if (kendi and hv and hv[0]["skor"] >= kendi[0]["skor"] + 1 and _kim(hv[0]) != onceki_kim
                and (_kim(hv[0]) not in yakin or _kim(kendi[0]) in yakin)):
            bir.append(hv[0])
        bir += kendi + [o for o in hv if o not in bir]
        fotolar = sorted([o for o in serbest if o["yuva"] is None and not _video(o)
                          and _onayli(o, i)],
                         key=lambda o: (_kim(o) in yakin, o["aday"]["kaynak"] != "nasa",
                                        o["aday"].get("sema", False), -o["skor"]))
        fazla = sorted([o for o in serbest if o["yuva"] not in (None, i) and _onayli(o, i)
                        and (rezerve.get(o["yuva"]) is not o or o["yuva"] < i)],
                       key=lambda o: (_kim(o) in yakin, -o["skor"]))
        # tekrar: videoda zaten kullanılmış ONAYLI kaynağın farklı bölümü
        tekrar = []
        for o in ornekler:
            if not o["kullanildi"] or o.get("bozuk") or not _onayli(o, i):
                continue
            if any(_kim(o) == _kim(t) for t in tekrar):
                continue
            if len(kullanim.get(_kim(o), [])) >= KAYNAK_AZAMI_KULLANIM:
                continue                      # 19 Ara (denetim): kaynak tavanı
            tekrar.append(o)
        tekrar.sort(key=lambda o: (_kim(o) == onceki_kim, len(kullanim.get(_kim(o), [])),
                                   not _video(o), -o["skor"]))
        _onceki_ornek = onceki.get("ornek") if onceki else None

        def _az_kullanilan(liste):
            # en az kullanılan dilim önce; bir önceki klibin dilimi en sona
            return sorted(liste, key=lambda o: (o is _onceki_ornek, o.get("adet", 0),
                                                not _video(o), -(o["skor"] or 0)))
        sira = [(o, "yeni") for o in bir]
        if i == 0:
            # HOOK: hareketli + onaylı şart. Kendi adayı yoksa başka yuvanın onaylı
            # videosu başa alınır (18 Eki "hook kurtarma" takasının seçim anındaki hali).
            # 19 Ara (denetim / yönetici kararı): hook = TÜM onaylı VİDEO adayları
            # içinde EN YÜKSEK puanlı; eşitlikte daha AYDINLIK (önizleme parlaklığı,
            # 25'lik basamak), sonra yuvanın kendi adayı. Ek Gemini çağrısı YOK —
            # puan zaten toplu vision'dan geliyor. Eski sıra yuvanın kendi adayını
            # (puanı düşük olsa da) öne koyuyordu; hook QC reddi bunu cezalandırıyor.
            # Denetimsiz kipte puanlar sözde olduğu için yuvanın kendi adayı korunur.
            def _hook_anahtar(o):
                pp = o.get("onizleme_parlaklik", -1.0)
                basamak = min(int(pp // 25), 4) if pp >= 0 else 1
                return (-o["skor"], bool(o.get("denetimsiz")) and o["yuva"] != 0,
                        -basamak, o["yuva"] != 0, o["yuva_sira"])
            hook_aday = sorted([o for o in serbest if _video(o) and _onayli(o, 0)],
                               key=_hook_anahtar)
            sira = [(o, "yeni") for o in hook_aday]
            sira += [(o, "yeni") for o in fotolar]
        elif onceki_foto:
            # art arda iki fotoğraf olmasın: önce hareketli seçenekler (gerekirse
            # onaylı videonun aynı bölümü başka kadrajla)
            sira += [(o, "yeni") for o in fazla if _video(o)]
            sira += [(o, "tekrar") for o in tekrar if _video(o)]
            sira += [(o, "tekrar_son") for o in _az_kullanilan(
                [o for o in ornekler if o["kullanildi"] and not o.get("bozuk")
                 and _video(o) and _onayli(o, i)])]
            sira += [(o, "yeni") for o in fotolar]
            sira += [(o, "tekrar") for o in tekrar if not _video(o)]
        else:
            sira += [(o, "yeni") for o in fotolar]
            sira += [(o, "yeni") for o in fazla]
            sira += [(o, "tekrar") for o in tekrar]
        # genel uzay (4-5 puan): yanlış özne değil, yalnız hedefin kendisi değil
        genel = sorted([o for o in serbest if o["skor"] is not None
                        and QC_ESIK_HOOK <= o["skor"] < _esik(i)], key=lambda o: -o["skor"])
        sira += [(o, "yeni") for o in genel]
        genel_tekrar = [o for o in ornekler if o["kullanildi"] and not o.get("bozuk")
                        and o["skor"] is not None and o["skor"] >= QC_ESIK_HOOK]
        sira += [(o, "tekrar") for o in genel_tekrar if (o, "tekrar") not in sira]
        # zorunlu tekrar: farklı bölüm çıkmıyorsa bile onaylı klip, reddedilmiş
        # klipten iyidir (aynı bölüm %12 yakın kadrajla / fotoğraf başka hareketle)
        sira += [(o, "tekrar_son") for o in _az_kullanilan(genel_tekrar)]
        # SON ÇARE: yalnız videoda 4+ puanlı kullanılabilir HİÇBİR aday yoksa
        if not any(o["skor"] is not None and o["skor"] >= QC_ESIK_HOOK and not o.get("bozuk")
                   for o in ornekler):
            red = sorted([o for o in serbest], key=lambda o: (not _video(o), -(o["skor"] or 0)))
            sira += [(o, "red") for o in red]
            sira += [(o, "zorunlu") for o in _az_kullanilan(
                [o for o in ornekler if o["kullanildi"] and not o.get("bozuk")])]
        # 19 Ara (denetim): KAYNAK_AZAMI_KULLANIM tavanı yalnız burada aşılır —
        # yukarıdaki bütün seçenekler (yeni onaylı, 4-5 puanlı, tavan altı tekrar)
        # tükendiyse. Reddedilmiş (yanlış özne) klip koymaktan iyidir.
        sira += [(o, "zorunlu") for o in _az_kullanilan(genel_tekrar)]
        return sira

    def _uret(o: dict, i: int, kip: str) -> dict | None:
        """Seçilen örneği diske indir/hazırla → klip kaydı. Başarısızsa None."""
        a = o["aday"]
        kim = a["kimlik"]
        dilim = sureler[i]
        kayit = {"aday": a, "skor": o["skor"], "foto": a["tur"] == "foto",
                 "qc_red": kip == "red", "bas": 0.0, "yakinlas": 1.0, "parlat": 0.0,
                 "ayna": False,
                 "foto_jpg": None, "hareket": None, "kip": kip, "ornek": o,
                 "denetimsiz": bool(o.get("denetimsiz"))}
        # 19 Ara (denetim): kaynak tavanı — 'zorunlu' ve 'red' dışında hiçbir kip aşamaz
        if kip not in ("zorunlu", "red") and len(kullanim.get(kim, [])) >= KAYNAK_AZAMI_KULLANIM:
            return None
        zorla = kip in ("tekrar_son", "zorunlu")
        try:
            if a["tur"] == "foto":
                kullanilan = kullanim.get(kim, [])
                if len(kullanilan) >= FOTO_AZAMI_KULLANIM and kip not in ("red", "zorunlu"):
                    return None
                jpg = dosya_onbellek.get(kim)
                if jpg is None:
                    jpg = GECICI_KLASOR / f"foto_{damga}_{len(dosya_onbellek)}.jpg"
                    _foto_dosya_indir(a["url"], jpg, NASA_AZAMI_BAYT)
                    # 19 Ara (denetim): inen foto çözülebiliyor mu + beyaz zemin mi
                    _fp = _klip_parlaklik(jpg, 1.0)
                    if _fp < 0 or _beyaz_zemin_mi(jpg, _fp):
                        jpg.unlink(missing_ok=True)
                        raise RuntimeError("inen foto bozuk" if _fp < 0 else
                                           f"foto beyaz zeminli ({_fp:.0f}/255)")
                    dosya_onbellek[kim] = jpg
                # hareket: bu fotoğrafta ve bir önceki foto klibinde kullanılmamış olan
                onceki_h = next((k["hareket"] for k in reversed(kayitlar) if k["foto"]), None)
                hareket = next((h for h in KEN_BURNS_HAREKETLER
                                if h not in kullanilan and h != onceki_h),
                               KEN_BURNS_HAREKETLER[i % len(KEN_BURNS_HAREKETLER)])
                kayit.update({"ham": jpg, "foto_jpg": jpg, "hareket": hareket})
                kayit["parlaklik"] = _klip_parlaklik(jpg, 1.0)
                kullanim.setdefault(kim, []).append(hareket)
            elif a["kaynak"] == "pexels":
                kullanilan = kullanim.get(kim, [])
                bas = 0.0
                if kip == "tekrar" and len(kullanilan) >= HAVUZ_VIDEO_AZAMI_DILIM:
                    return None          # tek klip videoyu doldurmasın (önce genel adaylar)
                if kullanilan:
                    yeni = _yeni_ofset(a, kullanilan, dilim)
                    if yeni is None:
                        # klip farklı bölüm çıkaracak kadar uzun değil: aynı bölüm
                        # başka kadrajla (farklı çekim gibi görünsün)
                        kayit["yakinlas"], kayit["ayna"] = _TEKRAR_KADRAJ[
                            (len(kullanilan) - 1) % len(_TEKRAR_KADRAJ)]
                    else:
                        bas = yeni
                ham = dosya_onbellek.get(kim)
                if ham is None:
                    ham = GECICI_KLASOR / f"pex_{damga}_{a['pexels_id']}.mp4"
                    # 19 Ara (denetim): 4 deneme × 90 sn bütçesizdi → 2 deneme,
                    # bağlanma 10 sn / okuma sessizliği 30 sn; devre kesiciye bağlı
                    indirme = istek_yap(a["url"], stream=True, timeout=(10, 30),
                                        _denemeler=2)
                    indirme.raise_for_status()
                    with open(ham, "wb") as f:
                        for parca in indirme.iter_content(chunk_size=1 << 15):
                            if _ag_butce_bitti():      # 19 Ara (denetim): yavaş akış
                                raise RuntimeError("görsel toplama bütçesi doldu (indirme kesildi)")
                            f.write(parca)
                    # 19 Ara (denetim): inen dosya gerçekten video mu? (HTML hata
                    # sayfası / moov'suz dosya 'skor 8' ile kabul edilip adım 5'te
                    # koşuyu öldürüyordu) → bozuksa silinir, sıradaki aday denenir
                    if not _video_dosyasi_saglam_mi(ham):
                        _boyut = ham.stat().st_size if ham.exists() else 0
                        ham.unlink(missing_ok=True)
                        raise RuntimeError(f"inen dosya bozuk ({_boyut // 1024} KB, kare okunamadı)")
                    dosya_onbellek[kim] = ham
                    _KULLANILAN_PEXELS_IDLER.add(a["pexels_id"])
                kayit.update({"ham": ham, "bas": bas})
                kayit["parlaklik"] = _klip_parlaklik(ham, min(dilim, 3.0), bas)
                kullanim.setdefault(kim, []).append(bas)
            else:                                   # NASA / ESA / ESO uzak video
                kullanilan = kullanim.get(kim, [])
                ofset = o.get("ofset") or 0.0
                if kip == "tekrar" and len(kullanilan) >= HAVUZ_VIDEO_AZAMI_DILIM:
                    return None
                ham = o.get("ham_hazir")            # vision'ın gördüğü dilim (indirilmiş)
                if kip in ("tekrar", "tekrar_son", "zorunlu") or any(
                        abs(ofset - k) < dilim for k in kullanilan):
                    # NASA videoları anlatımlı yapım: vision'ın GÖRMEDİĞİ bölümü
                    # kullanılmaz (yazı/sunucu çıkabilir). ESA/ESO B-roll'da serbest.
                    yeni = (None if a["kaynak"] == "nasa_video"
                            else _yeni_ofset(a, kullanilan, azami_sure))
                    if yeni is None and not zorla:
                        return None
                    if yeni is None:               # aynı bölüm, farklı kadraj
                        kayit["yakinlas"], kayit["ayna"] = _TEKRAR_KADRAJ[
                            (len(kullanilan) - 1) % len(_TEKRAR_KADRAJ)]
                    else:
                        ofset, ham = yeni, None
                if ham is None or not Path(ham).exists():
                    ham = GECICI_KLASOR / f"ham_{damga}_{i+1}.mp4"
                    ham.unlink(missing_ok=True)
                    if not _gk.uzak_dilim_indir(a["url"], ofset, azami_sure, ham):
                        return None
                kayit.update({"ham": ham, "bas": 0.0, "uzak_ofset": ofset})
                kayit["parlaklik"] = _klip_parlaklik(ham, min(dilim, 3.0))
                if kayit["parlaklik"] < 0:           # 19 Ara (denetim): kare okunamadı
                    raise RuntimeError("uzak dilim bozuk (kare okunamadı)")
                kullanim.setdefault(kim, []).append(ofset)
        except Exception as h:
            print(f"   ↳ #{i+1} {a['kaynak']} indirilemedi ({str(h)[:80]})", flush=True)
            return None
        # aşırı karanlık: fiilen siyah kare → bu dilim kullanılmaz
        p = kayit.get("parlaklik", -1)
        if 0 <= p < KARANLIK_RED and kip not in ("red", "tekrar_son", "zorunlu"):
            print(f"   ↳ #{i+1} {a['kaynak']} dilimi fiilen siyah ({p:.0f}/255) → başka aday",
                  flush=True)
            kullanim[kim].pop()
            return None
        if 0 <= p < KARANLIK_TABAN:
            # gamma ile aç: tabana yaklaşsın ama gürültüyü patlatmasın
            kayit["parlat"] = round(min(0.35, (KARANLIK_TABAN - p)
                                        / (KARANLIK_TABAN - KARANLIK_SIYAH) * 0.45), 2)
        return kayit

    for i in range(n):
        onceki = kayitlar[-1] if kayitlar else None
        secilen = None
        denenen = 0
        for o, kip in _sirala(i, onceki):
            # 19 Ara (denetim): tavanı dolmuş kaynak denenmeden geçilir (deneme
            # sayılmaz, 'bozuk' işaretlenmez) — yalnız 'zorunlu'/'red' kipi aşabilir
            if (kip not in ("zorunlu", "red")
                    and len(kullanim.get(_kim(o), [])) >= KAYNAK_AZAMI_KULLANIM):
                continue
            if denenen >= 12:
                break
            denenen += 1
            kayit = _uret(o, i, kip)
            if kayit is None:
                if kip == "yeni":
                    o["bozuk"] = True      # indirilemedi / siyah: bir daha denenmez
                continue
            o["kullanildi"] = True
            o["adet"] = o.get("adet", 0) + 1
            secilen = kayit
            break
        if secilen is None:
            raise RuntimeError(f"#{i+1} '{sorgular[i]}' için kullanılabilir görsel bulunamadı")
        a = secilen["aday"]
        if secilen["kip"] == "red":
            ek = " · ⚠️ QC-red (onaylı klip YOK)"
        elif secilen["yakinlas"] > 1.001 or secilen["ayna"]:
            ek = " · aynı bölüm, farklı kadraj (tekrar)"
        elif secilen["kip"] in ("tekrar", "tekrar_son", "zorunlu"):
            ek = (" · farklı hareket (tekrar)" if secilen["foto"] else " · farklı bölüm (tekrar)")
        else:
            ek = ""
        if a["tur"] == "foto":
            etiket = f"{'NASA' if a['kaynak'] == 'nasa' else 'Wikimedia'}: {a['baslik'][:30]}"
        elif a["kaynak"] == "pexels":
            etiket = (f"Pexels(QC-red): {sorgular[i]}" if secilen["qc_red"]
                      else f"Pexels: {a.get('yapimci','?')}")
        else:
            etiket = f"{a['kaynak']}: {a['baslik'][:30]}"
        secilen["etiket"] = etiket + ek
        kayitlar.append(secilen)
    return kayitlar


def klip_kirp_normalize(kaynak: Path, hedef: Path, sure_sn: float,
                        bas_sn: float = 0.0, parlat: float = 0.0,
                        yakinlas: float = 1.0, ayna: bool = False) -> None:
    """
    Kaynağı 1080×1920'a normalize eder + KEN BURNS yavaş içe-zoom (statik
    stok bile sinematik/dinamik görünür → retention). TAM `sure_sn` saniye;
    kaynak yetmezse -stream_loop -1 ile döngüye alınır.

    19 Ara ekleri (varsayılanlarıyla eski davranış birebir):
      bas_sn   — kaynağın bu saniyesinden başla (aynı klibin FARKLI bölümü)
      parlat   — aşırı karanlık klibi gamma ile aç (0 = dokunma, en çok 0,35)
      yakinlas — >1 ise ortadan o oranda yakın kadraj (aynı bölüm tekrar
                 kullanılmak zorundaysa farklı çekim gibi görünsün)
      ayna     — yatay çevir (aynı amaç)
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
    if yakinlas and yakinlas > 1.001:
        gw = int(round(HEDEF_GENISLIK * yakinlas / 2) * 2)
        gh = int(round(HEDEF_YUKSEKLIK * yakinlas / 2) * 2)
        filtre += f",scale={gw}:{gh},crop={HEDEF_GENISLIK}:{HEDEF_YUKSEKLIK}"
    if ayna:
        filtre += ",hflip"
    if parlat and parlat > 0.005:
        # gamma orta tonları açar, siyahı siyah bırakır (uzay zemini grileşmesin)
        filtre += f",eq=gamma={1 + min(parlat, 0.35):.2f}"
    _ffmpeg_calistir(
        [
            "-stream_loop", "-1",
            *(["-ss", f"{bas_sn:.3f}"] if bas_sn and bas_sn > 0.01 else []),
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


# 🔴 19 Ara 2026 — ALTYAZI FONTU + İLK KARE HOOK YAZISI.
# FONT: ASS stili 'Arial Black' istiyordu; koşucuda (ubuntu) o font yok, libass
# DejaVu Sans Bold'a düşüyordu (yayındaki karede ölçüldü: harf ~50 px, tasarlanan
# görünüm değil). Repoya OFL lisanslı Anton kondu (fonts/Anton-Regular.ttf +
# fonts/OFL.txt, kaynak github.com/google/fonts ofl/anton). Altyazı gömülürken
# fonts/ klasörü geçici klasöre kopyalanıp libass'a `fontsdir` ile verilir; ASS'te
# Fontname=Anton yazıyorsa (SENARYO paketi yazar) sistemde kurulu olmasa da bulunur.
# Stil hâlâ başka bir font istiyorsa libass eski yedeğine düşer — bozulma olmaz.
FONT_KLASORU = PANEL_KOK / "fonts"
HOOK_FONT = "Anton"
# HOOK YAZISI: ilk karede altyazıdan AYRI, büyük bir başlık yoktu (ilk karede yalnız
# 3 kelimelik altyazı bloğu). Yazı = konunun ÖZNE adı (ör. "BETELGEUSE") — altyazıyı
# birebir tekrar etmez, kelime ORTASINDAN kesilmez (yalnız boşluktan satır kırılır,
# sığmayan kelime için punto küçülür). Güvenli bölge (1080×1920 Shorts arayüzü):
# üstten %16'dan başlar, sağda 170 px boşluk (beğeni/yorum düğmeleri), alt %20'ye
# hiç inmez. SENARYO paketi aynı işi ASS içinde ya da ses_ciktilari/hook_<damga>.txt
# ile yaparsa burası onu kullanır / kendi satırını eklemez.
HOOK_YAZI_SURE_SN = 2.6
HOOK_MARGIN_L = 90
HOOK_MARGIN_R = 170
HOOK_MARGIN_V = 310        # üst kenardan (Alignment 8)
HOOK_PUNTO_AZAMI = 150
HOOK_PUNTO_ASGARI = 70
HOOK_AZAMI_KARAKTER = 30
_ANTON_EN_ORANI = 0.46     # Anton büyük harf ortalama genişlik / punto (ölçüm: test_CB_montaj/t06)


def _hook_metni_hazirla(ham: str) -> list:
    """Hook yazısını en çok 2 satıra, YALNIZ kelime sınırından böler (BÜYÜK HARF).
    Çok uzunsa sondan TAM kelime atar. Boş liste → hook yazısı konmaz."""
    kelimeler = re.sub(r"[{}\\]", "", ham or "").upper().split()
    while kelimeler and len(" ".join(kelimeler)) > HOOK_AZAMI_KARAKTER:
        kelimeler.pop()                      # tam kelime at — ortadan kesme YOK
    if not kelimeler:
        return []
    metin = " ".join(kelimeler)
    if len(kelimeler) == 1 or len(metin) <= 12:
        return [metin]
    # iki satırın uzunlukları en dengeli olacak kırılma
    en_iyi = min(range(1, len(kelimeler)),
                 key=lambda k: abs(len(" ".join(kelimeler[:k])) - len(" ".join(kelimeler[k:]))))
    return [" ".join(kelimeler[:en_iyi]), " ".join(kelimeler[en_iyi:])]


def _libass_olcegi(font_yolu: Path) -> float:
    """libass'ın ASS `Fontsize`ını piksele çevirme oranı: unitsPerEm / (usWinAscent +
    usWinDescent). libass Fontsize'ı em değil SATIR YÜKSEKLİĞİ sayar (FT_SIZE_REQUEST_
    TYPE_REAL_DIM + OS/2 win yüksekliği); Pillow `truetype(punto)` ise em boyutudur.
    Bağımlılıksız: TTF tablo dizini struct ile okunur. Okunamazsa Anton için ölçülen
    0,577 (2048 / (2876 + 674)) döner."""
    import struct
    try:
        veri = Path(font_yolu).read_bytes()
        tablo_say = struct.unpack(">H", veri[4:6])[0]
        tablolar = {}
        for k in range(tablo_say):
            kayit = veri[12 + 16 * k: 28 + 16 * k]
            tablolar[kayit[:4]] = struct.unpack(">I", kayit[8:12])[0]
        upm = struct.unpack(">H", veri[tablolar[b"head"] + 18: tablolar[b"head"] + 20])[0]
        os2 = tablolar[b"OS/2"]
        win_ust, win_alt = struct.unpack(">HH", veri[os2 + 74: os2 + 78])
        oran = upm / float(win_ust + win_alt)
        return oran if 0.3 <= oran <= 1.2 else 0.577
    except Exception:
        return 0.577


# 19 Ara (denetim): hook genişliği libass ölçeğinde. NEDEN: Pillow em boyutuyla ölçülen
# genişlik libass'ın çizdiğinden ~1,7 kat büyüktü (Anton: upm 2048, winAscent+winDescent
# 3550 → 0,577); 'MAGNETOHYDRODYNAMICS' 796 px'lik alana 456 px (harf yüksekliği ~40 px)
# çiziliyordu. ÖLÇÜM (düzeltme sonrası, siyah zemine yakıp bbox): duzelt_CB_montaj/log2/d02*.log
_LIBASS_OLCEK = _libass_olcegi(FONT_KLASORU / "Anton-Regular.ttf")


def _metin_genisligi(metin: str, punto: int) -> float:
    """Anton ile metnin libass'ta çizileceği piksel genişliği (Pillow varsa ölçer,
    yoksa oranla tahmin) — 19 Ara (denetim): libass ölçeğine çevrilir (bkz. yukarı)."""
    try:
        from PIL import ImageFont
        font = ImageFont.truetype(str(FONT_KLASORU / "Anton-Regular.ttf"), punto)
        return float(font.getlength(metin)) * _LIBASS_OLCEK
    except Exception:
        return len(metin) * punto * _ANTON_EN_ORANI * _LIBASS_OLCEK


def _hook_ass_satiri(hook_ham: str, sure_sn: float, ilk_altyazi: str = "") -> tuple:
    """(stil_satiri, dialogue_satiri) ya da (None, None).
    Altyazının ilk bloğuyla BİREBİR aynıysa hook yazısı konmaz (tekrar olmasın)."""
    satirlar = _hook_metni_hazirla(hook_ham)
    if not satirlar:
        return None, None
    duz = lambda t: re.sub(r"[^a-z0-9ğüşöçıİ ]", "", (t or "").lower()).strip()
    if ilk_altyazi and duz(" ".join(satirlar)) == duz(ilk_altyazi):
        return None, None
    kullanilabilir = HEDEF_GENISLIK - HOOK_MARGIN_L - HOOK_MARGIN_R - 24   # 24: dış çizgi payı
    punto = HOOK_PUNTO_AZAMI
    en_uzun = max(satirlar, key=len)
    while punto > HOOK_PUNTO_ASGARI and _metin_genisligi(en_uzun, punto) > kullanilabilir:
        punto -= 4
    if _metin_genisligi(en_uzun, punto) > kullanilabilir:
        return None, None          # en küçük puntoda bile sığmıyor → taşırmaktansa koyma
    # Bold=0: Anton tek ağırlıklı; Bold=1 libass'ta sahte kalınlaştırma yapıp
    # harfleri birbirine yapıştırıyor. Beyaz yazı + 7 px siyah dış çizgi.
    stil = (f"Style: HookBaslik,{HOOK_FONT},{punto},&H00FFFFFF,&H000000FF,&H00000000,"
            f"&H96000000,0,0,0,0,100,100,1,0,1,7,3,8,"
            f"{HOOK_MARGIN_L},{HOOK_MARGIN_R},{HOOK_MARGIN_V},1")

    def _z(x: float) -> str:
        return f"0:{int(x // 60):02d}:{x % 60:05.2f}"
    metin = r"{\fad(60,220)\q2}" + r"\N".join(satirlar)
    olay = (f"Dialogue: 5,{_z(0.0)},{_z(max(1.0, sure_sn))},HookBaslik,,0,0,0,,{metin}")
    return stil, olay


def _ass_hook_ekle(ass_metni: str, hook_ham: str, sure_sn: float) -> str:
    """ASS metnine hook stilini + satırını ekler. Zaten ana stil dışında bir stille
    ilk 3 sn'de yazı varsa (SENARYO paketi kendi hook'unu koymuş) DOKUNMAZ."""
    # stil satırım standart V4+ sütun sırasını varsayar; ASS başka sırayla
    # yazılmışsa (SENARYO paketi değiştirirse) yanlış okunmasın diye eklemem.
    _fmt = re.search(r"\[V4\+ Styles\]\s*\nFormat:\s*([^\n]+)", ass_metni)
    _beklenen = ("Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,"
                 "BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,"
                 "BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding")
    if not _fmt or _fmt.group(1).replace(" ", "") != _beklenen:
        return ass_metni
    olaylar = []
    for satir in ass_metni.splitlines():
        if satir.startswith("Dialogue:"):
            p = satir.split(",", 9)
            if len(p) >= 10:
                olaylar.append((p[3].strip(), _ass_zamani_sn(p[1]),
                                re.sub(r"\s+", " ", _ASS_ETIKET_RE.sub("", p[9])).strip()))
    if not olaylar:
        return ass_metni
    sayim: dict = {}
    for stil, _b, _m in olaylar:
        sayim[stil] = sayim.get(stil, 0) + 1
    ana = max(sayim, key=sayim.get)
    if any(stil != ana and bas < 3.0 for stil, bas, _m in olaylar):
        return ass_metni                      # başka paket hook'u zaten koymuş
    ilk = min((o for o in olaylar if o[0] == ana), key=lambda o: o[1])[2]
    stil_satiri, olay = _hook_ass_satiri(hook_ham, sure_sn, ilk)
    if not stil_satiri:
        return ass_metni
    cikti, stil_eklendi = [], False
    for satir in ass_metni.splitlines():
        cikti.append(satir)
        if satir.startswith("Style:") and not stil_eklendi:
            cikti.append(stil_satiri)
            stil_eklendi = True
    if not stil_eklendi:
        return ass_metni
    cikti.append(olay)
    return "\n".join(cikti) + "\n"


def altyazi_yak(video: Path, ass: Path, hedef: Path, hook_metni: str = "",
                hook_sure: float = HOOK_YAZI_SURE_SN) -> bool:
    """
    ASS altyazıyı videoya GÖMER (libass). ASS kendi stilini (sarı keyword
    highlight) taşır — force_style gerekmez. Türkçe/boşluklu path sorununu
    aşmak için dosyalar geçici klasöre ASCII adla kopyalanır.

    19 Ara: fonts/ klasörü libass'a `fontsdir` ile verilir (Anton); `hook_metni`
    doluysa ilk karelere büyük başlık yazısı eklenir. İkisi de FAIL-SOFT: hata
    olursa eski filtre (`ass=altyazi_aktif.ass`, asıl ASS) ile yeniden denenir.
    Dönüş: hook yazısı videoya GERÇEKTEN eklendiyse True.
    """
    hook_eklendi = False
    yerel_ass = GECICI_KLASOR / "altyazi_aktif.ass"
    shutil.copyfile(ass, yerel_ass)
    yerel_video = GECICI_KLASOR / "altyazi_girdi.mp4"
    shutil.copyfile(video, yerel_video)
    yerel_cikti = GECICI_KLASOR / "altyazi_cikti.mp4"

    filtre = "ass=altyazi_aktif.ass"
    try:
        if FONT_KLASORU.is_dir() and any(FONT_KLASORU.glob("*.ttf")):
            yerel_font = GECICI_KLASOR / "fonts"
            yerel_font.mkdir(exist_ok=True)
            for f in FONT_KLASORU.glob("*.ttf"):
                shutil.copyfile(f, yerel_font / f.name)
            filtre = "ass=altyazi_aktif.ass:fontsdir=fonts"
        if hook_metni and os.environ.get("CB_HOOK_YAZI", "1") != "0":
            asil = yerel_ass.read_text(encoding="utf-8", errors="ignore")
            yeni = _ass_hook_ekle(asil, hook_metni, hook_sure)
            if yeni != asil:
                yerel_ass.write_text(yeni, encoding="utf-8")
                hook_eklendi = True
    except Exception as h:
        print(f"   ↳ font/hook hazırlığı atlandı ({str(h)[:80]})", flush=True)
        filtre = "ass=altyazi_aktif.ass"
        shutil.copyfile(ass, yerel_ass)
        hook_eklendi = False

    def _gom(vf: str) -> None:
        _ffmpeg_calistir(
            [
                "-i", "altyazi_girdi.mp4",
                "-vf", vf,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-an",
                "altyazi_cikti.mp4",
            ],
            cwd=str(GECICI_KLASOR),
        )
    try:
        _gom(filtre)
    except RuntimeError as h:
        if filtre == "ass=altyazi_aktif.ass":
            raise
        print(f"   ↳ fontsdir/hook ile gömme başarısız ({str(h)[:80]}) → eski filtre", flush=True)
        shutil.copyfile(ass, yerel_ass)
        hook_eklendi = False
        _gom("ass=altyazi_aktif.ass")
    shutil.move(str(yerel_cikti), str(hedef))
    return hook_eklendi


# 🔴 19 Ara 2026 — SES KARIŞIMI: anlatıcı kısılmıyor, çıkış -14 LUFS, müzik duck'lı.
# ÖLÇÜM (yayındaki 9 video, ebur128): -26,2 … -26,7 LUFS. Sebep: `amix` varsayılanı
# (normalize=1) iki girdiyi de yarıya indiriyordu → anlatıcı -6,0 dB (yerel ölçüm:
# ses tek başına -38,5 dB ortalama → karışımda -44,5 dB); loudnorm yoktu; müzik
# -22 dB sabit + aynı -6 dB ile konuşmanın ~25 dB altında, pratikte duyulmuyordu.
# YENİ ZİNCİR:
#   anlatıcı ──────────────────────────────┐ (kazanç 1,0 — DOKUNULMAZ)
#   müzik → seviye → sidechain duck ───────┴ amix normalize=0 → loudnorm -14 LUFS
#   • müzik seviyesi ölçülerek ayarlanır: konuşma arasında anlatıcının
#     MUZIK_ARALIK_DB kadar altında; konuşma sırasında sidechain ~6-8 dB daha kısar.
#   • loudnorm iki geçişli (ölç → uygula). Ses motoru/sesin kendisi (tını, hız,
#     perde) DEĞİŞMEZ; yalnız yükseklik (kazanç) ayarlanır.
#   • ÖLÇÜM (2 gerçek Aria örneği, 35-36 sn): eski zincir -26,4 LUFS → yeni -15,3
#     (müziksiz -20,4 → -14,9). Tam -14,0 OLMUYOR: Aria'nın tepe/yükseklik oranı
#     17,7 dB (I -20,4 LUFS, tepe -2,7 dBFS); -1,5 dBTP tavanıyla -14'e çıkmak için
#     anlatıcının tepelerini ~8 dB ezmek gerekiyor (kazanç+alimiter ile denendi:
#     +9,4 dB → -13,9 LUFS, oran 12,0'a iniyor). Sesin karakterini değiştirebilir,
#     dinleyerek doğrulanamadı → YAPILMADI ("sesi bozma"); hedef -14 kalır,
#     loudnorm kendi sınırlayıcısıyla ulaşabildiği yere (-15 civarı) getirir.
# FAIL-SOFT: yeni zincir hata verirse eski filtre (aşağıda, _ses_mux_eski) çalışır.
SES_HEDEF_LUFS = -14.0
SES_TEPE_DB = -1.5
SES_LRA = 11.0
MUZIK_ARALIK_DB = 12.0          # konuşma aralarında müzik, anlatıcının kaç LU altında
MUZIK_KAZANC_YEDEK_DB = -16.0   # ölçüm yapılamazsa müziğe uygulanacak kazanç
# duck ayarı ÖLÇÜLEREK seçildi (test_CB_montaj/t07b, gerçek Aria sesi): eşik 0,02 /
# oran 3 müziği konuşmada 14 dB kısıp anlatıcının 27 dB altına gömüyordu (duyulmaz);
# eşik 0,05 / oran 2 → konuşmada ~7 dB kısar: müzik konuşurken anlatıcının ~20 dB,
# cümle aralarında ~12,5 dB altında.
# 19 Ara (denetim): zarf yavaşlatıldı — attack 15 → 100 ms, release 400 → 1000 ms.
# ÖLÇÜM (d06_ses.py, 4 sentetik müzik, 27,6 sn): eski ayarda müzik seviyesi 50 ms
# içinde 3 dB'den fazla 24-26 kez sıçrıyordu (azami 6,6-7,1 dB) = pompalama riski.
# Yeni ayarın ölçümü: duzelt_CB_montaj/log/d06_sonra.log. Dinlenerek SINANAMADI.
MUZIK_DUCK = "threshold=0.05:ratio=2:attack=100:release=1000:makeup=1"


def _lufs_olc(dosya: Path, sure: float = 0.0) -> float | None:
    """Dosyanın bütünleşik ses yüksekliği (LUFS, EBU R128). Ölçülemezse None."""
    try:
        r = subprocess.run(
            [FFMPEG, "-hide_banner", "-nostats", *(["-t", f"{sure:.1f}"] if sure else []),
             "-i", str(dosya), "-vn", "-af", "ebur128=framelog=quiet", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120)
        m = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", r.stderr or "")
        return float(m[-1]) if m else None
    except Exception:
        return None


def _loudnorm_olc(girdiler: list, zincir: str, cikis_etiketi: str) -> dict | None:
    """1. geçiş: zincirin sonundaki sesin loudnorm ölçümleri (json)."""
    try:
        r = subprocess.run(
            [FFMPEG, "-hide_banner", "-nostats", "-y", *girdiler, "-filter_complex",
             f"{zincir};[{cikis_etiketi}]loudnorm=I={SES_HEDEF_LUFS}:TP={SES_TEPE_DB}:"
             f"LRA={SES_LRA}:print_format=json[olc]",
             "-map", "[olc]", "-f", "null", "-"],
            capture_output=True, text=True, timeout=240)
        m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr or "", re.S)
        if not m:
            return None
        veri = json.loads(m.group(0))
        float(veri["input_i"]); float(veri["input_tp"])
        float(veri["input_lra"]); float(veri["input_thresh"])
        if veri["input_i"] in ("-inf", "inf"):
            return None
        return veri
    except Exception:
        return None


def _ses_mux_eski(video: Path, mp3: Path, hedef: Path, muzik: Path | None = None) -> None:
    """19 Ara öncesi karışım (yedek yol): amix varsayılanı, loudnorm yok."""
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


def ses_mux(video: Path, mp3: Path, hedef: Path, muzik: Path | None = None) -> bool:
    """
    Video + TTS sesi (+ varsa arka plan müziği) → final MP4.
    19 Ara: anlatıcı kısılmaz; müzik konuşma altında duck'lanır; çıkış ~-14 LUFS,
    gerçek tepe ≤ -1,5 dBTP. Hata olursa eski karışıma (_ses_mux_eski) düşer.
    19 Ara (denetim): çıkışa yalnız DOĞRUSAL kazanç uygulanır (aşağıdaki not);
    dönüş = müzik videoya gerçekten karıştı mı (müzik geçmişi buna göre yazılır).
    """
    try:
        girdiler = ["-i", str(video), "-i", str(mp3)]
        muzik_var = bool(muzik and Path(muzik).exists())
        if muzik_var:
            girdiler += ["-i", str(muzik)]
            anlatici_lufs = _lufs_olc(mp3)
            muzik_lufs = _lufs_olc(muzik, 60.0)
            if anlatici_lufs is not None and muzik_lufs is not None:
                kazanc = (anlatici_lufs - MUZIK_ARALIK_DB) - muzik_lufs
                kazanc = max(-40.0, min(6.0, kazanc))
            else:
                kazanc = MUZIK_KAZANC_YEDEK_DB
            zincir = (
                "[1:a]aresample=48000,asplit=2[an][anh];"
                f"[2:a]aresample=48000,volume={kazanc:.2f}dB,aloop=loop=-1:size=2e+09,"
                "afade=t=in:st=0:d=0.4[bgh];"
                f"[bgh][anh]sidechaincompress={MUZIK_DUCK}[bg];"
                "[an][bg]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mix]"
            )
        else:
            kazanc = None
            zincir = "[1:a]aresample=48000[mix]"
        # 🔴 19 Ara (denetim / yönetici kararı): ANLATICIYA YALNIZ DOĞRUSAL KAZANÇ.
        # NE: loudnorm artık yalnız ÖLÇER (1. geçiş); uygulama tek bir sabit kazançtır:
        #     kazanç = min(hedef − ölçülen I, tepe tavanı − ölçülen gerçek tepe).
        # NEDEN: 2. geçişteki `loudnorm … linear=true` fiilen DİNAMİK kipte çalışıyordu
        #     (özet: 'Normalization Type: Dynamic'). −14 LUFS için +6,35 dB gerekiyor,
        #     bu tepeyi +3,6 dBTP'ye çıkarır; ffmpeg doğrusal kipten kendiliğinden
        #     çıkıp anlatıcının tepelerini ~4,5 dB sınırlıyor ve hece bazında kazancı
        #     +1,4 … +7,6 dB oynatıyordu (denetim ölçümü, gerçek Aria mp3). Bu bir
        #     sınırlayıcı + sıkıştırıcıdır; karar: tını değiştiren işlem UYGULANMAZ.
        # SONUÇ (ölçüm: duzelt_CB_montaj/log/d06_sonra.log): çıkış −14/−15 değil,
        #     tepe tavanının izin verdiği yerde kalır (Aria örneğinde ≈ −19 LUFS;
        #     eski yayınlar −26,2 idi). 100 ms pencerelerde kazanç sapması 0 dB.
        # Ölçüm yapılamazsa kazanç 0 dB (dinamik loudnorm'a DÜŞÜLMEZ).
        ses_kazanc = 0.0
        if olcum := _loudnorm_olc(girdiler, zincir, "mix"):
            try:
                ses_kazanc = min(SES_HEDEF_LUFS - float(olcum["input_i"]),
                                 SES_TEPE_DB - float(olcum["input_tp"]))
                ses_kazanc = max(-12.0, min(20.0, ses_kazanc))
            except (KeyError, TypeError, ValueError):
                ses_kazanc = 0.0
        son = f"volume={ses_kazanc:.2f}dB"
        _ffmpeg_calistir(
            [
                *girdiler,
                "-filter_complex", f"{zincir};[mix]{son}[aout]",
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-shortest",
                "-movflags", "+faststart",
                str(hedef),
            ]
        )
        cikis = _lufs_olc(hedef)
        print(f"   ↳ ses: giriş {olcum['input_i'] if olcum else '?'} LUFS / tepe "
              f"{olcum['input_tp'] if olcum else '?'} dBTP → doğrusal kazanç "
              f"{ses_kazanc:+.2f} dB (sınırlayıcı/sıkıştırma YOK) → çıkış "
              f"{cikis if cikis is not None else '?'} LUFS (hedef {SES_HEDEF_LUFS}, "
              f"tepe tavanı {SES_TEPE_DB} dBTP)"
              + (f" · müzik kazancı {kazanc:+.1f} dB" if kazanc is not None else ""),
              flush=True)
        return muzik_var
    except Exception as h:
        print(f"   ↳ yeni ses karışımı başarısız ({str(h)[:100]}) → eski karışım", flush=True)
        _ses_mux_eski(video, mp3, hedef, muzik)
        return bool(muzik and Path(muzik).exists())


# ---------------------------------------------------------------------------
# Ana akış
# ---------------------------------------------------------------------------
def _konu_basligi_oku() -> str:
    """haberler.json'daki konu başlığı (yalnız OKUR). Yoksa boş."""
    try:
        veri = json.loads((PANEL_KOK / "haberler.json").read_text(encoding="utf-8"))
        return str(((veri.get("haberler") or [{}])[0]).get("baslik") or "").strip()
    except Exception:
        return ""


def _acil_durum_klipleri(sorgular: list, sure_sn: float, api_key: str, damga: str,
                         konu: str) -> tuple:
    """Yeni toplama zinciri çökerse: 19 Ara öncesi akış (3 klip, klip başına QC).
    Dönüş: (kayitlar, sureler, kullanılan sorgular)."""
    secim = ([sorgular[0], sorgular[len(sorgular) // 2], sorgular[-1]]
             if len(sorgular) >= KLIP_SAYISI else list(sorgular))
    klip_basina = sure_sn / len(secim)
    kayitlar = []
    for sira, kw in enumerate(secim, 1):
        ham = GECICI_KLASOR / f"ham_{damga}_acil{sira}.mp4"
        bilgi = gorsel_kaynak_indir(kw, ham, klip_basina, api_key, sira=sira, baslik=konu)
        _kaynak = str(bilgi.get("fotograf", ""))
        _foto = _kaynak.startswith(("Wikimedia:", "NASA:", "AI-Gemini:"))
        _qcred = bool(bilgi.get("qc_red")) or _kaynak.startswith("Pexels(QC-red):")
        kayitlar.append({
            "ham": ham, "foto": _foto, "qc_red": _qcred, "bas": 0.0, "yakinlas": 1.0, "ayna": False,
            "parlat": 0.0, "foto_jpg": None, "hareket": None, "hazir_video": True,
            "etiket": _kaynak, "skor": None, "kip": "acil",
            # 19 Ara (denetim): atıf/lisans indirme fonksiyonundan taşınır (eskiden
            # Wikimedia CC BY fotoğrafı yazarsız, lisanssız 'Wikimedia Commons' yazılıyordu)
            "aday": {"kimlik": "", "kaynak": bilgi.get("kaynak", "pexels"),
                     "baslik": bilgi.get("title", kw), "boyut": bilgi.get("boyut", (0, 0)),
                     "atif": bilgi.get("atif") or (
                              "NASA" if _kaynak.startswith("NASA:") else
                              "Wikimedia Commons" if _kaynak.startswith("Wikimedia:")
                              else f"{_kaynak} / Pexels"),
                     "atif_zorunlu": bool(bilgi.get("atif_zorunlu")),
                     "lisans": bilgi.get("lisans", ""),
                     "sayfa": bilgi.get("sayfa") or bilgi.get("url", ""),
                     "tur": "foto" if _foto else "video"},
        })
    return kayitlar, [klip_basina] * len(secim), secim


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
        # 19 Ara (denetim): başlık + KONU paketinin hazır özne alanları (bkz. _haber_oku)
        _haber = _haber_oku()
        _baslik = _haber["baslik"]
        try:
            import gorsel_kaynak as _gk0
            _gk0.ag_sifirla()                 # devre kesici defteri koşu başında temiz
        except Exception:
            pass

        # 19 Ara — TEMPO: sabit 3 klip yerine süreye göre plan (bkz. KLIP_HEDEF_SN).
        try:
            sureler = klip_plani(sure_sn, ass)
            if not sureler or abs(sum(sureler) - sure_sn) > 0.05:
                raise RuntimeError(f"plan toplamı tutmuyor: {sureler}")
        except Exception as _h:
            _alt(f"⚠️ klip planı kurulamadı ({str(_h)[:70]}) → eşit {KLIP_SAYISI} klip")
            sureler = [sure_sn / KLIP_SAYISI] * KLIP_SAYISI
        _alt(f"Plan:   {len(sureler)} klip · " + " / ".join(f"{s:.1f}" for s in sureler) + " sn")

        _adim(2, "Pexels API anahtarı kontrol ediliyor...")
        api_key = _pexels_anahtarini_oku()
        _alt(f"PEXELS_API_KEY uzunluğu: {len(api_key)} karakter ✓")

        _adim(3, f"Senaryo Gemini'ye → özne + {len(sureler)} çekim sorgusu (tek çağrı)...")
        metinler = dilim_metinleri(sureler, ass, senaryo)
        cekim = cekim_sorgulari_uret(senaryo, metinler, _baslik,
                                     ozne_ad=_haber["ozne"], konu_kategori=_haber["kategori"])
        keywords = cekim["sorgular"]
        ozne, kategori = cekim["ozne"], cekim["kategori"]
        _ozne_kaynak = cekim.get("ozne_kaynak", "tahmin")
        _alt(f"özne: '{ozne or '?'}' (kaynak: {_ozne_kaynak}) · kategori: '{kategori or '?'}'")
        for i, (k, m) in enumerate(zip(keywords, metinler), 1):
            _alt(f"#{i} [{sureler[i-1]:.1f} sn] {k}   ⟵ “{m[:46]}”")

        _adim(4, "Görsel kaynak (Pexels + NASA/ESA video + NASA/Wikimedia foto) — "
                 "toplu vision QC, tek çağrı...")
        _konu_qc = " — ".join(x for x in (_baslik, _konu) if x)[:260]
        try:
            kayitlar = gorselleri_topla(keywords, ozne, kategori, _konu_qc, sureler,
                                        api_key, damga, wiki_baslik=_haber["wiki"])
        except Exception as _h:
            # FAIL-SOFT: yeni zincir ne sebeple çökerse çöksün eski akış çalışsın.
            _alt(f"⚠️ yeni görsel zinciri başarısız ({type(_h).__name__}: {str(_h)[:90]}) "
                 f"→ ACİL DURUM: eski {KLIP_SAYISI} kliplik akış")
            # 19 Ara (denetim): acil akış da süre bütçeli; kapanan sunucular kapalı kalır
            try:
                import gorsel_kaynak as _gk0
                _gk0.ag_butce_baslat(ACIL_DURUM_BUTCE_SN)
            except Exception:
                _gk0 = None
            try:
                kayitlar, sureler, keywords = _acil_durum_klipleri(
                    keywords, sure_sn, api_key, damga, _konu)
            finally:
                if _gk0 is not None:
                    _gk0.ag_butce_baslat(None)
        ham_klipler: list[Path] = [k["ham"] for k in kayitlar]
        kaynak_foto_mu: list[bool] = [bool(k["foto"]) for k in kayitlar]
        # 29 Kas: NASA da fotograf → Ken Burns; hareketsiz oldugu icin hook
        # adayi SAYILMAZ (olcum: tum klipleri red olan n=7 video Hook QC
        # 5,43 ve %29'u private). Hareketli Pexels klibi varsa o basa gelir.
        zayif_hook_mu: list[bool] = [bool(k["foto"] or k["qc_red"]) for k in kayitlar]   # 18 Eki: fotograf VEYA QC-red klip
        for sira, k in enumerate(kayitlar, 1):
            _b = k["aday"].get("boyut") or (0, 0)
            _alt(
                f"#{sira} '{keywords[sira-1] if sira <= len(keywords) else '?'}' → "
                f"{_b[0]}×{_b[1]}, "
                f"kaynak: {k.get('etiket','?')} "
                f"({k['ham'].stat().st_size/1024:.0f} KB"
                + (f", skor {k['skor']}" if k.get("skor") is not None else "") + ")"
            )
        _qc_red_adet = sum(1 for k in kayitlar if k["qc_red"])
        _alt(f"ÖZET: {len(kayitlar)} klip · benzersiz kaynak "
             f"{len({k['aday'].get('kimlik') or id(k) for k in kayitlar})} · "
             f"foto {sum(kaynak_foto_mu)} · QC-red {_qc_red_adet}")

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
        # 19 Ara: gorselleri_topla hook'u zaten "hareketli + onayli" diye seciyor;
        # bu blok SON SAVUNMA olarak aynen duruyor. Takas artik klip KAYDINI tasir
        # (baslangic ofseti, parlatma, foto hareketi kliple birlikte gider).
        parlakliklar = [(k["parlaklik"] if k.get("parlaklik") is not None
                         else _klip_parlaklik(k["ham"], 2.0, k.get("bas") or 0.0))
                        for k in kayitlar]
        for _i, (_k, _p) in enumerate(zip(ham_klipler, parlakliklar), 1):
            _alt(f"#{_i} parlaklik: {_p:.0f}/255"
                 + ("  ⚠️ taban altinda" if 0 <= _p < HOOK_PARLAKLIK_TABANI else "")
                 + (f"  → gamma +{kayitlar[_i-1]['parlat']:.2f}"
                    if kayitlar[_i-1].get("parlat") else ""))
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
                kayitlar[0], kayitlar[saglam] = kayitlar[saglam], kayitlar[0]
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

        def _normalize_et(k: dict, normal: Path, _sure: float, sira: int,
                          ek_yakinlas: float = 1.0) -> None:
            kaynak = k["ham"]
            if k.get("foto_jpg") is not None and not k.get("hazir_video"):
                # 19 Ara: fotoğraf burada, klibin KESİN süresiyle hareketlendirilir
                kaynak = GECICI_KLASOR / f"foto_video_{damga}_{sira}.mp4"
                foto_video_yap(k["foto_jpg"], kaynak, _sure,
                               hareket=k.get("hareket") or "yakinlas")
            klip_kirp_normalize(kaynak, normal, _sure, bas_sn=k.get("bas") or 0.0,
                                parlat=k.get("parlat") or 0.0,
                                yakinlas=(k.get("yakinlas") or 1.0) * ek_yakinlas,
                                ayna=bool(k.get("ayna")))
            if not normal.exists() or normal.stat().st_size < 2000:
                raise RuntimeError("normalize çıktısı boş")

        for sira, (k, klip_sure) in enumerate(zip(kayitlar, sureler), 1):
            normal = GECICI_KLASOR / f"normal_{damga}_{sira}.mp4"
            # son klibe küçük pay: -shortest sesi son kelimede kesmesin
            _sure = klip_sure + (0.12 if sira == len(kayitlar) else 0.0)
            try:
                _normalize_et(k, normal, _sure, sira)
            except Exception as _nh:
                # 19 Ara (denetim): TEK BOZUK DOSYA KOŞUYU ÖLDÜRMESİN. Eskiden buradaki
                # ffmpeg hatası doğrudan rc=4 idi (acil durum yedeği bu adımı kapsamıyordu).
                # Yedek: videonun BAŞKA bir klibinin kaynağı, %12 yakın kadrajla (komşu
                # olmayan önce). Hiçbiri işlenemezse hata yükseltilir (eski davranış).
                _alt(f"⚠️ #{sira} normalize edilemedi ({str(_nh)[:70]}) → başka klibin kaynağı")
                _bagis = sorted((j for j in range(len(kayitlar)) if j != sira - 1),
                                key=lambda j: (abs(j - (sira - 1)) <= 1, abs(j - (sira - 1))))
                _oldu = False
                for j in _bagis:
                    try:
                        normal.unlink(missing_ok=True)
                        _normalize_et(kayitlar[j], normal, _sure, sira, ek_yakinlas=1.12)
                    except Exception:
                        continue
                    kayitlar[sira - 1] = dict(
                        kayitlar[j], etiket=str(kayitlar[j].get("etiket", ""))
                        + f" · #{sira} bozuk dosya yerine (tekrar)")
                    parlakliklar[sira - 1] = parlakliklar[j]
                    _alt(f"   #{sira} ← #{j+1} klibinin kaynağı (yakın kadraj)")
                    _oldu = True
                    break
                if not _oldu:
                    raise RuntimeError(f"#{sira} ve yedekleri normalize edilemedi: {str(_nh)[:120]}")
            normal_klipler.append(normal)
            _alt(f"#{sira} → {normal.name} ({normal.stat().st_size/1024:.0f} KB, {_sure:.2f} sn)")
        # 19 Ara: video SİYAH KAREDE bitmesin — son klibin son saniyesi ölçülür.
        try:
            _son_p = _klip_parlaklik(normal_klipler[-1], 1.0, max(0.0, sureler[-1] - 1.0))
            if 0 <= _son_p < KARANLIK_RED and len(kayitlar) > 1:
                _en_parlak = max(range(len(kayitlar) - 1), key=lambda i: parlakliklar[i])
                k = kayitlar[_en_parlak]
                _yedek = GECICI_KLASOR / f"normal_{damga}_son_yedek.mp4"
                kaynak = k["ham"]
                if k.get("foto_jpg") is not None and not k.get("hazir_video"):
                    kaynak = GECICI_KLASOR / f"foto_video_{damga}_son.mp4"
                    foto_video_yap(k["foto_jpg"], kaynak, sureler[-1] + 0.12, hareket="uzaklas")
                klip_kirp_normalize(kaynak, _yedek, sureler[-1] + 0.12,
                                    bas_sn=k.get("bas") or 0.0, parlat=k.get("parlat") or 0.0,
                                    yakinlas=1.12)
                normal_klipler[-1] = _yedek
                kayitlar[-1] = dict(k, etiket=str(k.get("etiket", "")) + " · son kare siyahtı, değişti")
                _alt(f"⚠️ son klibin sonu fiilen siyah ({_son_p:.0f}/255) → #{_en_parlak+1} "
                     f"klibi yakın kadrajla kapanışa kondu")
        except Exception as _h:
            _alt(f"son kare kontrolü atlandı ({str(_h)[:60]})")

        _adim(6, "Klipler ffmpeg concat ile birleştiriliyor...")
        birlesik = GECICI_KLASOR / f"birlesik_{damga}.mp4"
        klipleri_birlestir(normal_klipler, birlesik)
        _alt(f"birlesik → {birlesik.name} ({birlesik.stat().st_size/1024:.0f} KB)")

        _adim(7, "ASS altyazı (sarı keyword highlight) videoya gömülüyor...")
        altyazili = GECICI_KLASOR / f"altyazili_{damga}.mp4"
        # hook yazısı: SENARYO paketi hook_<damga>.txt bıraktıysa o, yoksa özne adı
        # 19 Ara (denetim): öncelik hook_<damga>.txt → ozne_ad (haberler.json) →
        # Gemini öznesi. Başlıktan TAHMİN edilen özne yalnız 2+ kelimeyse ya da rakam
        # içeriyorsa yazılır: tek kelimelik tahmin ('DID', 'BIG', 'LIGHT' ölçüldü)
        # 150 puntoyla ekrana basılmasın — yanlış yazı, yazı olmamasından kötüdür.
        _hook_ozne = ozne
        if _ozne_kaynak == "tahmin" and not (
                len(ozne.split()) >= 2 or any(c.isdigit() for c in ozne)):
            _hook_ozne = ""
        _hook_dosya = SES_KLASORU / f"hook_{damga}.txt"
        try:
            _hook_yazi = (_hook_dosya.read_text(encoding="utf-8").strip()
                          if _hook_dosya.exists() else "") or _hook_ozne
        except Exception:
            _hook_yazi = _hook_ozne
        _hook_var = altyazi_yak(birlesik, ass, altyazili, hook_metni=_hook_yazi,
                                hook_sure=min(HOOK_YAZI_SURE_SN, max(1.2, sureler[0])))
        _alt(f"altyazılı → {altyazili.name} ({altyazili.stat().st_size/1024:.0f} KB)"
             + (f" · hook yazısı: “{_hook_yazi[:30]}”" if _hook_var else " · hook yazısı yok"))

        _adim(8, "Arka plan müzik — önce Suno kütüphane, sonra Jamendo CC fallback...")
        muzik_yolu = GECICI_KLASOR / f"bgm_{damga}.mp3"
        muzik_var = False
        _SON_MUZIK.clear()

        # 1. öncelik: Suno Pro elle üretilmiş kütüphane (suno_tracks/*.mp3)
        try:
            import suno_kutuphane
            # 19 Ara: son 12 videoda çalan Suno parçaları mümkünse seçilmez
            _suno_haric = [str(k.get("ad", "")) for k in muzik_gecmisi_oku()[-MUZIK_TEKRAR_YASAK:]
                           if str(k.get("kaynak")) == "suno"]
            suno_yolu = suno_kutuphane.track_sec(keywords[0] if keywords else None,
                                                 haric=_suno_haric)
            if suno_yolu and Path(suno_yolu).exists():
                # NOT: 'shutil' modül seviyesinde import edili — local 'import shutil'
                # kullanma; Python local-scope shadowing modül sonundaki shutil.rmtree'yi
                # bozar (UnboundLocalError).
                import shutil as _shutil
                _shutil.copy(suno_yolu, muzik_yolu)
                muzik_var = True
                _SON_MUZIK.update({"id": f"suno:{Path(suno_yolu).name}",
                                   "ad": Path(suno_yolu).name, "kaynak": "suno",
                                   "t": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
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
                # 19 Ara: iki tur — önce yalnız TAZE parça (son 12 videoda çalmamış),
                # hiçbir terimde taze yoksa tekrara izin verilir (müziksiz video çıkmasın).
                import random as _rnd
                _havuz = _rnd.sample(KOZMIK_ARAMALAR, len(KOZMIK_ARAMALAR))
                muzik_var = False
                for _tekrar in (False, True):
                    for muzik_arama in _havuz[:4]:
                        _alt(f"DEBUG: Jamendo arama sorgusu='{muzik_arama}'"
                             + (" (tekrara izinli)" if _tekrar else ""))
                        if jamendo_muzik_indir(muzik_arama, muzik_yolu, muzik_key,
                                               tekrara_izin=_tekrar):
                            muzik_var = True
                            break
                    if muzik_var:
                        break
                if muzik_var:
                    _alt(f"Müzik (Jamendo): '{muzik_arama}' → {muzik_yolu.name} ({muzik_yolu.stat().st_size/1024:.0f} KB)")
                else:
                    _alt(f"Müzik atlandı: Jamendo aramasından dosya gelmedi.")

        _adim(9, "TTS + müzik mux'lanıyor → final MP4...")
        final = CIKTI_KLASOR / f"shorts_{damga}.mp4"
        _muzik_karisti = ses_mux(altyazili, mp3, final, muzik_yolu if muzik_var else None)
        muzik_var = bool(muzik_var and _muzik_karisti)
        boyut_mb = final.stat().st_size / (1024 * 1024)
        _alt(f"FİNAL: {final.name} ({boyut_mb:.2f} MB)")
        # 19 Ara (denetim / yönetici kararı): müzik geçmişi YALNIZ müzikli final video
        # çıktıysa yazılır; aynı parça yeniden kullanıldıysa kaydının `t`si güncellenir
        # (muzik_gecmisi_ekle). Müziksiz videoda deftere dokunulmaz.
        if muzik_var and _SON_MUZIK.get("id"):
            _SON_MUZIK["t"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            _SON_MUZIK["video"] = damga
            muzik_gecmisi_ekle(dict(_SON_MUZIK))
            _alt(f"müzik geçmişi: {_SON_MUZIK.get('ad', '?')[:40]} (video {damga})")
        elif not muzik_var:
            _SON_MUZIK.clear()

        # 19 Ara: atıf dosyası (CC BY 4.0 kaynaklar için ZORUNLU) + klip hafızası.
        # İkisi de video hazır olduktan SONRA yazılır; hata videoyu etkilemez.
        try:
            import gorsel_kaynak as _gk
            # 19 Ara (denetim): görsel denetim durumu atıf dosyasına (YAYIN paketi isteği)
            _gd = ("acil" if any(k.get("kip") == "acil" for k in kayitlar) else
                   "denetimsiz" if all(k.get("denetimsiz") for k in kayitlar) else
                   "denetimli")
            _atif = _gk.atif_yaz(damga, [k["aday"] for k in kayitlar], CIKTI_KLASOR,
                                 muzik=(dict(_SON_MUZIK) if muzik_var and _SON_MUZIK else None),
                                 gorsel_denetim=_gd)
            if _atif:
                _alt(f"atıf dosyası: {_atif.name}")
            _kimlikler = [k["aday"].get("kimlik") for k in kayitlar if k["aday"].get("kimlik")]
            if _kimlikler and _gk.hafiza_ekle(_kimlikler, video=damga):
                _alt(f"klip hafızası: {len(set(_kimlikler))} klip kullanilan_klipler.json'a yazıldı")
        except Exception as _h:
            _alt(f"atıf/hafıza yazımı atlandı ({str(_h)[:70]})")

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

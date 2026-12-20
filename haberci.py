"""
haberci.py — YouTube Shorts için Teknoloji Haberi Çekici

Son 24 saatin en popüler 3 teknoloji haberini getirir.

Kaynaklar (hepsi RESMİ API, scraping yok, ban riski sıfır):
    1) HackerNews Firebase API  → gerçek "score" metriği ile popülerlik
    2) Reddit r/technology .json → "ups" metriği ile popülerlik

# 19 Ara 2026: yukarıdaki tarif tarihseldir (kanal teknolojiden uzay nişine geçti, Reddit 17 Haz'da
# 403 oldu). Güncel akış: konu_havuzu.json (912 doğrulanmış konu) → 45 gün özne soğuması →
# olgu_kaynak.py (Wikipedia + NASA Exoplanet Archive'dan birimli olgular) → tek Gemini çağrısı
# (açı + ≤45 karakter başlık) → Python sayı/üstünlük kapısı. Ayrıntı: `en_populer_3`.

Çıktı: JSON dosyası ve konsol özeti
    {
      "uretim_zamani": "...",
      "haberler": [
        {"baslik": "...", "url": "...", "kaynak": "HN", "skor": 1234, "yas_saat": 8.2},
        ...
      ]
    }
"""

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import requests


# NIS: UZAY + ASTRONOMI + KOZMOS (viral bilim/keşif formatı)
# Kaynaklar: tek bir konuya değil çoğunlukla görsel/duygusal/şaşırtıcı içeriğe
# odaklı, telif riski sıfır subreddit'ler.
REDDIT_URLS = [
    "https://www.reddit.com/r/space/top.json?t=day&limit=25",
    "https://www.reddit.com/r/astronomy/top.json?t=day&limit=25",
    "https://www.reddit.com/r/spaceporn/top.json?t=day&limit=25",
    "https://www.reddit.com/r/astrophotography/top.json?t=day&limit=25",
    "https://www.reddit.com/r/cosmology/top.json?t=day&limit=25",
]
KULLANICI_AJANI = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15"

# Eski HN/r/technology sabitleri (geçici — referans/import kırılmasın diye)
HN_TOP_URL = ""
HN_ITEM_URL = ""
HN_TARANACAK_ADET = 0
REDDIT_URL = REDDIT_URLS[0]

ZAMAN_PENCERESI_SAAT = 48  # niş içerikte gün gün taze değil, "viral son 2 gün"
ISTEK_ZAMAN_ASIMI = 10
ISTEKLER_ARASI_GECIKME = 0.05

CIKTI_DOSYASI = Path(__file__).parent / "haberler.json"
GECMIS_DOSYASI = Path(__file__).parent / "haber_gecmisi.json"
GECMIS_AZAMI_KAYIT = 1000  # eski kayıtlar bu sayının üzerine çıkınca budanır


def _simdi_utc() -> datetime:
    return datetime.now(timezone.utc)


def _yas_saat(unix_zaman: int) -> float:
    fark = _simdi_utc() - datetime.fromtimestamp(unix_zaman, tz=timezone.utc)
    return fark.total_seconds() / 3600


def hackernews_haberleri() -> list[dict]:
    """KAPATILDI — nişten çıkarıldı. Geri uyumluluk için boş döner."""
    return []


def _praw_clienti():
    """Reddit OAuth client (PRAW). Eğer credentials yoksa None döner ve
    anonim JSON fallback'e geçer."""
    import os
    cid = os.environ.get("REDDIT_CLIENT_ID")
    csec = os.environ.get("REDDIT_CLIENT_SECRET")
    if not (cid and csec):
        return None
    try:
        import praw
    except ImportError:
        print("[haberci] praw yok — anonim fallback")
        return None
    try:
        r = praw.Reddit(
            client_id=cid,
            client_secret=csec,
            user_agent="TrendCatcher/1.0 by /u/trendcatcher_bot",
            read_only=True,
        )
        # Test
        _ = r.subreddit("test").display_name
        return r
    except Exception as h:
        print(f"[haberci] PRAW client başarısız: {h}")
        return None


def _reddit_praw_fetch(reddit, sub_name: str) -> list[dict]:
    """PRAW ile bir subreddit'in günlük top postlarını çek."""
    out = []
    try:
        for post in reddit.subreddit(sub_name).top(time_filter="day", limit=25):
            if post.stickied or post.over_18: continue
            url = post.url or ""
            if not (url and post.title and post.created_utc): continue
            yas = _yas_saat(int(post.created_utc))
            if yas > ZAMAN_PENCERESI_SAAT: continue
            out.append({
                "baslik": post.title,
                "url": url,
                "kaynak": f"r/{sub_name}",
                "skor": int(post.ups or 0),
                "yas_saat": round(yas, 1),
                "yorum_sayisi": int(post.num_comments or 0),
            })
    except Exception as h:
        print(f"[haberci] PRAW r/{sub_name}: {h}")
    return out


# 19 Ara: bu fonksiyon ARTIK ÇAĞRILMIYOR (17 Haz'dan beri GitHub IP'lerine 403). Tanım duruyor.
def reddit_haberleri() -> list[dict]:
    """4 viral subreddit'ten son 48 saatin top postları (uzay/astronomi/bilim).

    Önce PRAW (OAuth) dener — GitHub Actions IP'lerinden 403 alma riskini
    sıfırlar. Credentials yoksa anonim JSON fallback'e döner."""
    reddit = _praw_clienti()
    if reddit is not None:
        print("[haberci] Reddit PRAW (OAuth) modunda")
        haberler = []
        for url in REDDIT_URLS:
            sub = url.split("/r/")[1].split("/")[0]
            haberler.extend(_reddit_praw_fetch(reddit, sub))
            time.sleep(0.5)
        return haberler

    # Anonim JSON fallback
    haberler: list[dict] = []
    for url in REDDIT_URLS:
        sub = url.split("/r/")[1].split("/")[0]
        try:
            yanit = requests.get(
                url,
                timeout=ISTEK_ZAMAN_ASIMI,
                headers={"User-Agent": KULLANICI_AJANI},
            )
            yanit.raise_for_status()
            gonderiler = yanit.json().get("data", {}).get("children", [])
        except requests.RequestException as hata:
            print(f"[haberci] r/{sub} alınamadı: {hata}")
            continue

        for g in gonderiler:
            veri = g.get("data", {})
            if veri.get("stickied") or veri.get("over_18"):
                continue
            url_h = veri.get("url_overridden_by_dest") or veri.get("url")
            baslik = veri.get("title")
            olusturma = veri.get("created_utc")
            if not (url_h and baslik and olusturma):
                continue
            yas = _yas_saat(int(olusturma))
            if yas > ZAMAN_PENCERESI_SAAT:
                continue
            haberler.append(
                {
                    "baslik": baslik,
                    "url": url_h,
                    "kaynak": f"r/{sub}",
                    "skor": int(veri.get("ups", 0)),
                    "yas_saat": round(yas, 1),
                    "yorum_sayisi": int(veri.get("num_comments", 0)),
                }
            )
        time.sleep(ISTEKLER_ARASI_GECIKME * 5)  # subreddit'ler arası nezaket

    return haberler


def _tekrarlari_ele(haberler: Iterable[dict]) -> list[dict]:
    gorulen: dict[str, dict] = {}
    for h in haberler:
        anahtar = h["url"].split("?")[0].rstrip("/")
        if anahtar not in gorulen or h["skor"] > gorulen[anahtar]["skor"]:
            gorulen[anahtar] = h
    return list(gorulen.values())


def _normalize_url(url: str) -> str:
    return url.split("?")[0].rstrip("/").lower()


# 19 Ara: bu fonksiyon ARTIK ÇAĞRILMIYOR (tanım geriye uyumluluk için duruyor).
# Ölçüm: son 29 koşunun 29'unda "pytrends trend seed alınamadı" (Google 404/429);
# çalıştığı dönemde de ABD genel arama trendi (spor/magazin) uzay nişiyle ilgisizdi.
def gunun_trend_seedleri() -> list[str]:
    """
    Google Trends (pytrends) — günün US trending searches'inden seed çek.
    Gemini fallback'e "şu konular şu an viral" ipucu olarak verilir.
    Fail-safe: pytrends hata verirse boş döner, ana akış bozulmaz.
    """
    try:
        from pytrends.request import TrendReq
        pt = TrendReq(hl="en-US", tz=0, timeout=(5, 10))
        df = pt.trending_searches(pn="united_states")
        seedler = [str(s) for s in df[0].head(10).tolist()]
        return seedler
    except Exception as hata:
        print(f"[haberci] pytrends trend seed alınamadı: {hata}")
        return []


GEMINI_KONU_SISTEM = """You produce viral YouTube Shorts TOPICS for a
SPACE / ASTRONOMY / COSMOS channel called CosmoBytes. Output ONLY a JSON array of EXACTLY
3 topic objects.

Each topic = a well-established, factual, surprising fact about a cosmic
phenomenon, planet, galaxy, star, or space wonder that:
- Has clear visual potential (NASA/JWST/Hubble images, Pexels stock exists)
- Is broadly known and TRUE (no debunked theories, no speculation as fact)
- Stops the scroll: emotionally surprising or beautiful

═══ PROVEN VIRAL PATTERNS (CosmoBytes top performers — 25 Haz 2026 güncel) ═══
These videos got 5-10× the channel average. ADAPT these patterns:

  🚀 2091 izl: "The Milky Way's Secret: Sagittarius A*"
     PATTERN: ICONIC ASTRONOMICAL NAME + "SECRET/HIDDEN" → MUST USE
  ✅ 1100 izl: "Rogue Planets Drift Alone in Interstellar Space Without a Sun"
     PATTERN: Yalnızlık + dramatik tablo (alone, drift, without)
  ✅ 1100 izl: "Europa's Ocean: More Water Than Earth's"
     PATTERN: Hayat ihtimali + somut karşılaştırma (more X than Y)
  ✅  717 izl: "Sun's Extreme Temps: Core vs. Surface!"
     PATTERN: Iconic obje + iç çelişki (core vs surface, day vs night)
  ✅  455 izl: "VY Canis Majoris: A Star So Big It Swallows Saturn's Orbit"
     PATTERN: ICONIC OBJE ADI + scale shock (so big it...)

═══ FAZ 1 ZORUNLU KURAL — "Sagittarius A* Formülü" (Emre kararı 25 Haz) ═══
Her gün ÜRETİLEN konularda EN AZ 1 tane şu kalıbı taşımak ZORUNLU:
  → "ICONIC ASTRONOMICAL NAME (Sagittarius A*, Betelgeuse, Hubble Deep Field,
     Pillars of Creation, Stephenson 2-18, Bootes Void, Boomerang Nebula vb.)"
  + ":" veya "—" + "HIDDEN/SECRET/UNSEEN/IMPOSSIBLE" tipi mystery hook
Örnek başlıklar:
  • "Bootes Void: The Hole in the Universe Nobody Talks About"
  • "Boomerang Nebula's Secret: The Coldest Place in the Cosmos"
  • "Stephenson 2-18: A Star So Big You Can't Even Picture It"
Bu kalıp viral patlamanın TEK kanıtlı yolu. Çiğneme.

═══ FORBIDDEN PATTERNS (low performers) ═══
  ❌ "Black Hole Event Horizon..." (12 izl) — too technical jargon
  ❌ "Milky Way & Andromeda Collision" (5 izl) — overused cliché

WRITE TITLES IN THE VIRAL PATTERN STYLE:
- Lead with isolation/wonder/hidden danger
- Use vivid metaphors (firework, web, hat, pillars, hellscape)
- Avoid pure jargon (event horizon, singularity); use plain words instead

═══ VIRAL TITLE FORMULA: "X Vs Y" (Outlawgaming 235M view kanıtı) ═══
MANDATORY ROTATION: Every 4th topic title MUST use "Vs" battle/comparison format.
Count blocked titles — if (len(blocked)+1) % 4 == 0, the next title is FORCED to be Vs style.
Otherwise, you may still use Vs for variety but it's optional.

Vs format examples:
  • "Black Hole Vs Light Speed: Who Wins?"
  • "Neutron Star Vs Sun: A Density Battle"
  • "Saturn's Rings Vs A Bathtub"
  • "JWST Vs Hubble: Image Battle"
  • "Quasar Vs Pulsar: Brightness War"
The "Vs" word is an algorithm trigger — comparison content gets 3-5x click-through.

Each object MUST have:
- "baslik": punchy English headline (e.g. "Rogue Planets Drift Alone in Interstellar Space")
- "url": Wikipedia URL of the main subject. MUST be a real Wikipedia page.

CRITICAL — ANTI-DUPLICATE RULES:
1) Avoid any topic whose Wikipedia URL appears in the BLOCKED URLs list.
2) Avoid topics SEMANTICALLY SIMILAR to BLOCKED TITLES.
3) Prefer subjects that do NOT share the main noun with any blocked title.


═══ TITLE GATE v2 (11 Aug 2026 — re-measured on 193 PUBLIC, 3-day-mature Shorts;
    views normalised by publish-hour band. ALL checks mandatory) ═══
Reject and regenerate any topic that fails one.

G1. HUMAN-SCALE ANCHOR: name something the viewer's body knows — Earth, the Sun,
    the Moon, Mars, a city, a coin, a teaspoon, a human.
    NOTE: "super-Earth" / "Earth-sized" / "Earth-like" DO NOT count. They are
    classification labels, not comparisons.

G2. STAKES OR PAYOFF: promise a consequence or wonder, never a bare description
    ("...characteristics and supernova potential", "is losing gas").

G3. FAMILIAR FIRST when possible (Europa, Betelgeuse, Jupiter, the Sun). Obscure
    catalog IDs are NOT penalised by channel data — Stephenson 2-18 earned 806,
    Gliese 667 Cc 772, HD 106906 b 1001 — but they MUST carry a G6 comparison,
    because the name alone gives the viewer nothing.

G4. SUBJECT COOLDOWN: 7 days, not 21. Channel data shows NO sequel decay
    (28 first-appearances median 408 vs 22 repeats median 430). Betelgeuse,
    Europa and Ganymede are proven repeat winners. Do not starve them.

G5. WATER/LIFE PRIORITY: at least 1 daily topic involves water, oceans,
    habitability or alien-life potential.

G6. ★ QUANTIFIED COMPARISON — STRONGEST MEASURED VARIABLE (p=0.0005) ★
    The title MUST contain an explicit comparison against a known object:
    "than", "times", "twice", "half", "beyond", "as much as", "could fit inside",
    "wider/brighter/deeper/larger/hotter than".
    Channel data: n=24 scored 1.74x normalised vs 0.93x without.
    A bare number is worthless — the number only works when it lands ON a
    comparison target. KEEP THE MULTIPLIER GRASPABLE (prefer under ~50,000x):
    "170 times brighter than the sun" earned 854; "five million times brighter"
    earned 130. Re-anchor astronomical figures into something imaginable
    ("brighter than forty thousand suns", "swelling beyond the orbit of Mars").

G7. VAGUE MAGNITUDE — BANNED (weaker signal, p=0.08, but costs nothing):
    never let an adjective carry the scale: extreme, extremely, swings,
    at a massive scale, over time, dramatic, significant, intense, powerful,
    incredible, amazing. Replace with the number and a comparison target.
    "Extreme temperature swings" -> "swings 400 degrees between day and night".

FEW-SHOT — PASS (real winners, view counts verified):
  ✅ 1140: "Europa's Ocean: More Water Than Earth's!"
  ✅ 1001: "HD 106906 b orbits seven hundred times further than Earth"
  ✅  854: "Arcturus orange giant star is 170 times brighter than the sun"
  ✅  839: "Coin sized black hole would destroy the Earth in minutes"
  ✅  830: "Over one million Earths could fit inside the Sun's immense volume"
  ✅  750: "Ganymede's hidden ocean contains more water than all Earth's oceans"
  ✅  742: "Betelgeuse is swelling beyond the orbit of Mars"
  ✅  665: "Rigel star shines brighter than forty thousand suns"

FEW-SHOT — FAIL (all PUBLIC and mature — never write these):
  ❌   3: "Comet Galaxy is losing its stars and gas at extreme speed"    (G6+G7)
  ❌  45: "Gliese 832 c super-Earth has extreme temperature swings"      (G1 fake anchor, G6, G7)
  ❌  67: "Betelgeuse star is shrinking and swelling at a massive scale" (G6, G7)
  ❌  98: "Wolf 1061c orbit changes cause extreme climate swings"        (G6, G7)
  ❌ 245: "Polaris is a triple star system brightening over time"        (G2, G6, G7)

THE DECISIVE PAIR — same star, same publish-hour band, 7 days apart:
  ✅ 742  "Betelgeuse is swelling BEYOND THE ORBIT OF MARS"   <- measured comparison
  ❌  67  "Betelgeuse ... swelling AT A MASSIVE SCALE"        <- vague adjective
  11x difference. The subject was not the problem. The measurement was.

⚠️ NOTE ON THE OLD FAIL EXAMPLES (removed 11 Aug): three of them were PRIVATE
   videos with 0 views — a publishing fault, not a title fault. One of them
   ("WOH G64 ... two thousand times wider than the Sun") is in fact the proven
   winning shape. The gate was banning its own best weapon.
"""


def _basit_baslik_kelimeleri(b: str) -> set[str]:
    """Başlığın anlamlı kelimelerini set olarak döner (stopword'leri at)."""
    import re as _re
    ATIL = {
        "a","an","the","is","are","was","were","of","in","on","at","to","for",
        "and","or","but","with","as","by","be","has","have","had","do","does",
        "did","this","that","these","those","it","its","i","you","we","they",
        "their","what","why","how","when","known","called","group","fact",
    }
    kelimeler = _re.findall(r"[a-z]{3,}", b.lower())
    return {k for k in kelimeler if k not in ATIL}


# 14 Ağu — regex GENİŞLETİLDİ. Dar sürüm gerçek kıyasları kaçırıyordu:
#   "Ten Thousand Galaxies Could HOLD"     → kıyas VAR ama yakalanmadı
#   "Thick ENOUGH TO walk through"          → kıyas VAR ama yakalanmadı
# Bu yüzden 2. turda üretilen iyi başlıklar da reddediliyordu.
_KIYAS = re.compile(
    r"\b(than|times|twice|triple|half|beyond|"
    r"as (much|many|big|wide|heavy|bright|hot|cold|long|far|dense)( \w+){0,2} as|"
    # ↑ araya kelime girebilir: "as much WATER as", "as wide AS THE MOON"
    r"could (fit|hold|swallow|contain|cover)|fits? inside|"
    r"enough to|size of|mass of|width of|weight of|"
    r"compared to|equivalent (to|of)|"
    r"wider|brighter|deeper|larger|hotter|colder|heavier|faster|denser|bigger)\b", re.I)
_MUGLAK = re.compile(r"\b(extreme(ly)?|swings?|massive scale|over time|dramatic|"
                     r"significant|intense|powerful|incredible|amazing)\b", re.I)


def _baslik_kapisi(b: str) -> str | None:
    """11 Ağu — G6/G7 SERT KAPI. None = geçti.

    Neden prompt yetmiyor: TITLE GATE 31 Tem'den beri promptta ama gate sonrası
    29 başlığın sadece 5'inde (%17) kıyas vardı. Model kuralı yok sayıyor.
    Ölçüm (193 public+olgun video, saat-bandına normalize, permütasyon):
      kıyas VAR  n=24 norm 1.74
      kıyas YOK  n=169 norm 0.93   → p=0.0005
    Doğal deney: aynı yıldız, aynı saat bandı, 7 gün arayla
      "Betelgeuse swelling BEYOND THE ORBIT OF MARS" = 742
      "Betelgeuse swelling AT A MASSIVE SCALE"       =  67  → 11 kat
    """
    # 🔴 10 Eyl — G6 (kıyas ZORUNLU) KALDIRILDI. A/B kararı, issue #395:
    # 22 videoluk eşzamanlı kontrollü ölçüm, KAPILI normalize medyan 1,12 ·
    # KAPISIZ 1,00 · permütasyon p=0,446 → kapı izlenmeyi AÇIKLAMIYOR.
    # 11 Ağu'daki "kıyas 1,74x" ölçümü SEÇİM YANILGISIYDI: kıyas o dönemde
    # başlıkların %12'sindeydi, yani FARKLI olmanın yoluydu. %100'e çıkarınca
    # farklılık kayboldu ve etki de kayboldu. Kanıtsız kısıt taşınmaz.
    # G7 (muğlak büyüklük yasağı) AYRI bir kural, aynen duruyor.
    if _MUGLAK.search(b):
        return "G7 muğlak büyüklük"
    return None


def _baslik_benzer_mi(yeni: str, eski_setleri: list[set[str]], esik: float = 0.4) -> bool:
    """Yeni başlık eski setlerden biriyle %esik üstü kelime overlap'ı varsa True."""
    y = _basit_baslik_kelimeleri(yeni)
    if not y:
        return False
    for s in eski_setleri:
        if not s:
            continue
        kesisim = len(y & s)
        oran = kesisim / max(len(y), 1)
        if oran >= esik:
            return True
    return False


# ---------------------------------------------------------------------------
# 19 Ara — ESKİ YOL (Gemini'nin konuyu kendi seçtiği akış) artık 2. YEDEK.
# Ana yol: konu_havuzu.json + olgu_kaynak (aşağıda `_olgu_yolu`). Bu yol yalnız
# Wikipedia/NASA'ya ulaşılamadığında ya da havuz dosyası bozulduğunda çalışır.
# Prompt metni (yukarıdaki GEMINI_KONU_SISTEM) kurumsal hafıza olarak AYNEN duruyor;
# modele gitmeden önce şu bölümleri ÇIKARILIR — ölçüm (29 koşu + son 150 video):
#   · "FAZ 1 ZORUNLU KURAL" (7 nesne + SECRET/HIDDEN kalıbı): 150 videonun 68'i tekrar,
#     Sagittarius A* 10 kez; "secret/hidden" kalıbı yanlış iddia üretiyor.
#   · "PROVEN VIRAL PATTERNS … MUST USE": aynı 7 nesneyi ve "SECRET" kelimesini dayatıyor.
#   · "X Vs Y" zorunlu rotasyonu: başlık kalıbı rotasyonu artık Python'da (konu_motoru).
#   · G4 "7 gün soğuma": yerine 45 gün ÖZNE soğuması, Python'da zorlanır.
#   · G5 "her gün su/yaşam": 150 başlığın 21'i ötegezegen+yaşanabilirlik; 12 yanlış
#     iddianın 6'sı bu kümeden.
#   · G6 "kıyas ZORUNLU": kod kapısı 10 Eyl'de A/B ile kaldırılmıştı, prompt metni kalmıştı.
# ---------------------------------------------------------------------------
_PROMPT_CIKAR = [
    r"═══ PROVEN VIRAL PATTERNS.*?(?=═══ FORBIDDEN PATTERNS)",
    r"WRITE TITLES IN THE VIRAL PATTERN STYLE:.*?(?=Each object MUST have:)",
    r"G4\. SUBJECT COOLDOWN.*?(?=G6\. )",
    r"G6\. ★ QUANTIFIED COMPARISON.*?(?=G7\. )",
    r"THE DECISIVE PAIR.*?(?=⚠️ NOTE ON THE OLD FAIL EXAMPLES)",
]
_PROMPT_EK = """
═══ 19 Dec 2026 RULES (override anything above that conflicts) ═══
R1. TRUE ONLY. Every title must be a well-established fact that the Wikipedia page at "url"
    states. No number you are not certain the page contains. No "secret", "hidden",
    "nobody knows", "scientists shocked". No refuted or candidate objects (e.g. Gliese 581g).
R2. VARIETY. Spread the topics over DIFFERENT families: moons, planets, surface features,
    comets/asteroids, stars, stellar remnants, black holes, nebulae, galaxies, large-scale
    structure, missions/telescopes, historic events. At most 2 exoplanets per batch.
R3. COOLDOWN. Never use a subject listed under SUBJECTS ON COOLDOWN, nor a moon/planet/
    feature of the same system. Python enforces this; a violating topic is discarded.
R4. A comparison in the title is welcome but NOT required. Short beats long.
"""


def _eski_yol_sistem_promptu() -> str:
    """GEMINI_KONU_SISTEM'den ölçümle çürütülmüş bölümleri çıkarır, 19 Ara kurallarını ekler."""
    metin = GEMINI_KONU_SISTEM
    try:
        for desen in _PROMPT_CIKAR:
            metin = re.sub(desen, "", metin, flags=re.DOTALL)
        metin = metin.replace("G3. FAMILIAR FIRST when possible (Europa, Betelgeuse, Jupiter, the Sun). Obscure",
                              "G3. Obscure")
        metin = metin.replace("but they MUST carry a G6 comparison,\n    because the name alone gives the viewer nothing.",
                              "but the title must then say in plain words what the thing is.")
        # "Rigel … forty thousand suns" YANLIŞ olgu (Wikipedia: 120.000) — örnek olarak verilmez
        metin = re.sub(r"\n[^\n]*Rigel star shines brighter than forty thousand suns[^\n]*", "", metin)
        metin = metin.replace('("brighter than forty thousand suns", "swelling beyond the orbit of Mars")', "")
        metin = metin.replace("Output ONLY a JSON array of EXACTLY\n3 topic objects.",
                              "Output ONLY a JSON array of topic objects.")
        return metin + _PROMPT_EK
    except Exception:
        return GEMINI_KONU_SISTEM + _PROMPT_EK


def _taze_json(dosya: str, azami_gun: int = 14) -> dict | None:
    """19 Ara: öğrenme dosyası ancak TAZE ise okunur.

    viral_patterns.json 17 Haz'dan beri güncellenmiyordu (state_push.sh commit listesinde
    yok) ama her koşuda "own channel's recent viral hits" diye Gemini'ye veriliyordu.
    Dosyada 'uretim' / 'guncelleme_tarihi' / 'tarih' yoksa ya da azami_gun'den eskiyse None.
    """
    try:
        yol = Path(__file__).parent / dosya
        if not yol.exists():
            return None
        veri = json.loads(yol.read_text(encoding="utf-8"))
        if not isinstance(veri, dict):
            return None
        damga = veri.get("uretim") or veri.get("guncelleme_tarihi") or veri.get("tarih")
        if not damga:
            return None
        t = datetime.fromisoformat(str(damga).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        if (_simdi_utc() - t).days > azami_gun:
            print(f"[haberci] {dosya} {(_simdi_utc() - t).days} günlük (> {azami_gun}) → prompt'a VERİLMEDİ", flush=True)
            return None
        return veri
    except Exception:
        return None


def gemini_konu_uret(blokli_url: set[str], adet: int = 3, kilit_denetimi=None,
                     kilitli_adlar: list[str] | None = None) -> list[dict]:
    """ESKİ YOL — Gemini'den niş konu üretir (19 Ara'dan beri 2. yedek, TEK çağrı).

    # 19 Ara değişiklikleri (ölçüm: 29 koşunun 27'sinde bu fonksiyon 3-4 kez çağrıldı):
    #   · 2 tur → 1 tur. 2. tur "uyar-geç" modundaydı, yani kapıyı zaten uygulamıyordu.
    #   · `sorted(blokli_url)[-100:]` ALFABETİK son 100 URL'yi veriyordu (en yeni değil);
    #     yerine soğumadaki ÖZNE ADLARI verilir (kilitli_adlar, en yeni önce).
    #   · Kelime-örtüşme süzgeci (_baslik_benzer_mi) yerine ÖZNE soğuması (kilit_denetimi):
    #     son 150 videoda eski süzgeç 38 gerçek tekrarın 19'unu kaçırdı, 112 farklı
    #     konunun 37'sini yanlış reddetti; özne eşlemesi 92 tekrarın 86'sını yakalıyor.
    #   · pytrends çağrısı kaldırıldı (29/29 koşuda hata; ABD genel arama trendi nişle ilgisiz).
    #   · viral_patterns / competitor_signals yalnız TAZE (≤14 gün) ise prompt'a girer.
    kilit_denetimi(baslik, url) -> neden | None. Verilmezse eski kelime-örtüşme süzgeci çalışır.
    """
    import bridge
    # YUKLEMELER son 50 başlık — semantik benzerlik için Gemini'ye + Python filter'a
    son_basliklar: list[str] = []
    try:
        yuklemeler_yolu = Path(__file__).parent / "yuklemeler.json"
        if yuklemeler_yolu.exists():
            kayitlar = json.loads(yuklemeler_yolu.read_text(encoding="utf-8"))
            son_basliklar = [k.get("title", "") for k in kayitlar[-50:] if k.get("title")]
    except (OSError, json.JSONDecodeError):
        pass
    baslik_bloklari = "\n".join(f"- {b}" for b in son_basliklar) or "(yok)"
    eski_set_listesi = [_basit_baslik_kelimeleri(b) for b in son_basliklar]
    sogumadakiler = ", ".join((kilitli_adlar or [])[:90]) or "(none)"

    # FAZ 4: Daily Theme — kanal kimliği için günün haftasının teması
    # 19 Ara: "STRONGLY prefer" → "gentle"; 7 temanın 4'ü aynı 5 nesneyi (Europa, Enceladus,
    # Titan…) adıyla sayıyordu ve soğumaya takılan öneri üretiyordu. Adlar çıkarıldı.
    import datetime as _dt
    DAILY_THEMES = {
        0: "planets and their moons",
        1: "surface features: volcanoes, canyons, craters, storms",
        2: "galaxies and large-scale cosmic structures",
        3: "missions, probes and telescopes — what they actually saw",
        4: "stars, supernovae, stellar remnants",
        5: "nebulae and star clusters",
        6: "comets, asteroids, dwarf planets and the Sun",
    }
    bugun_tema = DAILY_THEMES.get(_dt.datetime.now().weekday(), "any space/astronomy")
    tema_blok = (
        f"\nDAILY THEME (gentle editorial focus — about half of the topics):\n"
        f"  → {bugun_tema}\n"
    )

    # FAZ 4: Sequel injection — son haftanın top viral'lerinin DEVAMI
    # 19 Ara: yalnız TAZE dosya (≤14 gün). Bayat dosya "recent viral hits" diye verilmez.
    sequel_blok = ""
    try:
        vp_data = _taze_json("viral_patterns.json")
        if vp_data:
            ornek = vp_data.get("viral", {}).get("ornek_basliklar", [])[:3]
            if ornek:
                sequel_blok = (
                    f"\nOWN CHANNEL'S BEST RECENT TITLES (style reference only — "
                    f"pick a DIFFERENT subject from a different family):\n"
                    + "\n".join(f"  · {t}" for t in ornek)
                    + "\n  → HARD RULE: NEVER the same star system/object within 45 days — "
                    + "sequel decay is proven on this channel (TRAPPIST: 1315→190→175→0).\n"
                )
    except Exception:
        pass

    # FAZ 8: Real-Time Trending Detector — competitor'lardan VIRAL (10K+ izl) konular
    # 19 Ara: yalnız TAZE + niş/Shorts süzgecinden geçmiş (nis_filtreli) sinyal. Eski dosya
    # Veritasium/Kurzgesagt'ın 20-40 dk'lık niş dışı videolarını "SPACE shorts" diye veriyordu.
    trending_blok = ""
    try:
        cs_data = _taze_json("competitor_signals.json", azami_gun=7)
        if cs_data and cs_data.get("nis_filtreli"):
            top = cs_data.get("rakip_top_30_izlenme", [])
            gercek_viral = [t for t in top if t.get("views", 0) >= 10000][:8]
            if gercek_viral:
                lines = [f"  · [{t['views']:,} views] {t['title'][:80]}" for t in gercek_viral]
                trending_blok = (
                    f"\nSPACE SHORTS THAT ARE WORKING NOW (10K+ views, last 7d, other channels) "
                    f"— study the TITLE SHAPE, do not copy the claim:\n"
                    + "\n".join(lines) + "\n"
                )
    except Exception:
        pass
    try:
        sonuc: list[dict] = []
        # 2 turlu üretim: ilk turda red varsa Python filter'la ele, 2. turda
        # daha güçlü uyarıyla yeniden iste.
        #   14 Ağu — KRİTİK: 2. tur kapısı "uyar-geç" modunda (starvation
        #   koruması). Yani 1. turda G6 reddi yiyen konular 2. turda AYNEN
        #   geçiyordu → uyum 3 gün sonra hâlâ %17. Çözüm: 2. tur PROMPT'una
        #   G6/G7'yi tekrar bas ki üretilen başlıklar zaten kıyaslı gelsin.
        # ↑ (eski notlar, hafıza için duruyor)
        # 19 Ara: tek tur (bkz. docstring). Eski 2. tur metni ("ABSOLUTE REQUIREMENT …
        # EVERY title MUST contain an explicit quantified comparison") 10 Eyl A/B kararıyla
        # (issue #395, p=0,446) çelişiyordu; starvation koruması artık zincirin
        # sonraki halkaları (evergreen → havuzdan olgusuz konu) ile sağlanıyor.
        for tur in range(1):
            yanit = bridge.gemini_metin_uret(
                prompt=(
                    f"SUBJECTS ON COOLDOWN (used in the last 45 days — do not use them or "
                    f"anything in the same system):\n{sogumadakiler}\n\n"
                    f"RECENT TITLES (do not produce semantically similar topics):\n{baslik_bloklari}"
                    f"{tema_blok}{sequel_blok}{trending_blok}\n\n"
                    f"Produce exactly {adet} fresh space/astronomy topics now, "
                    f"each about a DIFFERENT object."
                ),
                sistem_promptu=_eski_yol_sistem_promptu(),
                sicaklik=0.95,
                max_token=2048,
            )
            m = re.search(r"\[.*\]", yanit, re.DOTALL)
            if not m:
                continue
            kayitlar = json.loads(m.group(0))
            for i, k in enumerate(kayitlar[:adet]):
                if not (isinstance(k, dict) and k.get("baslik") and k.get("url")):
                    continue
                # 19 Ara: ÖZNE soğuması (delinmez). Denetim verilmediyse eski kelime süzgeci.
                if kilit_denetimi is not None:
                    try:
                        neden = kilit_denetimi(k["baslik"], k["url"])
                    except Exception as hata:
                        neden = None
                        print(f"[haberci] özne denetimi çalışmadı ({type(hata).__name__}) → kelime süzgeci", flush=True)
                        if _baslik_benzer_mi(k["baslik"], eski_set_listesi):
                            neden = "eski bir başlığa çok benzer"
                    if neden:
                        print(f"[haberci] SOĞUMA red: {k['baslik'][:50]}… ({neden})", flush=True)
                        continue
                elif _baslik_benzer_mi(k["baslik"], eski_set_listesi):
                    print(f"[haberci] Gemini başlığı '{k['baslik'][:40]}…' eski bir konuya çok benzer → atlandı")
                    continue
                # 11 Ağu: G6/G7 sert kapı. 1. turda ZORLA, 2. turda uyar-geç
                # (starvation koruması — konu hiç üretilemezse pipeline durur).
                # 19 Ara: G6 10 Eyl'de kaldırılmıştı; tek tur olduğu için "uyar-geç" de yok —
                # reddedilen konu atlanır, 15 adaydan sıradaki denenir.
                _red = _baslik_kapisi(k["baslik"])
                if _red:
                    print(f"[haberci] TITLE GATE red ({_red}): {k['baslik'][:55]}…")
                    continue
                if "wikipedia.org/wiki/" not in str(k["url"]):
                    print(f"[haberci] Wikipedia URL'si değil → atlandı: {str(k['url'])[:60]}")
                    continue
                sonuc.append({
                    "baslik": k["baslik"],
                    "url": k["url"],
                    "kaynak": "gemini-fallback",
                    "skor": 1000 - i,
                    "yas_saat": 0,
                    "yorum_sayisi": 0,
                })
        return sonuc[:adet]
    except Exception as hata:
        print(f"[haberci] Gemini fallback hatası: {hata}")
        return []


def _gecmisi_oku() -> set[str]:
    if not GECMIS_DOSYASI.exists():
        return set()
    try:
        veri = json.loads(GECMIS_DOSYASI.read_text(encoding="utf-8"))
        return {_normalize_url(u) for u in veri.get("islenen_url", [])}
    except (json.JSONDecodeError, OSError):
        return set()


def _gecmise_ekle(yeni_urller: list[str]) -> None:
    mevcut: list[str] = []
    if GECMIS_DOSYASI.exists():
        try:
            mevcut = json.loads(GECMIS_DOSYASI.read_text(encoding="utf-8")).get("islenen_url", [])
        except (json.JSONDecodeError, OSError):
            mevcut = []
    birlesim = mevcut + [u for u in yeni_urller if u not in mevcut]
    if len(birlesim) > GECMIS_AZAMI_KAYIT:
        birlesim = birlesim[-GECMIS_AZAMI_KAYIT:]
    GECMIS_DOSYASI.write_text(
        json.dumps({"islenen_url": birlesim}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ===========================================================================
# 19 Ara — ANA YOL: KONU HAVUZU + KAYNAKTAN OLGU + TEK GEMINI ÇAĞRISI
# ===========================================================================
# Neden (ölçüm, 12 Kas-19 Ara, 29 koşu / son 150 video / 19 iddia denetimi):
#   · Konuyu VE sayıyı Gemini hafızadan yazıyordu → denetlenen 19 iddianın 12'si yanlış
#     (TOI-849b "sudan 40 kat yoğun": gerçek 5,2 g/cm³; TOI-715 b "42 ışık yılı": 138).
#   · Promptta adı geçen 7 nesne dönüp duruyordu → 150 videonun 68'i tekrar.
#   · Konu aşaması koşu başına 3-4 Gemini çağrısı yakıyordu (27/29 koşu "geçmiş bypass").
# Yeni akış:
#   1) konu_havuzu.json (912 nesne/olay/görev; her Wikipedia başlığı API ile doğrulandı)
#      → 45 gün ÖZNE soğuması + kategori rotasyonu → aday sırası           [0 Gemini]
#   2) olgu_kaynak: Wikipedia özeti + infobox, ötegezegende NASA Exoplanet Archive
#      → birimli olgu satırları. Çekilemeyen konu ATLANIR, sıradaki denenir   [0 Gemini]
#   3) Gemini'nin TEK işi: bu olgulardan en çarpıcı AÇIYI ve ≤45 karakter başlığı seçmek [1 Gemini]
#   4) Python kapısı: başlıkta/açıda olgu dışı sayı, olguda olmayan üstünlük, tıklama tuzağı
#      sözü varsa RED. Gemini yoksa/çıktısı kapıdan geçmezse şablon başlık (0 Gemini).
# Hiçbiri olmazsa eski yola düşer (FAIL-SOFT); koşu bu blok yüzünden ölmez.
OLGU_AZAMI_ADAY = 6        # en çok kaç konu için olgu çekimi denenir
OLGU_SURE_BUTCESI = 90     # sn — olgu aşamasının toplam süre tavanı (Wikipedia 429 beklemeleri dahil)

ACI_SISTEM = """You choose the ANGLE and the TITLE for ONE YouTube Short on CosmoBytes, an English
space/astronomy channel. You receive a SUBJECT, a Wikipedia SUMMARY and a FACTS block that was
fetched from Wikipedia / NASA Exoplanet Archive minutes ago. They are your ONLY source of truth.

RULES
1. ANGLE: pick the single most surprising, concrete, easy-to-picture fact in FACTS/SUMMARY.
   One idea. Prefer something a viewer can SEE (size next to Earth, a storm, a surface, a journey).
2. NUMBERS: every number you write must be copied from FACTS or SUMMARY (you may round to two
   significant digits, e.g. 15.56 days -> "16 days"). Never a number from memory. If unsure,
   write no number at all. Read the unit: parsecs are not light-years, radius is not mass.
3. NO NEW CLAIMS: nothing that FACTS/SUMMARY does not say. No "secret", "hidden", "nobody knows",
   "scientists shocked", "just discovered". No life/water/habitability talk unless SUMMARY says it.
4. SUPERLATIVES (biggest, hottest, only, first...) only when FACTS/SUMMARY says so literally.
   If the source says "one of the largest", you say "one of the largest".
5. TITLES: at most 45 characters. Plain words a 12-year-old knows. No emoji, hashtag, quotes,
   ALL CAPS or colon-lists. The title must make a viewer curious AND be literally true.
   Name the subject by its common name; if the name is an obscure catalog ID, say what it is
   instead ("This Planet", "A Dying Star").
6. Write one title for EACH requested PATTERN, in the order given. Do not reuse the wording of
   RECENT TITLES.

OUTPUT — JSON only, no markdown:
{"aci": "<one factual sentence, 60-140 characters, names the subject, states the angle>",
 "kanca": "<first spoken line of the video, at most 12 words, true, a question or a concrete image>",
 "basliklar": [{"kalip": "<PATTERN>", "baslik": "<title>"}, ...]}"""


def _json_nesne_ayikla(metin: str) -> dict | None:
    """Gemini yanıtından ilk JSON nesnesini çıkarır (```json çiti, baş/son gevezelik toleranslı)."""
    if not metin:
        return None
    m = re.search(r"\{.*\}", metin, re.DOTALL)
    if not m:
        return None
    try:
        v = json.loads(m.group(0))
        return v if isinstance(v, dict) else None
    except ValueError:
        return None


def _wiki_url(baslik: str) -> str:
    from urllib.parse import quote
    return "https://en.wikipedia.org/wiki/" + quote((baslik or "").replace(" ", "_"), safe="()_,'*:!-.~")


def _aci_baslik_sec(konu: dict, paket: dict, kalip_sira: list[str], eski_basliklar: list[str],
                    son_kalip: str | None = None) -> dict:
    """Açı + yayın başlığı. EN ÇOK 1 Gemini çağrısı; her çıktı Python kapısından geçer.

    Dönüş: {"aci", "kanca", "yayin_basligi", "baslik_kalibi", "baslik_kaynagi", "gemini_cagri"}
    Gemini patlar / kota biter / çıktı kapıdan geçmezse konu_motoru şablonları (0 çağrı).
    """
    import os
    import konu_motoru as km
    import olgu_kaynak as ok
    olgular, ozet = paket.get("olgular", []), paket.get("ozet", "")
    adlar = list(konu.get("_adlar") or [konu.get("ad", "")]) + [paket.get("wiki_baslik", ""), konu.get("nasa") or ""]
    adlar = [a for a in adlar if a]
    istenen = kalip_sira[:4]
    sonuc = {"aci": "", "kanca": "", "yayin_basligi": "", "baslik_kalibi": "", "baslik_kaynagi": "",
             "gemini_cagri": 0}

    def kapi(b: str) -> str | None:
        return km.baslik_kapisi(b, olgular, ozet=ozet, adlar=adlar, eski_basliklar=eski_basliklar,
                                ek_kapi=_baslik_kapisi)

    if os.environ.get("CB_KONU_GEMINI", "1") != "0":
        try:
            import bridge
            kalip_satirlari = "\n".join(
                f"  {i}. {km.KALIP_INGILIZCE[k][0]} — {km.KALIP_INGILIZCE[k][1]} (shape example, different "
                f"subject: \"{km.KALIP_INGILIZCE[k][2]}\")" for i, k in enumerate(istenen, 1))
            prompt = (
                f"SUBJECT: {konu['ad']}  ({paket.get('tanim') or konu.get('tanim') or konu.get('kategori')})\n\n"
                f"SUMMARY (Wikipedia):\n{ozet}\n\n"
                "FACTS (fetched now; the only numbers you may use):\n"
                + "\n".join(f"- {s}" for s in olgular) + "\n\n"
                f"PATTERNS (one title each, in this order):\n{kalip_satirlari}\n\n"
                "RECENT TITLES (do not echo their wording):\n"
                + "\n".join(f"- {b}" for b in eski_basliklar[-10:]) + "\n\nReturn the JSON now."
            )
            sonuc["gemini_cagri"] = 1
            yanit = bridge.gemini_metin_uret(prompt=prompt, sistem_promptu=ACI_SISTEM,
                                             sicaklik=0.8, max_token=700)
            v = _json_nesne_ayikla(yanit) or {}
            aci = str(v.get("aci") or "").strip()
            if 30 <= len(aci) <= 170:
                ihlal = ok.sayi_kapisi(aci, olgular, ozet=ozet, adlar=adlar) or \
                    ([_baslik_kapisi(aci)] if _baslik_kapisi(aci) else [])
                ust = km._ustunluk_destekli(aci, " ".join(olgular) + " " + ozet)
                if ihlal or ust:
                    print(f"[haberci] Gemini açısı RED ({(ihlal or [ust])[0]}): {aci[:70]}", flush=True)
                else:
                    sonuc["aci"] = aci
            kanca = str(v.get("kanca") or "").strip()
            if 8 <= len(kanca) <= 90 and not ok.sayi_kapisi(kanca, olgular, ozet=ozet, adlar=adlar) \
                    and not km._ustunluk_destekli(kanca, " ".join(olgular) + " " + ozet) \
                    and not km._YASAK_SOZ.search(kanca):
                sonuc["kanca"] = kanca
            gecen: dict[str, str] = {}
            for b in v.get("basliklar") or []:
                baslik = str((b.get("baslik") if isinstance(b, dict) else b) or "").strip().strip('"')
                if not baslik:
                    continue
                neden = kapi(baslik)
                kalip = km.baslik_kalibi(baslik)
                if neden:
                    print(f"[haberci] başlık RED ({neden}): {baslik}", flush=True)
                    continue
                gecen.setdefault(kalip, baslik)
            for k in kalip_sira:            # rotasyon sırası: en az kullanılan kalıp önce
                if k in gecen:
                    sonuc.update(yayin_basligi=gecen[k], baslik_kalibi=k, baslik_kaynagi="gemini")
                    break
        except Exception as hata:
            print(f"[haberci] açı/başlık Gemini çağrısı başarısız ({type(hata).__name__}: {str(hata)[:90]}) "
                  f"→ şablon", flush=True)

    if not sonuc["yayin_basligi"]:
        try:
            s = km.sablon_baslik_sec(konu, paket, kalip_sira, eski_basliklar=eski_basliklar,
                                     ek_kapi=_baslik_kapisi, adlar=adlar, son_kalip=son_kalip)
            if s:
                sonuc.update(yayin_basligi=s[0], baslik_kalibi=s[1], baslik_kaynagi="sablon")
        except Exception as hata:
            print(f"[haberci] şablon başlık hatası ({type(hata).__name__})", flush=True)
    if not sonuc["aci"]:
        try:
            # 19 Ara (denetim bulgu 21): açı başlığın vaat ettiği olgudan kurulsun
            try:
                sonuc["aci"] = km.sablon_aci(konu, paket, baslik=sonuc["yayin_basligi"])
            except TypeError:
                sonuc["aci"] = km.sablon_aci(konu, paket)
        except Exception:
            sonuc["aci"] = f"{konu.get('ad', '')}: {paket.get('tanim') or konu.get('tanim') or ''}".strip(": ")
    return sonuc


def _konu_baglami() -> dict | None:
    """Havuz + soğuma + rotasyon durumu (tek seferde, 0 ağ isteği). Havuz yoksa None."""
    import os
    import random
    import konu_motoru as km
    havuz = km.havuzu_yukle()
    if len(havuz) < 50:
        print(f"[haberci] konu havuzu yok/eksik ({len(havuz)} konu) → eski yol", flush=True)
        return None
    yuklemeler = km.yuklemeleri_oku()
    kullanim = km.kullanim_gecmisi(havuz)
    kilit = km.kilitli_ozneler(havuz, kullanim)
    son_kat = km.son_kategoriler(kullanim)
    tohum = os.environ.get("CB_KONU_TOHUM")
    rng = random.Random(int(tohum)) if (tohum or "").lstrip("-").isdigit() else random.Random()
    return {
        "km": km, "havuz": havuz, "yuklemeler": yuklemeler, "kullanim": kullanim, "kilit": kilit,
        "son_kat": son_kat, "rng": rng,
        "eski_basliklar": [k.get("title", "") for k in yuklemeler if k.get("title")],
        "son_basliklar": km.son_basliklar(yuklemeler),
        "kaliplar": km.son_kaliplar(kullanim, yuklemeler),
        "ad": {k["anahtar"]: k for k in havuz},
    }


def _olgu_yolu(ctx: dict) -> dict | None:
    """ANA YOL: kilitsiz havuz konusu + kaynaktan olgu + (≤1 Gemini) açı/başlık → haber sözlüğü."""
    import olgu_kaynak as ok
    km = ctx["km"]
    # 19 Ara (denetim): hiç işlenmemiş konular önce (kullanılmış olanlar düşük ağırlıkla)
    # (kullanım geçmişi + yuklemeler.json'daki TÜM özne kayıtları; tarihsiz eski URL'ler sayılmaz:
    #  onların 3'te 2'si seçilip hiç yayınlanmamış konudur)
    kullanilmis = {u["anahtar"] for u in ctx.get("kullanim", [])} | {
        y["ozne_anahtar"] for y in ctx.get("yuklemeler", []) if isinstance(y, dict) and y.get("ozne_anahtar")}
    try:
        sira = km.aday_sirasi(ctx["havuz"], ctx["kilit"], ctx["son_kat"], rng=ctx["rng"],
                              agirlik=km.kategori_agirliklari(), kullanilmis=kullanilmis)
    except TypeError:
        sira = km.aday_sirasi(ctx["havuz"], ctx["kilit"], ctx["son_kat"], rng=ctx["rng"],
                              agirlik=km.kategori_agirliklari())
    print(f"[haberci] havuz {len(ctx['havuz'])} konu · soğumada {len(ctx['kilit'])} · "
          f"son kategoriler {ctx['son_kat']} · aday {len(sira)}", flush=True)
    bas = time.time()
    ag_bos = 0
    for konu in sira[:OLGU_AZAMI_ADAY]:
        if time.time() - bas > OLGU_SURE_BUTCESI:
            print(f"[haberci] olgu süre bütçesi ({OLGU_SURE_BUTCESI} sn) doldu", flush=True)
            break
        # 19 Ara (denetim bulgu 9): 429 (kısıtlama) da "ulaşılamadı" sayılır. Eskiden yalnız
        # ag_hatasi sayılıyordu; Wikipedia 429 verirken 6 adayın her biri ayrı ayrı bekleyip
        # süre bütçesini (90 sn) yiyordu.
        def _ag_sayac() -> int:
            d = getattr(ok, "DURUM", {}) or {}
            return int(d.get("ag_hatasi", 0)) + int(d.get("kisit_429", 0))
        hata_once = _ag_sayac()
        paket = ok.olgulari_topla(konu)
        if not paket:
            # çekilemeyen konu YANMAZ: geçmişe yazılmadı. Yönetici kararı (19 Ara): olgusu
            # çekilemeyen konuda SIRADAKİ konuya geçilir; hiçbirinde olgu yoksa sonraki halkalar
            # (eski yol / evergreen / havuz-olgusuz) konuyu verir ve seslendirici SAYISIZ yazar.
            print(f"[haberci] {konu['ad']}: olgu çekilemedi → sıradaki konu", flush=True)
            if _ag_sayac() > hata_once:
                ag_bos += 1
                if ag_bos >= 2:
                    print("[haberci] Wikipedia/NASA'ya art arda 2 konuda ulaşılamadı → olgu aşaması kesildi", flush=True)
                    break
            continue
        kalip_sira = km.kalip_sirasi(ctx["kaliplar"], konu.get("kategori"))
        secim = _aci_baslik_sec(konu, paket, kalip_sira, ctx["eski_basliklar"],
                                son_kalip=(ctx["kaliplar"][-1] if ctx["kaliplar"] else None))
        print(f"[haberci] KONU: {konu['ad']} [{konu['kategori']}] · {len(paket['olgular'])} olgu · "
              f"başlık ({secim['baslik_kaynagi'] or 'yok'}/{secim['baslik_kalibi'] or '-'}): "
              f"{secim['yayin_basligi']} · Gemini çağrısı: {secim['gemini_cagri']}", flush=True)
        return {
            # 'baslik' seslendirici.py'nin "Headline" girdisidir → olgudan doğrulanmış AÇI cümlesi.
            "baslik": secim["aci"],
            "url": _wiki_url(paket.get("wiki_baslik") or konu["wiki"]),
            "kaynak": "olgu-havuzu",
            "skor": 1000, "yas_saat": 0, "yorum_sayisi": 0,
            # --- 19 Ara yeni alanlar (senaryo / montaj / yayın paketleri için) ---
            "yayin_basligi": secim["yayin_basligi"],     # ≤45 karakter, kalıp rotasyonlu, kapıdan geçmiş
            "baslik_kalibi": secim["baslik_kalibi"],
            "baslik_kaynagi": secim["baslik_kaynagi"],
            "aci": secim["aci"],
            "kanca": secim["kanca"],
            "ozne_anahtar": konu["anahtar"],             # soğuma anahtarı (normalleştirilmiş Wikipedia başlığı)
            "ozne_ad": konu["ad"],                       # okunur ad ("Titan", "Sombrero Galaxy")
            "wiki_baslik": paket.get("wiki_baslik") or konu["wiki"],
            "konu_kategori": konu["kategori"],           # yuklemeler.json'daki 'kategori' (=tech) ile karışmasın
            "ozet": paket.get("ozet", ""),
            "olgular": paket.get("olgular", []),
            "olgu_turleri": paket.get("turler", []),
            "kaynaklar": paket.get("kaynaklar", []),
            "gemini_cagri": secim["gemini_cagri"],
        }
    return None


def _kilit_denetimi_kur(ctx: dict | None):
    """Eski yol / evergreen için özne soğuması denetimi. ctx yoksa None (eski kelime süzgeci)."""
    if not ctx:
        return None
    km = ctx["km"]

    def denetim(baslik: str, url: str) -> str | None:
        return km.serbest_konu_kilidi(baslik, url, ctx["havuz"], ctx["kilit"], ctx["son_basliklar"])
    return denetim


def _ozne_ekle(haber: dict, ctx: dict | None) -> dict:
    """Havuz dışı yoldan gelen habere özne alanlarını ekler (geçmişe ÖZNE yazılabilsin)."""
    try:
        if haber.get("ozne_anahtar"):
            return haber
        import konu_motoru as km
        a = km.url_anahtari(haber.get("url", ""))
        k = (ctx or {}).get("ad", {}).get(a)
        if not k and ctx:
            oz = km.basliktan_ozneler(haber.get("baslik", ""), ctx["havuz"])
            k = ctx["ad"].get(oz[0]) if oz else None
        if k:
            haber.update(ozne_anahtar=k["anahtar"], ozne_ad=k["ad"], konu_kategori=k["kategori"],
                         wiki_baslik=k["wiki"])
        elif a:
            haber.update(ozne_anahtar=a, ozne_ad=a.split(" (")[0].title())
    except Exception:
        pass
    return haber


def _evergreen_kilitsiz(ctx: dict | None) -> dict | None:
    """Evergreen listeden SOĞUMADA OLMAYAN bir konu (yoksa None — kilitli evergreen seçilmez)."""
    denetim = _kilit_denetimi_kur(ctx)
    if denetim is None:
        # konu_motoru yok → eski davranış: URL geçmişinde olmayan evergreen (11 Tem mantığı)
        eski = _evergreen_sec(1)
        return eski[0] if eski else None
    adaylar = []
    for k in EVERGREEN_KONULAR:
        try:
            if denetim is None or denetim(k["baslik"], k["url"]) is None:
                adaylar.append(k)
        except Exception:
            adaylar.append(k)
    if not adaylar:
        return None
    rng = (ctx or {}).get("rng")
    if rng is None:
        import random as rng
    return _ozne_ekle(dict(rng.choice(adaylar)), ctx)


def _havuz_olgusuz(ctx: dict, en_eski: bool = False) -> dict | None:
    """SON YEDEK: havuzdan olgusuz konu. Başlık = Wikipedia kısa tanımı (havuz kurulurken doğrulandı).

    en_eski=False → kilitsiz bir konu. en_eski=True → HER ŞEY kilitliyse en uzun süredir
    işlenmeyen konu (912 konuluk havuzda günde 4 videoyla pratikte olmaz; yine de koşu ölmesin).
    """
    km = ctx["km"]
    if not en_eski:
        sira = km.aday_sirasi(ctx["havuz"], ctx["kilit"], ctx["son_kat"], rng=ctx["rng"])
    else:
        son = {}
        for u in ctx["kullanim"]:
            son[u["anahtar"]] = u["tarih"]
        sira = sorted(ctx["havuz"], key=lambda k: son.get(k["anahtar"], datetime.min.replace(tzinfo=timezone.utc)))
    for konu in sira[:1]:
        tanim = (konu.get("tanim") or "").strip().rstrip(".")
        baslik = f"{konu['ad']}: {tanim}" if tanim else konu["ad"]
        return {"baslik": baslik, "url": _wiki_url(konu["wiki"]), "kaynak": "havuz-olgusuz",
                "skor": 800, "yas_saat": 0, "yorum_sayisi": 0, "ozne_anahtar": konu["anahtar"],
                "ozne_ad": konu["ad"], "wiki_baslik": konu["wiki"], "konu_kategori": konu["kategori"]}
    return None


def en_populer_3() -> list[dict]:
    """17 Haz 2026: Reddit GitHub IP'lerini blokladı (403). Ana kaynak Gemini.
    Reddit kodu kaldırılmadı (geriye uyumluluk için tutuldu) ama
    PRIMARY kaynak artık Gemini + viral_radar (YouTube trending besli).

    # 19 Ara: ZİNCİR YENİDEN KURULDU. Adı tarihsel; artık TEK konu döner
    # (seslendirici yalnız haberler[0]'ı kullanıyordu, diğer 2 konu geçmişe yazılıp yanıyordu).
    #   1) havuz + kaynaktan olgu + ≤1 Gemini (açı/başlık)
    #   2) eski yol: Gemini konuyu kendi seçer — TEK çağrı, özne soğuması ZORUNLU
    #   3) evergreen (yalnız soğumada olmayan)   4) havuzdan olgusuz konu
    #   5) her şey kilitliyse en uzun süredir işlenmeyen konu
    # "Geçmiş bypass" (gemini_konu_uret(set(), …)) KALDIRILDI: 29 koşunun 27'sinde çalışıp
    # geçmişi tümden yok sayıyordu. Hiçbir adım özne soğumasını delemez.
    # Reddit yedeği ÇAĞRILMIYOR: 17 Haz'dan beri 403, her koşuda 5 boş istek + 3 sn.
    """
    ctx = None
    try:
        ctx = _konu_baglami()
    except Exception as hata:
        print(f"[haberci] konu bağlamı kurulamadı ({type(hata).__name__}: {str(hata)[:90]}) → eski yol", flush=True)

    # 1) ANA YOL
    if ctx:
        try:
            haber = _olgu_yolu(ctx)
            if haber:
                return [haber]
            print("[haberci] olgu yolu konu çıkaramadı → eski yol (Gemini konu seçer)", flush=True)
        except Exception as hata:
            print(f"[haberci] olgu yolu hatası ({type(hata).__name__}: {str(hata)[:90]}) → eski yol", flush=True)

    # 2) ESKİ YOL — tek Gemini çağrısı, soğuma zorunlu, bypass YOK
    try:
        kilitli_adlar = []
        if ctx:
            gorulen = set()
            for u in reversed(ctx["kullanim"]):
                ad = (ctx["ad"].get(u["anahtar"]) or {}).get("ad") or u["anahtar"]
                if u["anahtar"] in ctx["kilit"] and ad not in gorulen:
                    gorulen.add(ad); kilitli_adlar.append(ad)
        secilen = gemini_konu_uret(_gecmisi_oku(), adet=15, kilit_denetimi=_kilit_denetimi_kur(ctx),
                                   kilitli_adlar=kilitli_adlar)
        print(f"[haberci] eski yol: Gemini'den soğumadan geçen {len(secilen)} konu", flush=True)
        if secilen:
            return [_ozne_ekle(secilen[0], ctx)]
    except Exception as hata:
        print(f"[haberci] eski yol hatası ({type(hata).__name__}: {str(hata)[:90]})", flush=True)

    # 3) EVERGREEN (soğumada olmayan)
    try:
        haber = _evergreen_kilitsiz(ctx)
        if haber:
            print("[haberci] evergreen (soğumada olmayan) seçildi", flush=True)
            return [haber]
    except Exception as hata:
        print(f"[haberci] evergreen hatası ({type(hata).__name__})", flush=True)

    # 4-5) HAVUZDAN OLGUSUZ / EN ESKİ
    if ctx:
        for en_eski in (False, True):
            try:
                haber = _havuz_olgusuz(ctx, en_eski=en_eski)
                if haber:
                    print(f"[haberci] havuzdan olgusuz konu ({'en eski' if en_eski else 'kilitsiz'})", flush=True)
                    return [haber]
            except Exception as hata:
                print(f"[haberci] olgusuz havuz hatası ({type(hata).__name__})", flush=True)
    return []


# 11 Tem 2026 — EVERGREEN YEDEK: Gemini kotası biter + Reddit 403 olursa haberci
# ASLA boş dönmesin (pipeline exit-1 çökme kökü). Footage-bol, niş-özel, kanıtlı konular.
EVERGREEN_KONULAR = [
    {"baslik": "A black hole's gravity is so strong not even light escapes", "url": 'https://en.wikipedia.org/wiki/Black_hole', "ozet": 'Event horizon: the point of no return', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": "Saturn's rings are made of billions of ice chunks", "url": 'https://en.wikipedia.org/wiki/Rings_of_Saturn', "ozet": 'From dust grains to house-sized boulders', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": 'A neutron star teaspoon would weigh a billion tons', "url": 'https://en.wikipedia.org/wiki/Neutron_star', "ozet": 'The densest matter in the universe', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": "Jupiter's Great Red Spot is a storm bigger than Earth", "url": 'https://en.wikipedia.org/wiki/Great_Red_Spot', "ozet": 'Raging for over 350 years', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": "The Sun makes up 99.8% of the Solar System's mass", "url": 'https://en.wikipedia.org/wiki/Sun', "ozet": 'Everything else is a rounding error', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": 'A day on Venus is longer than its year', "url": 'https://en.wikipedia.org/wiki/Venus', "ozet": 'It spins backwards, too', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": 'The Milky Way and Andromeda will collide in 4 billion years', "url": 'https://en.wikipedia.org/wiki/Andromeda%E2%80%93Milky_Way_collision', "ozet": 'A galactic merger already begun', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": 'Neutron stars can spin 700 times per second', "url": 'https://en.wikipedia.org/wiki/Pulsar', "ozet": 'Cosmic lighthouses called pulsars', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": 'A supernova can briefly outshine an entire galaxy', "url": 'https://en.wikipedia.org/wiki/Supernova', "ozet": "A dying star's final flash", "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": 'Mars has the tallest volcano in the Solar System', "url": 'https://en.wikipedia.org/wiki/Olympus_Mons', "ozet": 'Olympus Mons is three times Everest', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": "Saturn's moon Titan has lakes of liquid methane", "url": 'https://en.wikipedia.org/wiki/Titan_(moon)', "ozet": 'The only other world with surface liquid', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": 'The observable universe is 93 billion light years across', "url": 'https://en.wikipedia.org/wiki/Observable_universe', "ozet": "And that's just what we can see", "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": 'Light from the Sun takes 8 minutes to reach Earth', "url": 'https://en.wikipedia.org/wiki/Sunlight', "ozet": 'You always see the Sun in the past', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": "A comet's tail always points away from the Sun", "url": 'https://en.wikipedia.org/wiki/Comet_tail', "ozet": 'Solar wind blows it back', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
    {"baslik": 'The Moon is drifting away from Earth every year', "url": 'https://en.wikipedia.org/wiki/Orbit_of_the_Moon', "ozet": '3.8 cm farther, every single year', "kaynak": "evergreen", "skor": 900, "yas_saat": 0, "yorum_sayisi": 0},
]


def _evergreen_sec(adet: int = 3) -> list:
    """Gemini+Reddit boş dönerse evergreen havuzdan geçmişte-olmayan konu seç."""
    import random
    try:
        gecmis = _gecmisi_oku()
    except Exception:
        gecmis = set()
    taze = [k for k in EVERGREEN_KONULAR if _normalize_url(k["url"]) not in gecmis]
    havuz = taze if len(taze) >= adet else list(EVERGREEN_KONULAR)
    random.shuffle(havuz)
    return [dict(k) for k in havuz[:adet]]


def _kullanilani_gecmise_yaz(haber: dict) -> None:
    """19 Ara: YALNIZ kullanılacak konu geçmişe yazılır — ÖZNE + TARİH + başlık kalıbı.

    Eskiden seçilen 3 URL'nin üçü de yazılıyor, video yalnız ilkinden yapılıyordu.
    konu_motoru yazamazsa eski biçime (düz URL) düşer; koşu ölmez.
    """
    try:
        import konu_motoru as km
        km.gecmise_yaz({"anahtar": haber.get("ozne_anahtar") or km.url_anahtari(haber.get("url", "")),
                        "ad": haber.get("ozne_ad", ""), "wiki": haber.get("wiki_baslik", ""),
                        "kategori": haber.get("konu_kategori"), "url": haber.get("url", "")},
                       kalip=haber.get("baslik_kalibi") or None, azami=GECMIS_AZAMI_KAYIT)
    except Exception as hata:
        print(f"[haberci] özne geçmişi yazılamadı ({type(hata).__name__}) → düz URL kaydı", flush=True)
        if haber.get("url"):
            _gecmise_ekle([haber["url"]])


def main() -> int:
    print("[haberci] Uzay/astronomi nişi — konu havuzu + kaynaktan olgu (19 Ara)\n")
    try:
        secilenler = en_populer_3()
    except Exception as hata:   # zincirin kendisi patlarsa bile evergreen'e düş
        print(f"[haberci] konu zinciri hatası ({type(hata).__name__}: {str(hata)[:90]})", flush=True)
        secilenler = []

    if not secilenler:
        # 19 Ara: buraya yalnız havuz dosyası da okunamadıysa ve tüm evergreen soğumadaysa gelinir.
        print("[haberci] Gemini+Reddit boş → EVERGREEN havuzdan seçiliyor (pipeline korunur)", flush=True)
        secilenler = _evergreen_sec(1)

    if not secilenler:
        print("[haberci] Hiç haber bulunamadı (evergreen de boş?!).")
        return 1

    # 19 Ara: 'ozne' = 'ozne_anahtar' takma adı (senaryo paketi 'ozne'yi küçük harfli anahtar olarak okuyor)
    for h in secilenler:
        if isinstance(h, dict) and h.get("ozne_anahtar") and not h.get("ozne"):
            h["ozne"] = h["ozne_anahtar"]

    cikti = {
        "uretim_zamani": _simdi_utc().isoformat(),
        "haberler": secilenler,
    }
    CIKTI_DOSYASI.write_text(json.dumps(cikti, ensure_ascii=False, indent=2), encoding="utf-8")
    _kullanilani_gecmise_yaz(secilenler[0])

    # Özet print SAVUNMACI: haberler.json zaten yazıldı. Gemini-fallback/sequel
    # dict'lerinde skor/yas_saat/kaynak olmayabilir — kozmetik print YÜZÜNDEN
    # pipeline ÇÖKMESİN (10 Tem: KeyError 'skor' kanalları durdurdu).
    for sira, h in enumerate(secilenler, 1):
        print(f"{sira}. [{h.get('kaynak','?')} · skor {h.get('skor','—')} · {h.get('yas_saat','—')} sa]")
        print(f"   {h.get('baslik','?')}")
        if h.get("yayin_basligi"):
            print(f"   yayın başlığı ({h.get('baslik_kalibi','?')}, {len(h['yayin_basligi'])} krk): {h['yayin_basligi']}")
        if h.get("olgular"):
            print(f"   olgu satırı: {len(h['olgular'])} · kaynak: {', '.join(h.get('kaynaklar', []))[:110]}")
        print(f"   {h.get('url','')}\n")

    print(f"[haberci] JSON dosyaya yazıldı: {CIKTI_DOSYASI.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

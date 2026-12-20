import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

import bridge


PANEL_KOK = Path(__file__).parent
SHORTS_KLASORU = PANEL_KOK / "shorts_ciktilari"
SES_KLASORU = PANEL_KOK / "ses_ciktilari"
CLIENT_SECRET = PANEL_KOK / "client_secret.json"
TOKEN_DOSYASI = PANEL_KOK / "token.json"
YUKLEME_LOGU = PANEL_KOK / "yuklemeler.json"
DENETIM_UYARI_FLAG = PANEL_KOK / ".denetim_uyari"   # workflow şüpheli içerik issue tetikleyici
BASARI_BILDIRIM_FLAG = PANEL_KOK / ".basarili_yayin" # workflow başarılı yayın issue tetikleyici

# 19 Ara — HOOK QC DÜŞÜKSE YÜKLEME YOK (eski davranış: PRIVATE yükle).
# Ölçüm (CosmoBytes): yuklemeler.json 5-19 Ara 57 kayıttan 10'u private (%17,5); 29 Kas'tan
# beri 14 video "Hook zayıf → PRIVATE" yolundan gizli kaldı ve hiçbiri açılmadı. Gizli
# video kimseye gösterilmiyor ama yuklemeler.json'a yazıldığı için slot_kapisi onu günlük
# adede sayıyordu (slot_kapisi._bugunku_sayi gizliliğe bakmaz): 4 ve 18 Ara'da günde
# yalnız 2 public video çıktı. Yeni davranış: eşik altı video YÜKLENMEZ ve
# yuklemeler.json'a YAZILMAZ (slot sayımı o dosyadan — slot_kapisi.py'ye dokunulmadı),
# sonraki tetik yeni konuyla dener (haberci konuyu haber_gecmisi.json'a zaten yazdı).
# Kota koruması: aynı UTC gününde en çok HOOK_RET_GUNLUK_AZAMI ret; sonrasında eski
# davranışa (private yükleme) dönülür ki tetikleyiciler bütün gün boşa senaryo/TTS/montaj
# yakmasın. Sayaç hook_ret.json'da (main.yml "ek durum" adımı commit eder); dosyaya
# YAZILAMAZSA ret yapılmaz, eski davranış uygulanır.
HOOK_ESIK = 5
HOOK_RET_GUNLUK_AZAMI = 2
HOOK_RET_DOSYASI = PANEL_KOK / "hook_ret.json"
HOOK_RET_FLAG = PANEL_KOK / ".hook_ret"               # workflow "video yüklenmedi" issue tetikleyici
YUKLEME_TAMAM_FLAG = PANEL_KOK / ".yukleme_tamam"     # workflow: bu koşuda YouTube'a video çıktı

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",  # comment+caption upload
]
# yt-analytics.readonly scope ayrı bir OAuth flow gerektirir; analytics.py
# kendi token'ını yönetir (token_analytics.json). yukleyici stabil kalır.
YOUTUBE_KATEGORI_NEWS = "25"        # News & Politics
YOUTUBE_KATEGORI_TECH = "28"        # Science & Technology
YOUTUBE_KATEGORI_ANIMALS = "15"     # Pets & Animals (yeni niş varsayılanı)

METADATA_SISTEM_PROMPTU = """You produce YouTube Shorts metadata as STRICT JSON.

LANGUAGE: ALL output (title, description, tags) MUST be in ENGLISH ONLY.
Even if the source news is Turkish or any other language, translate and write
100% English. This channel targets a global English-speaking audience for
maximum reach and ad revenue. Non-English output is forbidden — non-negotiable.

This metadata MUST be SEO-optimized for YouTube search.

Schema:
{
  "title": "60-95 characters. FRONT-LOAD the main keyword in the first 50 chars (critical for search). No emojis, no ALL CAPS. BANNED clickbait words/phrases — never use any of: shocking, secretly, secret, hidden, they don't want you to know, you won't believe, this is why, the truth about, exposed, will blow your mind, insane, crazy. The title must be a calm factual statement of what happened. TITLE SHAPE: vary it. A measured comparison against something familiar (Earth, the Sun, the Moon) is one good shape, but it is NOT required and must not be forced — the channel published the same comparison shape for three weeks and it blurred together in the feed. Pick whichever fits THIS fact best: a measured comparison, a surprising consequence, a concrete scene the viewer can picture, or the strangest specific detail in the script. Keep it a calm factual statement. 🔴 HARD BAN (G7): never use vague magnitude words — extreme, extremely, swings, massive scale, over time, dramatic, significant, intense, powerful, incredible, amazing. Replace them with the number + what it is compared to. GOOD: 'Mira star drags a comet tail three times wider than the Solar System'. BAD: 'Mira star leaves a thirteen light year tail across space' (number, but no comparison target).",
  "description": "200-400 characters TOTAL. Structure:
    - LINE 1 (most important — first 100 chars get strongest SEO weight):
      Start with a CONCRETE FACT statement that contains the main keyword.
      Example: 'Saturn's rings are made mostly of water ice, some pieces sub-millimeter.'
      The keyword MUST appear in the first 80 characters.
      ⚠️ BANNED OPENINGS (AI signal / bot detection risk):
        'Did you know' / 'Ever wonder' / 'Ever wondered' / 'Ever imagine'
        'Do you know' / 'Have you ever' / 'Imagine' / 'Picture this' / 'Meet the'
      Start with a STATEMENT, not a question. Calm factual tone.
    - Lines 2-3: 1-2 short sentences expanding the fact with a concrete number
      or comparison (e.g. '1,000× hotter than the Sun's surface').
    - Last line: 4-6 hashtags. ALWAYS include #Shorts, then 3-5 niche tags
      like #space #astronomy #cosmos #science #universe #didyouknow #shorts
    NO external links. NO 'subscribe' / 'like' / 'follow' calls.",
  "tags": ["8-12 lowercase tags, no '#' prefix, no spaces in single tags. Mix:
            - 3 broad niche tags ('space', 'astronomy', 'cosmos', 'universe', 'science')
            - 5 specific tags about the actual subject ('blackhole', 'galaxy', 'planet')
            - 2 trending ('shorts', 'fyp', 'spacefacts', 'astronomy')"]
}

Rules:
- FACTUAL FIDELITY (highest priority): title + description must be 100%
  faithful to the script. NEVER overstate, never invent, never present a
  rumored/unverified item as confirmed. Do not change outcome/cause/actors.
  A metaphorical script line must be stated literally in the title.
- Title is a FACTUAL hook, not a question, not fake controversy
- Description summarizes the script faithfully (no invented claims, no hype)
- Hashtags in description help YouTube clustering — 4-6 max, last line only
- Tags drive search match — be specific to the actual story
- Output ONLY the JSON object, no prose
"""


def _adim(n, m: str) -> None:
    print(f"\n[yukleyici · adım {n}] {m}", flush=True)


def _alt(m: str) -> None:
    print(f"   ↳ {m}", flush=True)


# ---------------------------------------------------------------------------
# Dosya seçimi
# ---------------------------------------------------------------------------
_DAMGA_RE = re.compile(r"_(\d{8}_\d{6})\.")


def _en_son(klasor: Path, desen: str) -> Path:
    adaylar = sorted(klasor.glob(desen), key=lambda p: p.stat().st_mtime, reverse=True)
    if not adaylar:
        raise FileNotFoundError(f"Bulunamadı: {klasor}/{desen}")
    return adaylar[0]


def _damga(yol: Path) -> str:
    e = _DAMGA_RE.search(yol.name)
    if not e:
        raise RuntimeError(f"Dosya adında zaman damgası yok: {yol.name}")
    return e.group(1)


def en_son_video_ve_senaryo() -> tuple[Path, str]:
    """
    En son MP4 alınır. Senaryo TXT, en son MP3 ile aynı damgadan okunur
    (TXT ↔ MP3 üretimde birlikte yazılır; MP4 sonradan başka bir damgayla
    montajlanmış olabilir).
    """
    mp4 = _en_son(SHORTS_KLASORU, "shorts_*.mp4")
    mp3 = _en_son(SES_KLASORU, "seslendirme_*.mp3")
    damga = _damga(mp3)
    txt = SES_KLASORU / f"senaryo_{damga}.txt"
    if not txt.exists():
        raise FileNotFoundError(f"MP3 ile eşleşen senaryo yok: {txt.name}")
    return mp4, txt.read_text(encoding="utf-8").strip()


# ---------------------------------------------------------------------------
# Metadata üretimi + denetimi
# ---------------------------------------------------------------------------

def _kelime_sinirinda_kes(metin: str, azami: int) -> str:
    """Metni `azami` karaktere KELİME sınırında indirir (sözcük ortasından kesmez,
    '...' eklemez). 19 Ara: eski kod başlığı [:97] + "..." ile kesiyordu — yarım
    sözcük + üç nokta akışta bozuk görünür."""
    metin = re.sub(r"\s+", " ", metin or "").strip()
    if len(metin) <= azami:
        return metin
    kesik = metin[:azami + 1]
    if " " in kesik:
        kesik = kesik[:kesik.rindex(" ")]
    return kesik[:azami].rstrip(" ,;:—–-")


def _metadata_dogrula(veri: dict, yedek_baslik: str = "") -> dict:
    """Metadata alanlarını YouTube gereksinimlerine göre doğrular ve düzeltir."""
    # 19 Ara: alan tipleri sağlamlaştırıldı. Gemini "tags"i bazen düz metin döndürüyor;
    # ", ".join(str) harf harf ayırırdı. Etiketler: liste, '#'siz, ≤30 karakter, en çok
    # 15 adet ve toplam ≤450 karakter (YouTube sınırı 500).
    if not isinstance(veri.get("description"), str):
        veri["description"] = str(veri.get("description") or "")
    _et = veri.get("tags")
    if isinstance(_et, str):
        _et = re.split(r"[,\n]+", _et)
    _temiz, _toplam = [], 0
    for _t in (_et or []):
        _t = re.sub(r"[<>#\"]", "", str(_t)).strip().lower()
        if not _t or len(_t) > 30 or _t in _temiz:
            continue
        if _toplam + len(_t) + 1 > 450 or len(_temiz) >= 15:
            break
        _temiz.append(_t); _toplam += len(_t) + 1
    veri["tags"] = _temiz or list(_METADATA_YEDEK)
    # YouTube API title/description'da < ve > kabul etmiyor (XSS güvenliği).
    # Gemini bazen kaynaktaki HTML tag adlarını (örn '<dl>') başlığa olduğu
    # gibi taşıyor → 'invalidTitle' 400. Tag karakterlerini güvenli formata çevir.
    for alan in ("title", "description"):
        if isinstance(veri.get(alan), str):
            veri[alan] = veri[alan].replace("<", "(").replace(">", ")").strip()
    # Boş title — YouTube reddi; basit fallback (denetim sonrası fark edilirse)
    # 2 Tem: Q/A-şablon sızıntısı — başlık "Q:"/"A:"/"Soru:" önekiyle başlamasın
    # (metadata fallback senaryonun ilk satırını alınca "A: ..." başlık oluyordu)
    if isinstance(veri.get("title"), str):
        veri["title"] = re.sub(
            r'^\s*(?:[QA]|Soru|Cevap|Question|Answer)\s*[:\-\u2013.]\s*',
            "", veri["title"], flags=re.I).strip().strip('"').strip()
    if isinstance(veri.get("title"), str):
        # 19 Ara: satır sonu/çift boşluk + sondaki hashtag kuyruğu başlıktan temizlenir
        veri["title"] = re.sub(r"\s+", " ", veri["title"]).strip()
        veri["title"] = re.sub(r"(?:\s+#\w+)+\s*$", "", veri["title"]).strip()
    if not veri.get("title"):
        # 19 Ara: yedek başlık "Tech News Update" idi (başka kanalın şablonu — uzay
        # kanalında teknoloji haberi başlığı). Artık çağıranın verdiği (özne/senaryo)
        # ya da kanala uygun genel başlık.
        veri["title"] = _kelime_sinirinda_kes(yedek_baslik, 95) or "A Space Fact Worth Knowing"
    if len(veri["title"]) > 100:
        veri["title"] = _kelime_sinirinda_kes(veri["title"], 100)
    if "#Shorts" not in veri["description"]:
        veri["description"] = veri["description"].rstrip() + "\n\n#Shorts"
    # 31 Tem: SHORTS→LONG-FORM KÖPRÜSÜ — günlük ~1K Shorts izleyicisini long-form'a
    # taşıyan tek dağıtım kanalı (long-form korpus analizi: 4 video, 13 izlenme —
    # sorun kalite değil KEŞFEDİLEMEME). long_form_son.json'u long_form_uretici yazar.
    try:
        _lf = json.loads((PANEL_KOK / "long_form_son.json").read_text(encoding="utf-8"))
        if _lf.get("video_id"):
            veri["description"] = (veri["description"].rstrip() +
                f"\n\n🎬 {_lf.get('etiket','Uzun video')}: https://youtu.be/{_lf['video_id']}")
    except Exception:
        pass  # köprü dosyası yoksa sessiz devam
    # 20 Haz: CTA + Playlist sonek (abone toplama + iç trafik)
    cta_sonek = (
        "\n\n━━━━━━━━━━━━━━━━━━━━\n"
        "🌌 Subscribe for daily cosmic facts:\n"
        "https://youtube.com/@cosmobytess?sub_confirmation=1\n\n"
        "🚀 More cosmic deep-dives:\n"
        "• Black Holes & Neutron Stars: https://www.youtube.com/playlist?list=PLRxPs6vwqN3snP-nGLY9s4InczC0DG2rI\n"
        "• Galaxies & Deep Space: https://www.youtube.com/playlist?list=PLRxPs6vwqN3vabuxgl2BQo0hd4O0Mujtq\n"
        "• Planets & Moons: https://www.youtube.com/playlist?list=PLRxPs6vwqN3ugcbOmyrX-9IM_3oi52MAe"
    )
    if "sub_confirmation" not in veri["description"]:
        veri["description"] = veri["description"].rstrip() + cta_sonek
    return veri


_METADATA_YEDEK = ['space', 'astronomy', 'universe', 'cosmos', 'science', 'shorts']


def baslik_kapisi(b: str) -> str | None:
    """G6/G7 kapısı — haberci'deki TEK kaynaktan alınır, kopyalanmaz.

    15 Ağu — KAPININ YERİ YANLIŞTI. 11 Ağu'dan beri kapı yalnızca
    haberci.gemini_konu_uret() içindeki KONU başlığına uygulanıyordu; oysa
    YouTube'a giden başlık burada, senaryodan yeniden üretiliyor. Kanıt
    (run #257, 14 Ağu 22:27Z):
      haberci konusu : "Mira: ... Comet Tail THRICE THE WIDTH OF the Solar System"  → kapı GEÇTİ
      yayınlanan     : "Mira star leaves a thirteen light year tail across space"   → kapı RED
    Yani kapı doğru çalışıyordu ama yayınlanan başlığa hiç değmiyordu.
    """
    try:
        import haberci
        return haberci._baslik_kapisi(b)
    except Exception as _kh:  # haberci import edilemezse kapı yayını engellemesin
        print(f"[yukleyici] G6/G7 kapısı yüklenemedi ({str(_kh)[:70]}) → atlandı", flush=True)
        return None


_KAPI_AZAMI_DENEME = 3


# ---------------------------------------------------------------------------
# 19 Ara — KONU KAYDI (haberler.json[0]) + GEMINI'SİZ METADATA + SAYI KAPISI + ATIF
# ---------------------------------------------------------------------------
def _haber_oku() -> dict:
    """haberler.json'daki ilk haber (bu videonun konusu). Yok/bozuk → {} (eski akış)."""
    try:
        h = json.loads((PANEL_KOK / "haberler.json").read_text(encoding="utf-8"))
        ilk = (h.get("haberler") or [{}])[0]
        return ilk if isinstance(ilk, dict) else {}
    except Exception:
        return {}


def _cumleler(metin: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", metin or "").strip()) if c.strip()]


_SAYI_SOZCUK = re.compile(
    r"\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|"
    r"forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|trillion|"
    r"half|twice|double|triple)\b", re.I)
_CTA_SOZ = re.compile(r"\b(?:subscribe|follow|like|comment|share|tap|click)\b", re.I)


def aciklama_senaryodan(senaryo: str, ozne_ad: str = "", azami: int = 330) -> str:
    """Açıklama gövdesi, Gemini'siz: senaryonun KENDİ cümleleri (aynen, sırası bozulmadan).
    İlk satır özneyi adıyla anan ilk olgu cümlesidir (izleyiciye değer: konu + olgu ilk
    80 karakterde); ardından en çok 2 cümle daha. Atlananlar: sorular, CTA cümleleri,
    "And it gets stranger." gibi ≤6 kelimelik geçiş cümleleri (sayı/özne içermiyorsa).
    Senaryo SENARYO paketinin sayı kapısından geçtiği için buraya yeni olgu GİREMEZ.
    Yeterli cümle yoksa '' (çağıran Gemini yoluna düşer)."""
    ozne_kok = (ozne_ad or "").strip().lower()
    # özne TAM sözcük olarak aranır ("Sun" ≠ "sunlight"; ölçüldü: alt dizgi eşleşmesi
    # açıklamayı senaryonun ortasındaki "That means half the planet…" cümlesinden başlatıyordu)
    _ozne_re = re.compile(r"(?<![A-Za-z0-9])" + re.escape(ozne_kok) + r"(?![A-Za-z0-9])", re.I) if ozne_kok else None
    def _ozne_var(c: str) -> bool:
        return bool(_ozne_re and _ozne_re.search(c))
    adaylar = []
    for c in _cumleler(senaryo):
        if c.endswith("?") or _CTA_SOZ.search(c):
            continue
        kelime = len(c.split())
        if kelime <= 6 and not _SAYI_SOZCUK.search(c) and not _ozne_var(c):
            continue
        adaylar.append(c)
    if not adaylar:
        return ""
    # İlk satır: özneyi anan cümle ilk İKİ aday içindeyse o; değilse senaryonun açılış
    # cümlesi (ortadaki bir cümle "That/This/It…" diye başlar, tek başına anlaşılmaz).
    bas = 0
    for i, c in enumerate(adaylar[:2]):
        if _ozne_var(c):
            bas = i
            break
    ilk = _kelime_sinirinda_kes(adaylar[bas], 200)
    devam, uzunluk = [], len(ilk)
    for c in adaylar[bas + 1:bas + 3]:
        if uzunluk + 1 + len(c) > azami:
            break
        devam.append(c); uzunluk += 1 + len(c)
    govde = ilk + ("\n" + " ".join(devam) if devam else "")
    return govde if len(govde) >= 40 else ""


# konu_havuzu.json kategorileri → (etiketler, açıklama hashtag'i). Yalnız kategorinin
# TAMAMI için doğru olan genel etiketler (ör. 'kucuk_cisim' cüce gezegen de kuyrukluyıldız
# da olabilir → "asteroid" yazılmaz). Bilinmeyen kategori → yalnız genel etiketler.
_KATEGORI_ETIKET = {
    "gezegen":     (["planets", "solarsystem"], "#planets"),
    "uydu":        (["moons", "solarsystem"], "#moons"),
    "kucuk_cisim": (["solarsystem", "planetaryscience"], "#solarsystem"),
    "olusum":      (["solarsystem", "planetaryscience"], "#solarsystem"),
    "yildiz":      (["stars", "astrophysics"], "#stars"),
    "kalinti":     (["stars", "astrophysics"], "#astrophysics"),
    "kara_delik":  (["blackhole", "blackholes"], "#blackhole"),
    "bulutsu":     (["nebula", "deepspace"], "#nebula"),
    "kume":        (["starcluster", "deepspace"], "#deepspace"),
    "galaksi":     (["galaxy", "galaxies"], "#galaxy"),
    "buyuk_yapi":  (["cosmology", "deepspace"], "#cosmology"),
    "otegezegen":  (["exoplanet", "exoplanets"], "#exoplanets"),
    "kavram":      (["astrophysics", "physics"], "#astrophysics"),
    "gorev":       (["spacemission", "spaceexploration"], "#spaceexploration"),
    "olay":        (["astrophysics", "spacehistory"], "#astrophysics"),
}


def _kaynak_satiri(haber: dict) -> str:
    """'Source: Wikipedia — "Oberon (moon)"' — olgunun GERÇEKTEN çekildiği kaynak.
    Yalnız konu paketinin kaynaktan doldurduğu kayıtlarda (kaynak='olgu-havuzu');
    modelin yazdığı konularda (gemini-fallback) kaynak satırı YAZILMAZ (uydurma atıf olur).
    Bağlantı yazılmaz (Shorts açıklamasında dış bağlantı tıklanmıyor), ad yazılır."""
    try:
        if haber.get("kaynak") != "olgu-havuzu":
            return ""
        adlar = []
        for u in (haber.get("kaynaklar") or [haber.get("url") or ""]):
            m = re.match(r"https?://([^/]+)/", str(u) + "/")
            if not m:
                continue
            alan = m.group(1).lower()
            ad = ("Wikipedia" if alan.endswith("wikipedia.org") else
                  "NASA" if alan.endswith("nasa.gov") else
                  "ESA" if alan.endswith("esa.int") else alan)
            if ad not in adlar:
                adlar.append(ad)
        if not adlar:
            return ""
        wiki = re.sub(r'[<>"]', "", str(haber.get("wiki_baslik") or "")).strip()
        ilk = adlar[0] + (f' — "{wiki}"' if adlar[0] == "Wikipedia" and wiki else "")
        return ("Source: " if len(adlar) == 1 else "Sources: ") + ", ".join([ilk] + adlar[1:3])
    except Exception:
        return ""


def sayi_ihlalleri(metin: str, haber: dict) -> list:
    """Metindeki sayıların konu kaydındaki olgu bloğunda karşılığı var mı? [] = geçti.
    0 Gemini çağrısı (hook_predictor.sayi_kapisi — SENARYO paketinin kapısı, senaryoya da
    aynısı uygulanıyor). Olgu bloğu yoksa / modül yüklenemezse [] (kapı çalışmaz, engellemez)."""
    try:
        import hook_predictor as _hp
        olgular = _hp.olgu_satirlari(haber or {})
        if not olgular:
            return []
        return list(_hp.sayi_kapisi(metin or "", olgular, str((haber or {}).get("ozne_ad") or "")) or [])
    except Exception as _h:
        print(f"[yukleyici] sayı kapısı çalışmadı ({str(_h)[:70]}) → atlandı", flush=True)
        return []


def hazir_baslik(haber: dict) -> str:
    """KONU paketinin ürettiği yayın başlığı (haberler.json[0].yayin_basligi: ≤45 karakter,
    kalıp rotasyonlu, sayı/üstünlük kapısından geçmiş). Kullanılabilirse döner, yoksa ''.
    19 Ara ÖNCESİ: başlık burada senaryodan 60-95 karakter olarak YENİDEN üretiliyordu;
    haberci'nin kalıp rotasyonu canlıya hiç yansımıyordu (son 3 haftada başlıkların
    çoğu aynı kıyas kalıbındaydı). Son denetim: sayı kapısı (0 API çağrısı)."""
    try:
        b = re.sub(r"\s+", " ", str((haber or {}).get("yayin_basligi") or "")).strip()
        b = b.replace("<", "(").replace(">", ")")
        if not (8 <= len(b) <= 100):
            return ""
        ihlal = sayi_ihlalleri(b, haber)
        if ihlal:
            print(f"[yukleyici] haberci başlığı sayı kapısından geçmedi ({str(ihlal[0])[:80]}) "
                  f"→ kullanılmadı: {b}", flush=True)
            return ""
        return b
    except Exception:
        return ""


def ozne_etiketleri(ozne: str) -> list[str]:
    """Özne adından YouTube etiketleri: boşluklu biçim + bitişik biçim.
    # 19 Ara (denetim): eski kod harf/rakam dışını silip tek etiket üretiyordu; iyelik eki
    # etikete yapışıyordu (ölçüm: "Uranus's Rings" → 'uranussrings'). Artık iyelik eki
    # atılır, tire/boşluk korunarak aranabilir biçim ('uranus rings') ve bitişik biçim
    # ('uranusrings') birlikte verilir. YouTube etiketlerinde boşluk serbesttir."""
    try:
        t = str(ozne or "").lower().replace("−", "-").replace("–", "-").replace("—", "-")
        t = re.sub(r"[’'`]s\b", "", t)
        bosluklu = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\- ]", " ", t)).strip(" -")
        bitisik = re.sub(r"[^a-z0-9]", "", bosluklu)
        cikti = []
        for e in (bosluklu, bitisik):
            if 3 <= len(e) <= 30 and e not in cikti:
                cikti.append(e)
        return cikti
    except Exception:
        return []


def ozneli_baslik(senaryo: str, ozne_ad: str) -> tuple[str, str]:
    """Haberci başlığı YOKKEN kullanılan yedek başlık → (başlık, kaynak etiketi).
    # 19 Ara (denetim): yedek başlık senaryonun ilk cümlesiydi; açılış cümlesi kural gereği
    # kısa ve çoğu zaman ÖZNESİZ. Ölçüm (gerçek senaryo, Gemini 429, yayin_basligi boş):
    # başlık 'One side of this planet suffers eternal day' — 'Gliese 581g' adı yok, aramada
    # bulunamaz. Artık özne adı ilk cümlede geçmiyorsa başa eklenir: 'Gliese 581g: One side
    # of this planet suffers eternal day'. İlk cümle senaryonun sayı kapısından geçmiş
    # metnidir; yeni olgu girmez. 95 karakterde kelime sınırında kesilir."""
    ozne = re.sub(r"\s+", " ", str(ozne_ad or "")).strip()
    ilk = (_cumleler(senaryo) or [""])[0].rstrip(".!").strip()
    if not ozne:
        return _kelime_sinirinda_kes(ilk, 95), "senaryo-ilk-cumle"
    if re.search(r"(?<![A-Za-z0-9])" + re.escape(ozne) + r"(?![A-Za-z0-9])", ilk, re.I):
        return _kelime_sinirinda_kes(ilk, 95), "senaryo-ilk-cumle"
    if not ilk:
        return _kelime_sinirinda_kes(ozne, 95), "ozne"
    return _kelime_sinirinda_kes(f"{ozne}: {ilk}", 95), "ozne+ilk-cumle"


def gemini_siz_metadata(senaryo: str, haber: dict, baslik: str) -> dict | None:
    """Başlık (haberci) + açıklama (senaryonun kendi cümleleri) + etiketler (kategori +
    özne) — 0 Gemini çağrısı. 19 Ara GEREKÇE: ücretsiz kota günün 3-4. videosunda bitiyor
    (ölçüm: CB koşularının %46'sında tüm anahtarlar doldu); metadata çağrısı video başına
    1 istekti ve ürettiği açıklama senaryoda OLMAYAN sayı taşıyabiliyordu. Senaryo zaten
    sayı kapısından geçmiş metin; açıklama ondan alınınca hem kota hem doğruluk kazanılır.
    Kurulamazsa None → çağıran eski Gemini yoluna düşer (fail-soft)."""
    try:
        if not baslik:
            return None
        ozne = str(haber.get("ozne_ad") or "").strip()
        govde = aciklama_senaryodan(senaryo, ozne)
        if not govde:
            return None
        ihlal = sayi_ihlalleri(govde, haber)
        if ihlal:
            # senaryo kapıdan geçtiyse buraya düşülmez; düşülürse ihlalli cümleler atılır
            govde = aciklamadan_ihlalli_cumleleri_at(govde, haber)
            if len(govde) < 40:
                return None
        kat_etiket, kat_hashtag = _KATEGORI_ETIKET.get(str(haber.get("konu_kategori") or ""), ([], ""))
        etiketler = ["space", "astronomy", "universe"]
        etiketler += ozne_etiketleri(ozne)   # 19 Ara (denetim): iyelik eki/tire düzeltmesi
        etiketler += kat_etiket + ["cosmos", "science", "spacefacts", "shorts"]
        hashtagler = ["#Shorts", "#space", "#astronomy"] + ([kat_hashtag] if kat_hashtag else []) + ["#science"]
        kaynak = _kaynak_satiri(haber)
        aciklama = govde + ("\n\n" + kaynak if kaynak else "") + "\n\n" + " ".join(hashtagler)
        veri = _metadata_dogrula({"title": baslik, "description": aciklama,
                                  "tags": list(dict.fromkeys(etiketler))}, yedek_baslik=ozne)
        veri["_metadata_yolu"] = "gemini-siz"
        return veri
    except Exception as _h:
        print(f"[yukleyici] Gemini'siz metadata kurulamadı ({str(_h)[:80]}) → Gemini yolu", flush=True)
        return None


def aciklamadan_ihlalli_cumleleri_at(aciklama: str, haber: dict) -> str:
    """Açıklamanın hashtag satırından ÖNCEKİ gövdesinde, olgu bloğunda karşılığı olmayan
    sayı taşıyan cümleleri atar (0 API). Olgu bloğu yoksa metin aynen döner."""
    try:
        if not sayi_ihlalleri(aciklama, haber):
            return aciklama
        satirlar = aciklama.split("\n")
        yeni = []
        for satir in satirlar:
            if satir.strip().startswith("#") or not satir.strip():
                yeni.append(satir)
                continue
            kalan = [c for c in _cumleler(satir) if not sayi_ihlalleri(c, haber)]
            atilan = len(_cumleler(satir)) - len(kalan)
            if atilan:
                print(f"[yukleyici] sayı kapısı açıklamadan {atilan} cümle çıkardı", flush=True)
            if kalan:
                yeni.append(" ".join(kalan))
        return re.sub(r"\n{3,}", "\n\n", "\n".join(yeni)).strip()
    except Exception:
        return aciklama


def atif_ekle(veri: dict, mp4: Path) -> str:
    """MONTAJ paketinin yazdığı shorts_ciktilari/kaynak_atif_<damga>.json'daki hazır atıf
    satırını açıklamanın EN SONUNA ekler (ilk satırlar izleyiciye kalsın).
    ESA/ESO/Wikimedia CC BY malzemede atıf LİSANS ŞARTIDIR; satır AYNEN yazılır, kırpılmaz.
    Yer kalmazsa abone/çalma listesi bloğu atılır, atıf atılmaz. Dosya yoksa (eski montaj /
    acil durum akışı) hiçbir şey yapılmaz. Dönüş: eklenen metin ('' = eklenmedi)."""
    try:
        yol = SHORTS_KLASORU / f"kaynak_atif_{_damga(mp4)}.json"
        if not yol.exists():
            return ""
        kayit = json.loads(yol.read_text(encoding="utf-8"))
        parcalar = []
        for alan in ("aciklama_satiri", "muzik_satiri"):
            satir = re.sub(r"\s+", " ", str(kayit.get(alan) or "")).strip()
            satir = satir.replace("<", "(").replace(">", ")")
            if satir:
                parcalar.append(satir)
        ek = "\n".join(parcalar)
        if not ek:
            return ""
        if ek in veri["description"]:
            # 19 Ara (denetim): atıf zaten açıklamadaysa bu "eklenemedi" DEĞİL; eskiden ''
            # dönüyordu → çağıran "ATIF EKLENEMEDİ" sanıp videoyu gizliye çekebilirdi.
            return ek
        yeni = veri["description"].rstrip() + "\n\n" + ek
        if len(yeni) > 4900 and "━━━━━━━━" in veri["description"]:
            # YouTube açıklama sınırı 5000: zorunlu atıf, isteğe bağlı CTA bloğundan önce gelir
            yeni = veri["description"].split("\n\n━━━━━━━━")[0].rstrip() + "\n\n" + ek
        if len(yeni) > 4900:
            # 19 Ara (denetim): eskiden burada '' dönülüyor, CC BY malzemeli video ATIFSIZ
            # yükleniyordu (ölçüm: 4700 karakterlik, CTA bloğu olmayan açıklama → eklenmedi,
            # uyarı yok). Atıf lisans şartı: açıklamanın GÖVDESİ kelime sınırında kırpılır,
            # atıf aynen eklenir.
            yer = 4900 - len(ek) - 2
            if yer < 0:
                print("[yukleyici] ⚠️ kaynak atfı 4900 karakterden uzun — EKLENEMEDİ", flush=True)
                return ""
            taban = veri["description"].split("\n\n━━━━━━━━")[0].rstrip()[:yer]
            _son = max(taban.rfind(" "), taban.rfind("\n"))
            if _son > yer // 2:
                taban = taban[:_son]
            yeni = (taban.rstrip() + "\n\n" + ek) if taban.strip() else ek
            print(f"[yukleyici] açıklama gövdesi atfa yer açmak için kırpıldı (→ {len(yeni)} karakter)", flush=True)
        veri["description"] = yeni
        return ek
    except Exception as _h:
        print(f"[yukleyici] kaynak atfı eklenemedi ({str(_h)[:80]})", flush=True)
        return ""


def atif_bilgisi(mp4: Path) -> dict:
    """kaynak_atif_<damga>.json'dan kayda geçecek özet (0 API). Hata/dosya yok → {}.
    # 19 Ara (denetim): montaj vision kotası yokken "denetimsiz" kipte çalışıyor, hook QC de
    # ölçülemeyince video HİÇBİR görsel denetimden geçmeden yayınlanıyor ve kayıtta bunu
    # ayıran alan yoktu. Yönetici kararı: kota yokken video REDDEDİLMEZ; ama kayıt dürüst
    # olsun. Montaj atıf dosyasına 'gorsel_denetim' yazarsa aynen alınır (şu an YAZMIYOR —
    # alan o zamana dek None kalır); zorunlu atıflı klip sayısı da buradan."""
    try:
        yol = SHORTS_KLASORU / f"kaynak_atif_{_damga(mp4)}.json"
        if not yol.exists():
            return {"atif_dosyasi": False}
        k = json.loads(yol.read_text(encoding="utf-8"))
        klipler = [x for x in (k.get("klipler") or []) if isinstance(x, dict)]
        return {
            "atif_dosyasi": True,
            "gorsel_denetim": k.get("gorsel_denetim"),
            "klip_sayisi": len(klipler),
            "atif_zorunlu_klip": sum(1 for x in klipler if x.get("atif_zorunlu")),
            "klip_kaynaklari": sorted({str(x.get("kaynak") or "") for x in klipler if x.get("kaynak")}),
        }
    except Exception:
        return {}


def senaryo_iskeleti(senaryo: str) -> str | None:
    """Bu senaryonun anlatı iskeleti (senaryo_durum.json son kayıtlarından, 0 API).
    # 19 Ara (denetim): iskelet yalnız senaryo_durum.json'da, video kimliği olmadan
    # duruyordu → haftalık rapor "hangi iskelet tuttu" sorusunu yanıtlayamıyordu. Kayıt,
    # cümleleri bu senaryoyla ÖRTÜŞEN son senaryo kaydından alınır (yanlış koşunun
    # iskeleti yazılmasın); bulunamazsa None."""
    try:
        d = json.loads((PANEL_KOK / "senaryo_durum.json").read_text(encoding="utf-8"))
        duz = re.sub(r"\s+", " ", senaryo or "")
        for k in reversed([x for x in (d.get("senaryolar") or []) if isinstance(x, dict)][-3:]):
            cum = [re.sub(r"\s+", " ", str(c)).strip() for c in (k.get("cumleler") or []) if str(c).strip()]
            if cum and sum(1 for c in cum if c in duz) >= max(1, len(cum) // 2):
                return str(k.get("iskelet") or "") or None
        return None
    except Exception:
        return None


def metadata_uret(senaryo: str, haber: dict | None = None) -> dict:
    # 19 Ara: önce Gemini'siz yol. KONU paketi başlığı verdiyse (yayin_basligi) başlık odur;
    # açıklama senaryonun kendi cümlelerinden, etiketler kategori + özneden kurulur.
    # Başlık yoksa / kurulamazsa aşağıdaki eski Gemini yolu AYNEN çalışır.
    haber = haber or {}
    _hazir = hazir_baslik(haber)
    if _hazir:
        _det = gemini_siz_metadata(senaryo, haber, _hazir)
        if _det:
            _det["_baslik_kaynagi"] = "haberci"
            _det["_kiyas_kapisi"] = "OLCULMEDI"
            return _det
    _yedek_baslik = str(haber.get("ozne_ad") or "")
    try:
        veri = None
        _son_red = None
        for _deneme in range(1):
            _ek = ""
            if _son_red:
                _ek = (
                    f"\n\n🔴 YOUR PREVIOUS TITLE WAS REJECTED ({_son_red}). "
                    "Rewrite the title so it contains an explicit MEASURED COMPARISON "
                    "against something the viewer already knows (Earth, the Sun, the Moon, "
                    "the Solar System, the Milky Way) — e.g. 'three times wider than the "
                    "Solar System', 'could hold one billion Suns', 'brighter than a million "
                    "Suns'. A number alone is NOT a comparison. Stay 100% faithful to the "
                    "script — if the script has no comparison, derive one only from numbers "
                    "the script itself states. Do NOT use vague magnitude words."
                )
            yanit = bridge.gemini_metin_uret(
                prompt=f"Script:\n{senaryo}{_ek}",
                sistem_promptu=METADATA_SISTEM_PROMPTU,
                sicaklik=0.6 if _deneme == 0 else 0.85,
                max_token=2048,
            )
            eslesme = re.search(r"\{.*\}", yanit, re.DOTALL)
            if not eslesme:
                raise RuntimeError(f"Metadata JSON çıkmadı:\n{yanit}")
            aday = json.loads(eslesme.group(0))
            aday.setdefault("title", "")
            aday.setdefault("description", "")
            aday.setdefault("tags", [])
            aday["_metadata_yolu"] = "gemini"
            aday["_baslik_kaynagi"] = "gemini"
            if _hazir:
                # 19 Ara: açıklama Gemini'den geldi ama başlık haberci'nin (kalıp rotasyonu)
                aday["title"] = _hazir
                aday["_baslik_kaynagi"] = "haberci"
            elif sayi_ihlalleri(str(aday.get("title") or ""), haber):
                # 19 Ara: Gemini başlığındaki sayı olgu bloğunda yok ("Three Times Taller
                # Than Everest", "Ten Thousand Times Brighter" vakaları) → senaryonun ilk
                # cümlesi (sayı kapısından geçmiş metin) başlık olur.
                # 19 Ara (denetim): ilk cümle tek başına ÖZNESİZ kalıyordu → ozneli_baslik.
                print(f"[yukleyici] Gemini başlığı sayı kapısından geçmedi → özne + senaryonun "
                      f"ilk cümlesi kullanıldı: {aday['title'][:70]}", flush=True)
                aday["title"], aday["_baslik_kaynagi"] = ozneli_baslik(senaryo, _yedek_baslik)
            aday["description"] = aciklamadan_ihlalli_cumleleri_at(str(aday.get("description") or ""), haber)
            aday = _metadata_dogrula(aday, yedek_baslik=_yedek_baslik)
            if aday.get("_baslik_kaynagi") == "haberci":
                aday["_kiyas_kapisi"] = "OLCULMEDI"   # G6/G7 kapısı haberci başlığına uygulanmaz
                return aday
            _red = baslik_kapisi(aday["title"])
            if _red is None:
                if _deneme:
                    print(f"[yukleyici] ✅ G6/G7 kapısı {_deneme + 1}. denemede geçildi", flush=True)
                aday["_kiyas_kapisi"] = "GECTI"
                return aday
            print(f"[yukleyici] TITLE GATE red ({_red}) deneme {_deneme + 1}/"
                  f"{_KAPI_AZAMI_DENEME}: {aday['title'][:60]}…", flush=True)
            _son_red = _red
            veri = aday
        # Starvation koruması: video zaten render edildi, yayını iptal etmiyoruz.
        # Son adayı yayınla ama kapı sonucunu logla — 25 Ağu ölçümünde ayrışsın.
        print(f"[yukleyici] ⚠️ G6/G7 kapısı {_KAPI_AZAMI_DENEME} denemede geçilemedi "
              f"({_son_red}) — son aday yayınlanıyor", flush=True)
        veri["_kiyas_kapisi"] = f"RED:{_son_red}"
        return veri
    except Exception as _h:
        print(f"[yukleyici] metadata Gemini düştü ({str(_h)[:90]}) → senaryodan basit metadata", flush=True)
        # 19 Ara: yedek metadata sözcük ortasından kesiyordu ([:90] / [:400]) ve yedek
        # başlık "Did You Know?" idi (istemde YASAK açılış). Artık: başlık = haberci
        # başlığı, yoksa senaryonun ilk cümlesi (kelime sınırında); açıklama = senaryonun
        # olgu cümleleri (aciklama_senaryodan), o da kurulamazsa tam cümle sınırında kesim.
        _cum = _cumleler(senaryo)
        # 19 Ara (denetim): haberci başlığı yokken yedek başlık özneyi taşır (ozneli_baslik)
        # ve önce Gemini'siz yol denenir ki özne etiketi, kategori etiketi/hashtag ve
        # Source satırı kota yokken de gelsin (ölçüm: eski yedekte etiketler yalnız 6
        # genel sözcük, hashtag yalnız #Shorts, kaynak satırı yoktu). Kota normal çalışma
        # koşulu; bu yol istisna değil. Kurulamazsa aşağıdaki eski yedek aynen çalışır.
        _ozb, _ozk = ("", "")
        if not _hazir:
            _ozb, _ozk = ozneli_baslik(senaryo, _yedek_baslik)
            _gs = gemini_siz_metadata(senaryo, haber, _ozb) if _ozb else None
            if _gs:
                _gs["_metadata_yolu"] = "yedek"
                _gs["_baslik_kaynagi"] = _ozk
                _yr = baslik_kapisi(_gs["title"])
                _gs["_kiyas_kapisi"] = "GECTI" if _yr is None else f"RED:{_yr} (yedek metadata)"
                return _gs
        _ilk = _hazir or _ozb or _kelime_sinirinda_kes((_cum or [""])[0].rstrip(".!"), 95) or _yedek_baslik
        _govde = aciklama_senaryodan(senaryo, _yedek_baslik)
        if not _govde:
            _govde, _n = "", 0
            for _c in _cum:
                if _n + len(_c) + 1 > 400:
                    break
                _govde += (" " if _govde else "") + _c; _n += len(_c) + 1
        _yedek = _metadata_dogrula({"title": _ilk, "description": _govde, "tags": list(_METADATA_YEDEK)},
                                   yedek_baslik=_yedek_baslik)
        _yedek["_metadata_yolu"] = "yedek"
        _yedek["_baslik_kaynagi"] = "haberci" if _hazir else (_ozk or "senaryo-ilk-cumle")
        if _hazir:
            _yedek["_kiyas_kapisi"] = "OLCULMEDI"
            return _yedek
        _yr = baslik_kapisi(_yedek["title"])
        _yedek["_kiyas_kapisi"] = "GECTI" if _yr is None else f"RED:{_yr} (yedek metadata)"
        return _yedek


def metadatayi_denetlet(veri: dict, senaryo: str) -> dict:
    metin_paketi = (
        f"TITLE: {veri['title']}\n\n"
        f"DESCRIPTION:\n{veri['description']}\n\n"
        f"TAGS: {', '.join(veri['tags'])}"
    )
    baglam = (
        "Bu bir YouTube Shorts metadata paketi (başlık + açıklama + etiketler). "
        "Senaryoya sadık, dürüst ve ilgi çekici olmalı. Clickbait, abartı, "
        "yanıltıcı vaatler kabul edilmez.\n\n"
        f"Senaryo:\n{senaryo}"
    )
    try:
        rapor = bridge.metin_onay_iste(metin_paketi, baglam=baglam)
    except Exception as _mh:  # 3 Tem: Gemini kota (429) → opsiyonel revizeyi atla, çökme
        print(f"   ↳ Metin denetimi atlandı (Gemini kota/hata: {str(_mh)[:70]})", flush=True)
        return veri
    print(f"   ↳ Metin denetimi → {rapor['karar']}: {rapor['ozet']}")
    if rapor["karar"] != "REVIZE":
        return veri

    yeni = rapor.get("revize_metin", "")

    # Gemini bazen revize_metin alanını dict (yapılandırılmış) olarak döndürüyor.
    # Bu durumda doğrudan title/description/tags alanlarını çekmeyi dene;
    # değilse JSON'a serialize edip regex parser'a düş.
    if isinstance(yeni, dict):
        if any(k in yeni for k in ("title", "description", "tags")):
            if yeni.get("title"):
                veri["title"] = str(yeni["title"]).strip()
            if yeni.get("description"):
                veri["description"] = str(yeni["description"]).strip()
            tags = yeni.get("tags")
            if isinstance(tags, list) and tags:
                veri["tags"] = [str(t).strip() for t in tags if str(t).strip()]
            return _metadata_dogrula(veri)
        yeni = json.dumps(yeni, ensure_ascii=False)
    elif not isinstance(yeni, str):
        yeni = str(yeni)

    # Daha sağlam, bağımsız regex'ler kullanın
    # Başlık: TITLE: ile başlayan ve bir sonraki satıra veya dizenin sonuna kadar olan her şeyi arayın
    yt_match = re.search(r"TITLE:\s*(.+?)(?:\n|$)", yeni)
    if yt_match:
        veri["title"] = yt_match.group(1).strip()

    # Açıklama: DESCRIPTION: ile başlayan ve TAGS: veya dizenin sonuna kadar olan her şeyi arayın
    # Yeni satırları eşleştirmek için re.DOTALL kullanın
    yd_match = re.search(r"DESCRIPTION:\s*(.*?)(?=\n\nTAGS:|$)", yeni, re.DOTALL)
    if yd_match:
        veri["description"] = yd_match.group(1).strip()

    # Etiketler: TAGS: ile başlayan ve bir sonraki satıra veya dizenin sonuna kadar olan her şeyi arayın
    yg_match = re.search(r"TAGS:\s*(.+?)(?:\n|$)", yeni)
    if yg_match:
        veri["tags"] = [t.strip() for t in yg_match.group(1).split(",") if t.strip()]
    
    # Revize edilmiş metin üzerinde doğrulamayı yeniden uygulayın
    return _metadata_dogrula(veri)


# ---------------------------------------------------------------------------
# OAuth + YouTube istemcisi
# ---------------------------------------------------------------------------
def youtube_istemcisi():
    if not CLIENT_SECRET.exists():
        raise FileNotFoundError(
            f"client_secret.json yok: {CLIENT_SECRET}. "
            "Google Cloud Console'dan OAuth Desktop client oluştur, indir ve buraya koy."
        )
    creds = None
    if TOKEN_DOSYASI.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_DOSYASI), YOUTUBE_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            _alt("OAuth token süresi dolmuş, refresh ediliyor...")
            creds.refresh(Request())
        else:
            _alt("İlk OAuth açılışı: tarayıcı pencerelenecek, izin ver...")
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CLIENT_SECRET), YOUTUBE_SCOPES
            )
            creds = flow.run_local_server(port=0, prompt="consent", open_browser=True)
        TOKEN_DOSYASI.write_text(creds.to_json(), encoding="utf-8")
        _alt(f"Token kaydedildi: {TOKEN_DOSYASI.name}")
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


# ---------------------------------------------------------------------------
# Yükleme
# ---------------------------------------------------------------------------
def videoyu_yukle(
    youtube,
    video_yolu: Path,
    veri: dict,
    gizlilik: str,
    cocuk_icerikli: bool,
    kategori_id: str,
) -> str:
    body = {
        "snippet": {
            "title": veri["title"],
            "description": veri["description"],
            "tags": veri["tags"],
            "categoryId": kategori_id,
            "defaultLanguage": "en",
        },
        "status": {
            "privacyStatus": gizlilik,
            "selfDeclaredMadeForKids": cocuk_icerikli,
            "embeddable": True,
        },
    }
    medya = MediaFileUpload(
        str(video_yolu),
        mimetype="video/mp4",
        chunksize=1024 * 1024,
        resumable=True,
    )
    istek = youtube.videos().insert(part="snippet,status", body=body, media_body=medya)

    yanit = None
    son_yuzde = -1
    while yanit is None:
        durum, yanit = istek.next_chunk()
        if durum:
            yuzde = int(durum.progress() * 100)
            if yuzde != son_yuzde:
                _alt(f"Yükleniyor: %{yuzde}")
                son_yuzde = yuzde
    return yanit["id"]


def yukleme_loguna_yaz(kayit: dict) -> None:
    log = []
    if YUKLEME_LOGU.exists():
        try:
            log = json.loads(YUKLEME_LOGU.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log = []
    log.append(kayit)
    YUKLEME_LOGU.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 19 Ara — HOOK RET SAYACI (hook_ret.json) + karar
# ---------------------------------------------------------------------------
def _utc_simdi() -> datetime:
    return datetime.now(timezone.utc)


def _hook_retleri_oku() -> list:
    """hook_ret.json → ret kayıtları (eski → yeni). Yok/bozuk → boş liste."""
    try:
        ham = json.loads(HOOK_RET_DOSYASI.read_text(encoding="utf-8"))
        liste = ham.get("retler", []) if isinstance(ham, dict) else ham
        return [k for k in (liste or []) if isinstance(k, dict) and k.get("t")]
    except Exception:
        return []


def _bugunku_hook_ret_sayisi(simdi: datetime | None = None) -> int:
    gun = (simdi or _utc_simdi()).strftime("%Y-%m-%d")
    return sum(1 for k in _hook_retleri_oku() if str(k.get("t", ""))[:10] == gun)


def _hook_ret_yaz(kayit: dict) -> bool:
    """Ret kaydını ekler (atomik). False = yazılamadı → çağıran ret YAPMAZ."""
    try:
        liste = _hook_retleri_oku()
        liste.append(kayit)
        govde = {"aciklama": "yukleyici.py hook QC retleri — gunde en cok "
                             f"{HOOK_RET_GUNLUK_AZAMI} ret (UTC gunu); sonrasi private yukleme",
                 "retler": liste[-60:]}
        gecici = HOOK_RET_DOSYASI.with_suffix(".json.tmp")
        gecici.write_text(json.dumps(govde, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(gecici, HOOK_RET_DOSYASI)
        return True
    except Exception as h:
        print(f"[yukleyici] hook ret sayacı yazılamadı ({str(h)[:80]})", flush=True)
        return False


def hook_karari(hook_skor, istenen_gizlilik: str, bugunku_ret: int) -> str:
    """
    'devam'   → hook yeterli / ölçülemedi / zaten private isteniyor: normal akış
    'ret'     → eşik altı ve bugünkü ret hakkı var: YÜKLEME YOK, slot açık kalır
    'private' → eşik altı ama günlük ret hakkı doldu: eski davranış (PRIVATE yükle)
    Ölçülemeyen skor (None) 18 Tem kuralıyla override ETMEZ.
    """
    if hook_skor is None or hook_skor >= HOOK_ESIK:
        return "devam"
    if istenen_gizlilik == "private":
        return "devam"
    if bugunku_ret < HOOK_RET_GUNLUK_AZAMI:
        return "ret"
    return "private"


# ---------------------------------------------------------------------------
# Ana akış
# ---------------------------------------------------------------------------
def main() -> int:
    p = argparse.ArgumentParser(description="Gemini denetimli YouTube Shorts yükleyici")
    p.add_argument(
        "--gizlilik", choices=["private", "unlisted", "public"], default="private",
        help="Yayın gizliliği. Varsayılan: private (Studio'da inceleyip yayınla).",
    )
    p.add_argument(
        "--made-for-kids", choices=["yes", "no"], default="no",
        help="COPPA/Made for Kids beyanı. Varsayılan: no (haber içeriği).",
    )
    p.add_argument(
        "--kategori", choices=["news", "tech", "animals"], default="animals",
        help="YouTube kategori: news=25, tech=28, animals=15. Varsayılan: animals (yeni niş).",
    )
    args = p.parse_args()

    try:
        _adim(1, "En son MP4 ve eşleşen senaryo bulunuyor...")
        mp4, senaryo = en_son_video_ve_senaryo()
        boyut_mb = mp4.stat().st_size / (1024 * 1024)
        _alt(f"Video:    {mp4.name} ({boyut_mb:.2f} MB)")
        _alt(f"Senaryo:  {len(senaryo.split())} kelime")
        haber = _haber_oku()
        # Önceki koşudan kalmış bayraklar bu koşunun sonucunu yanlış göstermesin.
        for _bayrak in (YUKLEME_TAMAM_FLAG, HOOK_RET_FLAG):
            try:
                _bayrak.unlink(missing_ok=True)
            except Exception:
                pass

        # FAZ 7: Pre-publish hook QC (Gemini Vision)
        # 19 Ara: bu kontrol metadata + uygunluk denetiminden ÖNCEYE alındı. Eşik altı
        # video artık yüklenmiyor; reddedilecek video için başlık/açıklama/denetim
        # çağrısı harcamak boşa kotaydı (eski sıra: metadata → denetim → hook QC).
        # QC'ye başlık olarak haberci'nin başlığı verilir (final başlık da odur).
        _adim("1b", "Hook QC (ilk kare, Gemini Vision) — yüklemeden ÖNCE...")
        hook_skor, hook_sebep, hook_uyari = None, "", None
        try:
            import pre_publish_qc
            _qc_baslik = (str(haber.get("yayin_basligi") or "") or str(haber.get("baslik") or "")
                          or (_cumleler(senaryo) or [""])[0])[:120]
            hook_skor, hook_sebep = pre_publish_qc.hook_qc(mp4, _qc_baslik, str(haber.get("ozne_ad") or ""))
            hook_sebep = str(hook_sebep or "")
            if hook_skor is None:
                # 18 Tem FIX: QC olculemedi (Gemini kota/503/parse hatasi) — eskiden
                # bu durumda skor=10 donup "mukemmel" sayilip hic filtrelenmiyordu.
                # Simdi: override YAPMA, mevcut gizlilik ayari (public) korunur.
                # Zayif hook riski var ama en azindan kalite kapisi YANLIS YONE calismiyor.
                _alt(f"Hook QC ölçülemedi ({hook_sebep[:80]}) — override yok, mevcut gizlilik korunuyor")
            else:
                _alt(f"Hook QC skor: {hook_skor}/10 — {hook_sebep[:80]}")
        except Exception as h:
            hook_skor = None
            _alt(f"Pre-publish QC atlandı: {str(h)[:100]}")

        _bugunku_ret = _bugunku_hook_ret_sayisi()
        _karar = hook_karari(hook_skor, args.gizlilik, _bugunku_ret)
        if _karar == "ret":
            _kayit = {
                "t": _utc_simdi().isoformat(timespec="seconds"),
                "skor": hook_skor, "sebep": hook_sebep[:200],
                "baslik": (str(haber.get("yayin_basligi") or "") or str(haber.get("baslik") or ""))[:120],
                "ozne_anahtar": haber.get("ozne_anahtar"),
                "kaynak_dosya": mp4.name,
            }
            if _hook_ret_yaz(_kayit):
                _mesaj = (f"Hook QC {hook_skor}/10 (eşik {HOOK_ESIK}) — video YÜKLENMEDİ, "
                          f"yuklemeler.json'a yazılmadı (slot açık). Bugünkü ret: "
                          f"{_bugunku_ret + 1}/{HOOK_RET_GUNLUK_AZAMI}.\n"
                          f"Konu: {_kayit['baslik'] or '—'}\nGerekçe: {hook_sebep[:300]}\n"
                          f"Dosya: {mp4.name}")
                try:
                    HOOK_RET_FLAG.write_text(_mesaj, encoding="utf-8")
                except Exception:
                    pass
                print(f"\n[yukleyici] ⛔ HOOK RET ({_bugunku_ret + 1}/{HOOK_RET_GUNLUK_AZAMI}): "
                      f"skor {hook_skor}/10 < {HOOK_ESIK} → yükleme YOK, slot açık kaldı; "
                      f"sonraki tetik yeni konuyla dener.", flush=True)
                return 0
            _karar = "private"    # sayaç yazılamadı → tavan garanti edilemez → eski davranış
        if _karar == "private":
            _alt(f"⚠️ Hook zayıf (skor {hook_skor}) → gizlilik PRIVATE'a override "
                 f"(bugünkü ret hakkı doldu: {_bugunku_ret}/{HOOK_RET_GUNLUK_AZAMI})")
            args.gizlilik = "private"
            hook_uyari = f"Pre-publish QC: hook skor {hook_skor}/10 — {hook_sebep}"

        _adim(2, "Başlık + açıklama + etiketler hazırlanıyor (haberci başlığı varsa Gemini yok)...")
        veri = metadata_uret(senaryo, haber)
        _sabit = veri["title"] if veri.get("_baslik_kaynagi") == "haberci" else ""
        _alt(f"Title:    {veri['title']}  [kaynak: {veri.get('_baslik_kaynagi')}, "
             f"kalıp: {haber.get('baslik_kalibi') or '-'}, yol: {veri.get('_metadata_yolu')}]")
        _alt(f"Tags:     {', '.join(veri['tags'])}")
        _alt(f"Açıklama ilk satır: {veri['description'].splitlines()[0][:110] if veri['description'] else '—'}")

        _adim(3, "Metin paketi içerik denetimine gönderiliyor...")
        _kapi_oncesi = veri["title"]
        veri = metadatayi_denetlet(veri, senaryo)
        if _sabit and veri["title"] != _sabit:
            # 19 Ara: denetim revizesi başlığı değiştirdiyse haberci'nin başlığına dön
            # (kalıp rotasyonunu konu motoru yönetiyor; revize 60-95 karakterlik,
            # sayı kapısından geçmemiş bir başlık getirebilir).
            _alt(f"Denetim başlığı değiştirmişti → haberci başlığı korundu: {_sabit}")
            veri["title"] = _sabit
        _alt(f"Final title: {veri['title']}")

        # 10 Eyl A/B KARARI (issue #395): G6 sert şartı KALDIRILDI. 22 videoluk
        # eşzamanlı kontrollü ölçüm: KAPILI normalize medyan 1,12 · KAPISIZ 1,00 ·
        # p=0,446 → kapı izlenmeyi AÇIKLAMIYOR. Kanıtsız kısıt taşınmaz; başlık
        # kalıbı serbest bırakıldı (14 Ağu'dan beri %100 aynı şekildeydi).
        # Kıyas VARLIĞI yine de kayda geçiyor — ileride yeniden ölçmek için.
        try:
            import haberci as _hb
            veri["_kiyas_kapisi"] = "KIYASLI" if _hb._KIYAS.search(veri["title"]) else "SERBEST"
        except Exception:
            veri["_kiyas_kapisi"] = "OLCULMEDI"

        _adim("3b", "Yayın uygunluk denetimi (telif/clickbait/olgusal/politika/marka)...")
        # Kaynak haberi denetime ver — olgusal denetim 'senaryo kaynağa sadık mı'
        # diye yapılsın, 'haber gerçek mi' diye Gemini'nin bilgisinden DEĞİL.
        kaynak_baslik = str(haber.get("baslik") or "")
        kaynak_url = str(haber.get("url") or "")
        try:
            denetim = bridge.icerik_uygunluk_denetimi(
                senaryo=senaryo,
                baslik=veri["title"],
                aciklama=veri["description"],
                etiketler=veri["tags"],
                kaynak_baslik=kaynak_baslik,
                kaynak_url=kaynak_url,
            )
        except Exception as _dh:  # 3 Tem: Gemini kota (429) vb. → çökme yerine güvenli PRIVATE
            print(f"[yukleyici] Uygunluk denetimi yapılamadı ({str(_dh)[:90]}) → güvenli SUPHELI/PRIVATE", flush=True)
            denetim = {"karar": "SUPHELI", "sebep": "Denetim yapılamadı (Gemini kota/hata) — güvenli tarafta PRIVATE", "risk_alanlari": ["denetim-yapilamadi"]}
        if not isinstance(denetim, dict) or not denetim.get("karar"):
            denetim = {"karar": "SUPHELI", "sebep": "Denetim sonucu okunamadı — güvenli tarafta PRIVATE",
                       "risk_alanlari": ["denetim-yapilamadi"], "denetlendi": False}
        denetim.setdefault("sebep", "")
        # 19 Ara — DÜRÜST KAYIT. Ölçüm: yuklemeler.json'da 725/725 kayıt "UYGUN" ama
        # denetim 81/81 koşuda ATLANMIŞTI (GEMINI_TASARRUF=1 → bridge "UYGUN — tasarruf
        # modu" dönüyordu). Atlanan denetim kayda/issue'ya artık "DENETLENMEDI" diye geçer.
        # bridge iki biçimi de dönebilir: (karar=UYGUN, kayit_karari=DENETLENMEDI,
        # denetlendi=False) ya da doğrudan karar=DENETLENMEDI — ikisi de aynı işlenir.
        kayit_karari = str(denetim.get("kayit_karari") or denetim["karar"])
        if denetim.get("denetlendi") is False and denetim["karar"] in {"UYGUN", "DENETLENMEDI"}:
            kayit_karari = "DENETLENMEDI"
        _alt(f"Karar: {kayit_karari} — {denetim['sebep']}")
        if denetim.get("risk_alanlari"):
            _alt(f"Risk: {', '.join(denetim['risk_alanlari'])}")

        denetim_notu = None
        if denetim["karar"] in {"SUPHELI", "REDDED"}:
            denetim_notu = f"{denetim['karar']}: {denetim['sebep']} (risk: {','.join(denetim.get('risk_alanlari', []))})"
            if args.gizlilik != "private":
                _alt(f"⚠️ Şüpheli içerik → gizlilik PRIVATE'a override edildi (orijinal istek: {args.gizlilik})")
                args.gizlilik = "private"
            DENETIM_UYARI_FLAG.write_text(denetim_notu, encoding="utf-8")
        if hook_uyari:
            # 19 Ara: gizliye çevirme gerekçesi artık kayda da geçiyor (eskiden hook
            # yolunda denetim_notu boş kalıyordu; "neden private?" sorusu yanıtsızdı).
            denetim_notu = f"{denetim_notu} | {hook_uyari}" if denetim_notu else hook_uyari
            DENETIM_UYARI_FLAG.write_text(denetim_notu, encoding="utf-8")

        # FAZ 5: Affiliate link açıklama zenginleştirici (env'de tag yoksa no-op)
        try:
            from affiliate_link import aciklama_zenginleştir
            zenginlestirilmis = aciklama_zenginleştir(
                veri["description"], veri["title"], veri.get("tags", [])
            )
            if zenginlestirilmis != veri["description"]:
                _alt("Açıklama affiliate link ile zenginleştirildi")
                veri["description"] = zenginlestirilmis
        except Exception as h:
            _alt(f"Affiliate zenginleştirme atlandı: {h}")

        # (FAZ 7 hook QC bloğu 19 Ara'da yukarı, adım 1b'ye taşındı.)

        # 19 Ara: KAYNAK ATFI — montaj artık ESA/ESO/NASA/Wikimedia klipleri kullanıyor;
        # CC BY 4.0 malzemede atıf lisans şartı. Montajın yazdığı hazır satır açıklamanın
        # EN SONUNA aynen eklenir (dosya yoksa atlanır).
        _atif = atif_ekle(veri, mp4)
        _atif_b = atif_bilgisi(mp4)
        if _atif:
            _alt(f"Kaynak atfı eklendi ({len(_atif)} karakter): {_atif[:90]}…")
        elif _atif_b.get("atif_zorunlu_klip"):
            # 19 Ara (denetim): sessiz geçilmiyor. Atıf CC BY LİSANS ŞARTI: atıfsız herkese
            # açık yayın lisans ihlalidir → video PRIVATE yüklenir + mevcut .denetim_uyari
            # yolu (issue) çalışır; slot/adet mantığı değişmez. Atıf satırı gövdeyi kırpsa
            # bile eklendiği için (yukarıda) bu dal yalnız gerçek arızada (bozuk/boş atıf
            # satırı, 4900+ karakterlik atıf, istisna) çalışır.
            _not = (f"ATIF EKLENEMEDİ: {_atif_b['atif_zorunlu_klip']} klip atıf zorunlu (CC BY) ama "
                    "açıklamaya kaynak satırı girmedi — Studio'da açıklamaya atfı ekleyip Public yapın")
            _alt(f"⚠️ {_not} → gizlilik PRIVATE")
            if args.gizlilik != "private":
                args.gizlilik = "private"
            denetim_notu = f"{denetim_notu} | {_not}" if denetim_notu else _not
            try:
                DENETIM_UYARI_FLAG.write_text(denetim_notu, encoding="utf-8")
            except Exception:
                pass
        elif _atif_b.get("atif_dosyasi") is False:
            _alt("Kaynak atıf dosyası yok (eski montaj / acil durum akışı) — atıf satırı eklenmedi")

        _adim(4, "OAuth: kimlik doğrulama / token yenileme...")
        youtube = youtube_istemcisi()
        _alt("YouTube istemcisi hazır ✓")

        kategori_id = {
            "news": YOUTUBE_KATEGORI_NEWS,
            "tech": YOUTUBE_KATEGORI_TECH,
            "animals": YOUTUBE_KATEGORI_ANIMALS,
        }[args.kategori]
        _adim(
            5,
            f"YouTube'a yükleniyor — gizlilik={args.gizlilik}, "
            f"made_for_kids={args.made_for_kids}, kategori={args.kategori}({kategori_id})...",
        )
        video_id = videoyu_yukle(
            youtube,
            mp4,
            veri,
            gizlilik=args.gizlilik,
            cocuk_icerikli=(args.made_for_kids == "yes"),
            kategori_id=kategori_id,
        )

        watch_url = f"https://youtu.be/{video_id}"
        studio_url = f"https://studio.youtube.com/video/{video_id}/edit"
        _adim(6, "Yükleme tamamlandı ✓")
        _alt(f"Video ID:    {video_id}")
        _alt(f"Watch:       {watch_url}")
        _alt(f"Studio:      {studio_url}")
        try:
            YUKLEME_TAMAM_FLAG.write_text(video_id, encoding="utf-8")
        except Exception:
            pass

        # 19 Ara: "FAZ 4: A/B title test" çağrısı KALDIRILDI. ab_title_test.baslik_iki_uret
        # video başına 1 Gemini çağrısıyla B başlığı üretip yalnız ab_title_test.json'a
        # yazıyordu; başlığı DEĞİŞTİREN kod yok, o dosya da state'e commit edilmiyor
        # (her koşu "karşılaştırılacak test yok"). Ücretsiz kota günün 3-4. videosunda
        # bittiği için bu çağrı senaryonun önünden kota yiyordu. main.yml'deki
        # "8) A/B Title karşılaştır" adımı da kaldırıldı.

        # FAZ 4: Creator pinned comment (engagement bomba)
        try:
            import pinned_comment
            pinned_comment.creator_comment_at(youtube, video_id, veri["title"], senaryo[:300])
        except Exception as pc_h:
            _alt(f"Creator comment atlandı: {pc_h}")

        yukleme_loguna_yaz({
            "zaman": datetime.now().isoformat(timespec="seconds"),
            "video_id": video_id,
            "title": veri["title"],
            "tags": veri["tags"],
            "gizlilik": args.gizlilik,
            "made_for_kids": args.made_for_kids,
            "kategori": args.kategori,
            "kaynak_dosya": mp4.name,
            "boyut_mb": round(boyut_mb, 2),
            "watch_url": watch_url,
            "studio_url": studio_url,
            "denetim_notu": denetim_notu,
            # 19 Ara: atlanan denetim "UYGUN" değil "DENETLENMEDI" yazılır (dürüst kayıt)
            "denetim_karari": kayit_karari,
            "denetlendi": denetim.get("denetlendi"),
            "hook_skor": hook_skor,
            # 19 Ara (KONU paketi): soğuma/kalıp rotasyonu başlık eşlemesine gerek kalmadan
            # bu alanlardan okunur. 'kategori' YouTube kategorisidir (hep 'tech'); konu
            # kategorisi ayrı adla yazılır.
            "ozne_anahtar": haber.get("ozne_anahtar"),
            "konu_kategori": haber.get("konu_kategori"),
            "baslik_kalibi": haber.get("baslik_kalibi"),
            "baslik_kaynagi": veri.get("_baslik_kaynagi"),
            "metadata_yolu": veri.get("_metadata_yolu"),
            # 19 Ara (denetim): haftalık rapor kırılımı için. baslik_uretici = haberci'de
            # başlığı kimin kurduğu (sablon/gemini; 'baslik_kaynagi' hep "haberci" yazıyordu),
            # iskelet = anlatı iskeleti, hook_olculdu/gorsel_denetim = bu video görsel
            # denetimden geçti mi (kota yokken geçmez; video yine yayınlanır).
            "baslik_uretici": haber.get("baslik_kaynagi"),
            "iskelet": senaryo_iskeleti(senaryo),
            "hook_olculdu": hook_skor is not None,
            "gorsel_denetim": _atif_b.get("gorsel_denetim"),
            "atif_eklendi": bool(_atif),
            "atif_zorunlu_klip": _atif_b.get("atif_zorunlu_klip"),
            # 15 Ağu: 25 Ağu'daki yeniden ölçüm için kapı sonucu kayda geçiyor —
            # "kıyas VAR/YOK" ayrımı artık regex'i sonradan çalıştırmaya kalmıyor.
            "kiyas_kapisi": veri.get("_kiyas_kapisi", "OLCULMEDI"),
        })
        _alt(f"Log: {YUKLEME_LOGU.name} güncellendi")

        if args.gizlilik == "private":
            print(
                "\n[yukleyici] HATIRLATMA: Video PRIVATE olarak yüklendi. "
                "YouTube Studio'da incele, hazırsa yayına al."
            )

        # Başarı bildirimi: yalnızca UYGUN denetim + public/unlisted yayında flag yaz
        # 19 Ara: DENETLENMEDI de (denetim atlandı, içerik riski bulunmadı) yayın sayılır —
        # yoksa dürüst kayıt post_upload zincirini (altyazı vb.) keserdi. Bildirimdeki
        # denetim satırı gerçeği söyler.
        if (denetim["karar"] == "UYGUN" or kayit_karari == "DENETLENMEDI") \
                and args.gizlilik in {"public", "unlisted"}:
            _sebep_kisa = re.sub(r"^\s*DENETLENMED[İI]\s*[—–-]\s*", "", str(denetim["sebep"] or "")).strip()
            _den_satiri = ("DENETLENMEDİ — " + (_sebep_kisa or "denetim atlandı")
                           if kayit_karari == "DENETLENMEDI"
                           else "UYGUN ✓ (Gemini denetimi yapıldı: telif/clickbait/olgusal/politika/marka)")
            BASARI_BILDIRIM_FLAG.write_text(
                json.dumps({
                    "video_id": video_id,
                    "title": veri["title"],
                    "watch_url": watch_url,
                    "studio_url": studio_url,
                    "gizlilik": args.gizlilik,
                    "tag_sayisi": len(veri["tags"]),
                    "aciklama_uzunluk": len(veri["description"]),
                    "kaynak_dosya": mp4.name,
                    "denetim_karari": kayit_karari,
                    "denetim_satiri": _den_satiri,
                    "hook_skor": hook_skor,
                    "baslik_kaynagi": veri.get("_baslik_kaynagi"),
                    "metadata_yolu": veri.get("_metadata_yolu"),
                }, ensure_ascii=False),
                encoding="utf-8",
            )
        return 0

    except FileNotFoundError as hata:
        print(f"[yukleyici] Eksik dosya: {hata}", file=sys.stderr)
        return 2
    except HttpError as hata:
        # 4 Tem: YouTube API kota teşhisi — 4 kanal AYNI upload projesini paylaşıyor
        # (client 454632028099). Günlük birim dolarsa sebep anında görünsün.
        if "quotaExceeded" in str(hata) or "uploadLimitExceeded" in str(hata):
            print("[yukleyici] 🔴 YOUTUBE API KOTASI DOLDU (paylaşımlı proje 454632028099) — "
                  "video yarınki kota resetinde yedek_tetik ile kurtarılır. "
                  "Kalıcı çözüm: kanala ayrı OAuth projesi.", flush=True)
        print(f"[yukleyici] YouTube API hatası: {hata}", file=sys.stderr)
        return 3
    except RuntimeError as hata:
        print(f"[yukleyici] Çalışma hatası: {hata}", file=sys.stderr)
        return 4
    except OSError as hata:
        print(f"[yukleyici] Sistem/IO hatası: {hata}", file=sys.stderr)
        return 5




def _gunluk_tavan_kontrolu(tavan: int = 4) -> None:
    """Slot kararı ortak `slot_kapisi` modülünden gelir (tek kaynak).
    Workflow zaten ilk adımda aynı kapıyı çalıştırıyor; bu ikinci kapı,
    elle tetik / kod hatası gibi yollardan gelen fazla basımı da keser."""
    import sys as _sys
    from hedef_saatler import HEDEF_SAATLER
    from slot_kapisi import slot_karari
    acik, mesaj = slot_karari(HEDEF_SAATLER)
    print(mesaj, flush=True)
    if not acik:
        _sys.exit(0)


if __name__ == "__main__":
    _gunluk_tavan_kontrolu()
    sys.exit(main())
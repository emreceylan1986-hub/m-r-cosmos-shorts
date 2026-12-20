"""
seslendirici.py — YouTube Shorts Seslendirme Üreticisi

Akış:
    1) haberler.json içindeki ilk haberi okur
    2) Gemini ile çarpıcı bir İngilizce Shorts senaryosu üretir
    3) Senaryoyu bridge.metin_onay_iste() ile denetler — REVIZE varsa
       revize edilmiş sürümü kullanır
    4) edge-tts (en-US-AriaNeural, sweet tone) ile MP3 dosyasına seslendirir
    5) Hem .txt (metin) hem .mp3 (ses) çıktısı verir

19 Ara eklemeleri (ayrıntı ilgili bölümlerde):
    - senaryo saf-Python kapılardan geçer (açılış süresi, katalog kodu, olgu bloğu
      sayı kapısı, kalıp/kopya kapısı, kelime bandı) — kapılar hook_predictor.py'de
    - anlatı iskeleti videodan videoya döner (senaryo_durum.json)
    - ses üretildikten sonra GERÇEK süre ölçülür (süre kapısı)
    - cümle arası ölü boşluklar kırpılır, altyazı aynı zaman haritasıyla kayar

Çıktı klasörü: ses_ciktilari/
    senaryo_<damga>.txt
    seslendirme_<damga>.mp3
"""

import array
import re  # 11 Ağu: hook kapısı regex'leri için
import asyncio
import json
import math
import subprocess
import sys
import wave
from datetime import datetime
from pathlib import Path

import edge_tts

import bridge
import hook_predictor as kapi  # 19 Ara: deterministik metin kapıları (stdlib, 0 Gemini çağrısı)


KAYNAK_DOSYA = Path(__file__).parent / "haberler.json"
CIKTI_KLASORU = Path(__file__).parent / "ses_ciktilari"

SES = "en-US-AriaNeural"          # ana ses (kadın, sıcak)
SES_IKINCI = "en-US-ChristopherNeural"  # ikinci ses (erkek, dialog için)
HIZ = "-10%"       # 19 Haz: 28-32sn videoları 45-55sn'e uzat
PERDE = "+3Hz"     # hafif yüksek perde → daha tatlı tonlama
SES_SEVIYESI = "+0%"

# 10 Tem: LEDA KAPALI (Emre: EN kanallarda Leda tonu "masalsı" kaldı) —
# ses 25 Haz hâline döndü: saf edge-tts Aria. Tekrar denemek için: True.
LEDA_AKTIF = False

# 🔒 SES KİLİDİ (30 Ağu 2026 — Emre: "eski sesi devam ettir bozma")
# Ses ayarı 10 Tem'den beri aynı; ama bir daha "acaba değişti mi?" diye
# saatlerce araştırma yapılmasın diye onaylı değerler burada MÜHÜRLENDİ.
# Değeri değiştirmek serbest DEĞİL: önce Emre onaylar, sonra bu sözlük güncellenir.
# Kilit tutmazsa koşu HATA verir — sessizce farklı sesle video çıkmaz.
SES_KILIDI = {"ses": "en-US-AriaNeural", "hiz": "-10%", "perde": "+3Hz",
              "seviye": "+0%", "leda": False}


def _ses_kilidini_dogrula() -> None:
    simdiki = {"ses": SES, "hiz": HIZ, "perde": PERDE,
               "seviye": SES_SEVIYESI, "leda": LEDA_AKTIF}
    if simdiki != SES_KILIDI:
        fark = {k: (SES_KILIDI[k], simdiki[k]) for k in SES_KILIDI
                if SES_KILIDI[k] != simdiki[k]}
        raise SystemExit(
            "🔒 SES KİLİDİ TUTMADI — yayın durduruldu.\n"
            f"   onaylı → şimdiki: {fark}\n"
            "   Ses değişikliği Emre onayı ister. Onaylandıysa SES_KILIDI'ni de güncelle.")
    print(f"[seslendirici] 🔒 ses kilidi OK — {SES} · hız {HIZ} · perde {PERDE}", flush=True)

# FAZ 8: Çarşamba (haftada 1) → dialog formatı dene
DIALOG_GUN = -1  # 9 Tem KAPALI: dialog iki-sesli edge-tts'e zorluyor, Leda kalitesini düşürüyordu

# ═══════════════════════════════════════════════════════════════════════════
# 19 Ara — SÜRE HEDEFİ, SESSİZLİK KIRPMA, SÜRE KAPISI SABİTLERİ
# ═══════════════════════════════════════════════════════════════════════════
# Hedef ~30-35 sn (kanal ölçümü: 45 sn üstü izlenmeyi yarıya düşürüyor).
HEDEF_SURE_SN = (30.0, 35.0)
# ÖLÇÜM (19 Ara, 29 yayınlanmış senaryo, gerçek edge-tts Aria -10% sesi; kelime =
# kapi.kelime_say, yani sayılar okunduğu gibi, tireli sözcükler ayrı):
#   kırpmadan önce  medyan 2,14 kelime/sn (1,92-2,34) — ses medyan 33,24 sn
#   kırpmadan sonra medyan 2,56 kelime/sn (2,27-2,80) — ses medyan 28,57 sn (%15,3 kısa)
# (Eski "2,06 kelime/sn" aynı seslerin str.split() sayımıyla ölçüsüdür.)
# Sonuç: 30-35 sn'yi tutturmak için senaryo ~77-86 söylenen kelime olmalı (eski 60-75).
# 19 Ara (denetim): bu satır ile _kelime_bandi'nin eski "82-92" değeri çelişiyordu; tek değer
# artık _kelime_bandi'de (düz kelime 70-80, 0,45 sn cümle arası durakla ölçüldü).
KELIME_HIZI_HAM = 2.14
KELIME_HIZI_KIRPILMIS = 2.56

# FAZ 7'nin "60 sn A/B" uzun varyantı (Pzt/Per 100-115 kelime) 19 Ara'da KAPATILDI:
# 29 koşuda 1 kez tetiklendi (run 868: 115 kelime → 52,06 sn) ve kanal ölçümü 45 sn
# üstünün izlenmeyi yarıya düşürdüğünü gösteriyor. Tekrar denemek için: True.
UZUN_VARYANT_AKTIF = False

# CÜMLE ARASI ÖLÜ BOŞLUK. ÖLÇÜM (19 Ara, aynı 29 ses): 0,45 sn'den uzun 167 sessizlik,
# medyan 1,08 sn (0,45-1,23); videonun %14,8-23,4'ü (medyan %18,5) bu boşluklar;
# ses sonunda ayrıca 0,96 sn boşluk var. Sesin tınısına/hızına DOKUNULMAZ (atempo yok):
# yalnız sessiz örnekler atılır, altyazı zamanları aynı zaman haritasıyla kayar.
# Her videoda kırpma SONRASI hizalama yeniden ölçülür; tutmazsa özgün ses kullanılır.
SESSIZLIK_KIRP = True
SESSIZLIK_ESIK_DB = -45.0       # TTS sessizliği sayısal sıfır (-120 dB); konuşma p50 ≈ -28 dB
# 19 Ara (denetim, yönetici kararı): cümle arası durak hedefi 0,30 → 0,45 sn. ÖLÇÜM (6 gerçek
# Aria sesi): 0,30'a kırpınca cümle sonu durağı uzun virgül duraklarına (0,30-0,44 sn, n=16)
# eşit ya da kısa kalıyordu — cümle sınırı duyulmuyordu. Asgari eşik 0,45 → 0,60: 0,46 sn'lik
# doğal durak 0,01 sn kırpılmasın (kazancı yok, yalnız yeniden kodlama). Kelime ortası kesik
# olamaz: yalnız -45 dB altı (TTS sessizliği) örnekler atılır; doğrulama tutmazsa özgün ses.
SESSIZLIK_ASGARI_SN = 0.60      # bundan kısa duraklara (virgül vb.) dokunulmaz
SESSIZLIK_HEDEF_SN = 0.45       # kırpılan durak bu kadar kalır
SON_BOSLUK_SN = 0.30
HIZALAMA_TOLERANS_SN = 0.04     # kırpmanın yol açtığı kayma bu değeri aşarsa kırpma geri alınır
ORNEK_HIZI = 24000

# SÜRE KAPISI: üretilen SESİN gerçek süresi ölçülür.
# Gerekçe: kardeş kanalda 41 kelimelik senaryo 121,5 sn ses olarak public yayınlandı
# (TTS'in şişirdiği ses); kelime sayan kapı bunu göremez.
SURE_TAVAN_SN = 58.0
SURE_KAT_TAVAN = 1.6            # beklenen sürenin 1,6 katı
SURE_KAT_TABAN = 0.5            # yarısından kısa = kesik ses
SURE_YENIDEN_DENEME = 2
# 19 Ara (denetim): METİNDEN BAĞIMSIZ mutlak alt sınır. _sure_kapisi beklenen süreyi aynı (kısa)
# metinden hesapladığı için 13 kelimelik metnin 6,04 sn'lik sesi "geçti" diyordu (ölçüm:
# denetçi t_kisa.py). Gerçek ses bunun altındaysa video üretilmez (kod 5, slot açık).
SURE_MUTLAK_TABAN_SN = 20.0


class SureKapisiHatasi(RuntimeError):
    """Ses süresi kapıyı geçemedi — video ÜRETİLMEZ (yayın olmaz)."""


# ═══════════════════════════════════════════════════════════════════════════
# SENARYO PROMPT'U
# ═══════════════════════════════════════════════════════════════════════════
# KURUMSAL HAFIZA — eski prompt'taki tarihli ölçümler (metin 19 Ara'da yeniden yazıldı,
# ölçümler ve ne yapıldıkları burada korunuyor):
#   • 17 Haz 2026 — bot/spam detection riski: "Did you know / Ever wonder / Meet the /
#     Imagine / Picture this / Have you ever" açılışları YASAK. → KORUNDU (prompt + kapı).
#   • 2026-Haz "registered viral pattern": [cosmic anomaly] + [surprise one-liner] +
#     [concrete number/scale]. → Sayı artık yalnız OLGU BLOĞUNDAN gelebilir.
#   • 11 Ağu (191 senaryo, saat-normalize): ortada yeniden merak açan dönüş OLAN
#     senaryolar 2,01x, olmayanlar 0,99x (p=0,0019; n=10, küçük). → Dönüş KORUNDU ama
#     sabit cümle olarak değil: prompt'taki 4 hazır cümleden biri 29/29 senaryoya,
#     "And it gets stranger." 22/29'una girmişti (19 Ara ölçümü). Artık dönüş içerikle
#     yapılır (ikinci, daha şaşırtıcı olgu) ve hazır cümleler kapıda REDDEDİLİR.
#   • "hooks <=6 words scored 1.47x vs 0.93x, p=0.011" → sınır 5 SÖYLENEN kelimeye indi:
#     gerçek seste 6 kelime ~2,9 sn sürüyor, hedef 2,4 sn (19 Ara ölçümü hook_predictor'da).
#   • Eski prompt'ta başka nişten kalan satırlar vardı ("cat does X", "animal/nature
#     facts", "natural world") ve üç ayrı kelime hedefi (60-75 / 55-70 / taban 50).
#     → Tek, uzaya özel, çelişkisiz metin.
#   • Eski FINAL LINE (yorum sorusu / abone çağrısı) örnekleri: 21/29 senaryo
#     "Would you …?" ile, 29/29'u soruyla bitti. → Kapanış iskelete göre; soru yalnız
#     5 iskeletten 1'inde ve iki somut seçenekle.
SENARYO_SISTEM_PROMPTU = """You write the voice-over for one YouTube Short on CosmoBytes,
a SPACE / ASTRONOMY channel. The viewer decides in the first two seconds whether to
stay. The script must be TRUE first and gripping second.

=== RULE 0 — FACTS (highest priority, overrides everything) ===
When the request contains a SOURCE FACTS block, that block is your ONLY source of
numbers and names:
- Every number, measurement, date, count and multiplier ("twice", "forty times",
  "millions of") in the script must come from that block. Written-out numbers count.
- If a number is not in the block, do NOT state a number. Say it in words without a
  figure, or leave it out.
- Do not compute new numbers (no ratios, no "N times", no light-travel times), with
  one exception: you may convert km to miles and Celsius/Kelvin to Fahrenheit.
- Never move a number to a different property. A mass is not a density. A distance is
  not a size.
- Keep every hedge the block has: "candidate", "disputed", "may", "estimated".
  Never present a hypothesis (hidden oceans, life, future explosions) as a fact.
- Being faithful to the source now means being faithful to the SOURCE FACTS block,
  not to the headline. If the headline and the block disagree, the block wins.
When the request has NO SOURCE FACTS block, follow the extra instruction given there.

LANGUAGE: English only.

VOICE: a calm, curious person telling a friend one astonishing true thing. Plain
words, short spoken sentences, contractions are fine. No hype words (shocking,
insane, crazy, mind-blowing). Filler adjectives (massive, giant, cosmic, bizarre,
incredible, mysterious) at most once in the whole script; prefer the concrete detail.

=== OPENING SENTENCE ===
- At most 5 spoken words and at most 10 syllables in total. Numbers count the way they
  are read aloud ("100,000" is three words). It has to be finished in about 2.4 seconds.
- One concrete, startling image or claim that the viewer can picture at once, and
  that is about THIS topic's key fact. A statement, never a question.
- No catalog designation and no unfamiliar object name in it (nothing shaped like
  TOI-849b, PSO J318.5-22, Gliese 667 Cc, Stephenson 2-18) and no chemical formula
  (say "water", not H2O; "carbon dioxide", not CO2). Say what the thing IS or
  DOES, then NAME the object in the SECOND sentence.
- Banned openers: Did you know / Ever wonder / Have you ever / Meet the / Imagine /
  Picture this / What if / Here's / Today we / In this video / Welcome / Let me tell you /
  Scientists ... / Astronomers ... / Researchers ... / Experts ... / According to /
  NASA says (or found, confirmed, announced...) / This is a, an, the ... / There is / There are /
  The universe is / Our universe is / Space is / The cosmos is / In space, ...

=== BODY ===
- Follow the STORY SHAPE given in the request, beat by beat.
- Around the midpoint the script must TURN: a second fact that is more surprising
  than the first, or one that contradicts what the viewer just assumed. Make the turn
  with content. Never with a stock line: no "it gets stranger", "that's not the
  mystery", "there's a catch", "here's the twist", "but wait".
- Any sentence that could be pasted into a video about a different object is wasted.
  Cut it.

=== LAST SENTENCE ===
- End exactly as the STORY SHAPE says.
- Never "Would you ...?", never "Which/What ... next?", never ask to subscribe, like,
  comment or share.
- The last sentence should hand the viewer back to the opening so the Short loops
  without a goodbye.

=== OUTPUT FORMAT (exactly this, nothing else) ===
SCRIPT:
<the spoken script: plain sentences in one paragraph; no labels, no quotation marks,
no emojis, no hashtags>
ALT OPENINGS:
1. <a different opening sentence that obeys every OPENING rule and connects to your second sentence>
2. <another one>
3. <another one>
ON-SCREEN HOOK: <2 to 5 words, at most 30 characters, shown as big text over the first
second; it must NOT repeat the opening sentence; no catalog designation; a number only if
it is in SOURCE FACTS>
"""

# 19 Ara — ANLATI İSKELETLERİ (şablon kırma). Her video sıradaki iskeleti kullanır;
# son kullanılanlar senaryo_durum.json'da tutulur. soru=True olan TEK iskelet soruyla
# bitebilir (≈5 videoda 1; ölçüm: 29/29 soru kapanışı).
ISKELETLER = [
    {"ad": "olcek", "soru": False, "metin": (
        "SCALE LADDER\n"
        "1. Opening: the single most startling scale image.\n"
        "2. Name the object and say what it is.\n"
        "3. One comparison the viewer can picture, built only from the facts.\n"
        "4. TURN: a second fact that makes the first one look small.\n"
        "5. What that does to its surroundings, or why it is possible.\n"
        "6. END with a statement: the largest fact, said so that it points back to the opening image.")},
    {"ad": "kesif", "soru": False, "metin": (
        "HOW WE FOUND OUT\n"
        "1. Opening: the strangest thing that was observed.\n"
        "2. Name the object; say who or what saw it only if the facts say so.\n"
        "3. What anyone would have expected to see.\n"
        "4. TURN: what the measurement showed instead.\n"
        "5. What is still unknown, said as a plain sentence (not a question).\n"
        "6. END with a statement: what is being watched or measured now, tied back to the opening.")},
    {"ad": "orada", "soru": True, "metin": (
        "IF YOU STOOD THERE (second person, present tense)\n"
        "1. Opening: one sensory image of being there.\n"
        "2. Name the place.\n"
        "3. What you see overhead or underfoot, from the facts.\n"
        "4. TURN: the thing that would surprise or stop you first.\n"
        "5. How long a day or a year lasts there, or how far home is, only if the facts say so.\n"
        "6. END with one either/or question made of two concrete things from THIS script, joined by \"or\".")},
    {"ad": "yanlis_dogru", "soru": False, "metin": (
        "WHAT MOST PEOPLE GET WRONG\n"
        "1. Opening: the true thing, stated bluntly.\n"
        "2. Name the object and state the common belief in one sentence.\n"
        "3. Why that belief feels right.\n"
        "4. TURN: the measurement that breaks it.\n"
        "5. What is actually going on.\n"
        "6. END with a statement: the truth again in sharper words, echoing the opening.")},
    {"ad": "zaman", "soru": False, "metin": (
        "TIMELINE\n"
        "1. Opening: the most dramatic moment in this object's life.\n"
        "2. Name the object and place us in time.\n"
        "3. How it began.\n"
        "4. TURN: what is changing now.\n"
        "5. What happens next; give a date or duration only if the facts give one.\n"
        "6. END with a statement that connects what we see today back to the opening.")},
]
ISKELET_ORTAK = ("If the facts cannot support a beat, replace that beat with another true "
                 "detail from the facts. Never invent to fill a beat.")

SENARYO_DURUM = Path(__file__).parent / "senaryo_durum.json"
YUKLEME_LOGU = Path(__file__).parent / "yuklemeler.json"
AZAMI_YENIDEN_URETIM = 2        # ilk taslak + en çok 2 yeniden üretim (sonsuz döngü yok)
AZAMI_SENARYO_CAGRISI = 3       # video başına senaryo için en çok Gemini çağrısı (eski döngünün tavanı da 3'tü)
_SON_URETIM: dict = {}          # main() durum dosyasına yazsın diye (iskelet, çağrı sayısı)


def ilk_haberi_oku() -> dict:
    if not KAYNAK_DOSYA.exists():
        raise FileNotFoundError(f"Kaynak yok: {KAYNAK_DOSYA}")
    veri = json.loads(KAYNAK_DOSYA.read_text(encoding="utf-8"))
    haberler = veri.get("haberler") or []
    if not haberler:
        raise ValueError("haberler.json içinde hiç haber yok.")
    return haberler[0]


# 11 Ağu'nun `_REHOOK` regex'i (hazır re-hook cümlesi yoksa RED) 19 Ara'da KALDIRILDI:
# model listeden seçmek zorunda kaldığı için 29/29 senaryo aynı üç cümleden birini
# içeriyordu. Aynı cümleler artık kapi.ESKI_KALIPLAR'da ve varlıkları RED sebebi.
_YASAK_ACILIS = kapi._YASAK_ACILIS   # geriye uyum (17 Haz listesi kapıda yaşıyor)


def _hook_kapisi(senaryo: str) -> str | None:
    """11 Ağu — saf-Python hook kapısı. None = geçti.

    Neden Gemini kapısı değil: main.yml'de GEMINI_TASARRUF=1 olduğu için
    hook_predictor HER ZAMAN 10/10 döndürüyor — o kapı 44 gündür ölü.
    Bu kapı 0 API çağrısı harcar, tasarruf bayrağından bağımsız çalışır.

    19 Ara: ölçütler hook_predictor.acilis_kapisi'na taşındı (kelime yerine süre:
    en çok 5 söylenen kelime; katalog kodu yasak; cümle ayırıcı ondalıkta bölmüyor).
    """
    sorunlar = kapi.acilis_kapisi(senaryo)
    return sorunlar[0] if sorunlar else None


# ---------------------------------------------------------------------------
# Durum dosyası + iskelet rotasyonu
# ---------------------------------------------------------------------------
def _durum_oku() -> dict:
    try:
        d = json.loads(SENARYO_DURUM.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            d.setdefault("iskeletler", [])
            d.setdefault("senaryolar", [])
            return d
    except Exception:
        pass
    return {"iskeletler": [], "senaryolar": []}


def _durum_yaz(iskelet_ad: str, senaryo: str, kapi_tutmadi: list | None = None) -> None:
    """Son kullanılan iskelet + son 10 senaryonun cümleleri. Hata koşuyu durdurmaz.
    19 Ara (denetim): kapı tutmadan geçen metin kayda "kapi_tutmadi" ile yazılır."""
    try:
        d = _durum_oku()
        d["iskeletler"] = (d.get("iskeletler", []) + [iskelet_ad])[-12:]
        kayit = {
            "zaman": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "iskelet": iskelet_ad,
            "cumleler": kapi.cumlelere_bol(senaryo),
        }
        if kapi_tutmadi:
            kayit["kapi_tutmadi"] = [str(x)[:160] for x in kapi_tutmadi][:8]
        d["senaryolar"] = (d.get("senaryolar", []) + [kayit])[-10:]
        SENARYO_DURUM.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as h:
        print(f"[seslendirici] durum dosyası yazılamadı ({str(h)[:80]}) — devam", flush=True)


def _iskelet_sec(durum: dict) -> dict:
    """En uzun süredir kullanılmayan iskelet. Durum dosyası yoksa (commit edilmediyse)
    yuklemeler.json kayıt sayısı sayaç olur — her yayında bir sonraki iskelete geçilir."""
    adlar = [i["ad"] for i in ISKELETLER]
    gecmis = [a for a in durum.get("iskeletler", []) if a in adlar]
    if gecmis:
        def _son_kullanim(ad: str) -> int:
            return max((i for i, a in enumerate(gecmis) if a == ad), default=-1)
        return min(ISKELETLER, key=lambda i: (_son_kullanim(i["ad"]), adlar.index(i["ad"])))
    try:
        sayac = len(json.loads(YUKLEME_LOGU.read_text(encoding="utf-8")))
    except Exception:
        sayac = datetime.utcnow().timetuple().tm_yday * 24 + datetime.utcnow().hour
    return ISKELETLER[sayac % len(ISKELETLER)]


def _gecmis_cumleler(durum: dict) -> list[str]:
    cikti: list[str] = []
    for s in durum.get("senaryolar", []):
        cikti += [c for c in s.get("cumleler", []) if isinstance(c, str)]
    return cikti


# ---------------------------------------------------------------------------
# İstek metni, çıktı ayrıştırma, kapılar
# ---------------------------------------------------------------------------
def _ozne(haber: dict) -> str:
    """Nesne adı: KONU paketinin 'ozne_ad' alanı (görünen ad; 'ozne' küçük harfli
    anahtardır), yoksa 'wiki_baslik'/'ozne', o da yoksa Wikipedia URL'sinin son parçası."""
    for alan in ("ozne_ad", "wiki_baslik", "ozne"):
        o = str(haber.get(alan) or "").replace("_", " ").strip()
        if o:
            return re.sub(r"\s*\((moon|planet|star|galaxy|spacecraft|dwarf planet)\)$", "", o, flags=re.I)
    try:
        from urllib.parse import unquote
        son = unquote(str(haber.get("url", "")).rstrip("/").rsplit("/", 1)[-1])
        if "wikipedia.org" in str(haber.get("url", "")) and son:
            return son.replace("_", " ").strip()
    except Exception:
        pass
    return ""


def _kelime_bandi(uzun: bool = False) -> tuple[int, int, int, int]:
    """(hedef_alt, hedef_ust, kapı_alt, kapı_ust) — söylenen kelime; modele söylenen
    uzunluk hedefidir. Asıl uzunluk kapısı kelimeyle değil TAHMİNİ SÜREYLE çalışır
    (_uzunluk_kapisi); buradaki kapı sınırları yalnız o kapı çalışmazsa kullanılır.
    ÖLÇÜM (19 Ara, 31 kırpılmış ses): 2,27-3,01 kelime/sn, medyan 2,57; sade/kısa
    sözcüklü yeni tarz metinlerde 2,9-3,0 → 30-35 sn için hedef 82-92 kelime.

    # 19 Ara (denetim): hedef DÜZ kelimeyle (modelin saydığı) ve 0,45 sn cümle arası durakla
    # yeniden ölçüldü. 6 gerçek Aria sesi (86-95 düz kelime) kırpılmış 34,95-41,94 sn çıktı;
    # medyan 0,42 sn/düz kelime → 30-35 sn = ~71-83 düz kelime. Hedef 70-80 (sayı yoğun
    # metinde alt uç); tavan 88. Kapı sınırları (yalnız süre kapısı çalışmazsa) söylenen kelime.
    Dönüş: (hedef_alt, hedef_ust, kapı_alt, kapı_ust)."""
    if uzun:
        return 100, 115, 95, 125
    return 70, 80, 55, 88


# 19 Ara — SÜRE TAHMİNİ. Kelime sayısı süreyi kötü öngörüyor: aynı ses ayarında
# kısa sözcüklü metin 3,0, uzun sözcüklü metin 2,3 kelime/sn okunuyor.
# ÖLÇÜM (31 gerçek kırpılmış ses; 29 eski senaryo + 2 yeni): en küçük kareler
#   süre ≈ 0,065 × harf + 0,68 × cümle + 0,33 × virgül     (harf = okunuş harfleri)
#   ortalama mutlak hata 0,54 sn, en büyük 1,42 sn (birini-dışarıda-bırak: 0,60 / 1,71)
#   aynı veride "kelime + cümle" modeli: 1,08 sn / 3,29 sn.
# Kırpılmamış seste her cümle arası ~0,78 sn, ses sonu ~0,66 sn daha uzundur (ölçülen
# durak medyanı 1,08 sn → 0,30 sn; son boşluk 0,96 → 0,30).
# Kısa taraf bilerek gevşek: 23-28 sn'lik taslak zarar değil (kısa video izlenmeyi
# düşürmüyor), yeniden üretim ise 1 Gemini çağrısı → yalnız "yumuşak" not olur,
# tek başına yeniden üretim sebebi SAYILMAZ. Uzun taraf serttir (45 sn üstü ölçümü).
SURE_KAPI_SN = (23.0, 37.0)     # tahmini süre bu aralığın dışındaysa taslak yeniden üretilir
SURE_YUMUSAK_ALT_SN = 28.0


_OKUNUS = [  # 19 Ara (denetim bulgu 28): TTS'in uzun okuduğu kısaltma/semboller (tahmin kısa kalıyordu)
    (re.compile(r"(\d)\s*[×x]\s*10\^?(\d+)"), r"\1 times ten to the \2"),
    (re.compile(r"\bkm/s\b"), "kilometers per second"), (re.compile(r"\bkm/h\b"), "kilometers per hour"),
    (re.compile(r"\bmph\b"), "miles per hour"), (re.compile(r"\bkm\b"), "kilometers"),
    (re.compile(r"°\s*C\b"), " degrees Celsius"), (re.compile(r"°\s*F\b"), " degrees Fahrenheit"),
    (re.compile(r"\bK\b(?=[\s.,;]|$)"), "kelvin"), (re.compile(r"%"), " percent"),
    (re.compile(r"\bAU\b"), "astronomical units"), (re.compile(r"\bly\b"), "light years"),
]


def _okunus(metin: str) -> str:
    for desen, yerine in _OKUNUS:
        metin = desen.sub(yerine, metin)
    return metin


def _tahmini_sure(metin: str, kirpilmis: bool = True) -> float:
    try:
        soz = kapi.soylenen_kelimeler(_okunus(metin))
    except Exception:
        soz = kapi.soylenen_kelimeler(metin)
    cumle = len(kapi.cumlelere_bol(metin)) or 1
    virgul = metin.count(",") + metin.count(":") + metin.count(";")
    # 19 Ara (denetim): cümle katsayısı 0,68 → 0,83 (durak hedefi 0,30 → 0,45: cümle başına
    # +0,15 sn). Ölçüm (6 gerçek ses, 0,45 kırpma): eski katsayıyla ortalama hata +1,12 sn
    # (hep kısa tahmin), en büyük +2,19. Kırpılmamış sesteki toplam değişmesin diye 0,78 → 0,63.
    sure = 0.065 * sum(len(w) for w in soz) + 0.83 * cumle + 0.33 * virgul
    if not kirpilmis:
        sure += 0.63 * (cumle - 1) + 0.66
    return sure


def _uzunluk_kapisi(senaryo: str) -> list[str]:
    """Uzunluk kapısı tahmini SÜREYLE çalışır; modele düzeltme kelime cinsinden söylenir."""
    kirp = SESSIZLIK_KIRP
    sure = _tahmini_sure(senaryo, kirp)
    # 19 Ara (denetim): modele DÜZ kelime sayısı söylenir (kendi saydığı); eskiden "söylenen
    # kelime" (tarihler/sayılar açılmış) söyleniyordu: model 89 yazmışken "99 words" deniyordu.
    n = len(senaryo.split())
    hiz = n / sure if sure > 0 else KELIME_HIZI_KIRPILMIS
    hedef = sum(HEDEF_SURE_SN) / 2
    if sure < SURE_KAPI_SN[0]:
        ek = max(5, round((hedef - sure) * hiz))
        return [f"LENGTH: the script is {n} words and would run about {sure:.0f} seconds; the target is "
                f"{HEDEF_SURE_SN[0]:.0f}-{HEDEF_SURE_SN[1]:.0f} seconds. Add about {ek} words: one more concrete "
                f"detail from the facts (no new numbers)."]
    if sure > SURE_KAPI_SN[1]:
        fazla = max(5, round((sure - hedef) * hiz))
        return [f"LENGTH: the script is {n} words and would run about {sure:.0f} seconds; the target is "
                f"{HEDEF_SURE_SN[0]:.0f}-{HEDEF_SURE_SN[1]:.0f} seconds. Cut about {fazla} words: drop the weakest sentence."]
    return []


def _senaryo_istegi(haber: dict, olgular: list[str], iskelet: dict, band: tuple) -> str:
    ozne = _ozne(haber)
    baslik = str(haber.get("baslik", "")).strip()
    satirlar = [f"TOPIC HEADLINE: {baslik}"]
    if ozne:
        satirlar.append(f"OBJECT NAME (use it from the second sentence on): {ozne}")
    if haber.get("url"):
        satirlar.append(f"Reference page (not readable by you): {haber['url']}")
    if olgular and str(haber.get("kanca") or "").strip():
        # KONU paketinin olgudan doğrulanmış açılış fikri (en çok 12 kelime, soru olabilir).
        satirlar.append(f"EDITOR'S HOOK IDEA (true, but may be too long or a question — "
                        f"compress it into your own opening): {str(haber['kanca']).strip()[:120]}")
    if olgular:
        satirlar.append("\nSOURCE FACTS (verified — the ONLY numbers and names you may use):")
        satirlar += [f"- {o}" for o in olgular]
        try:
            dogrulanmamis = kapi.sayi_kapisi(baslik, olgular, ozne)
        except Exception:
            dogrulanmamis = []
        if dogrulanmamis:
            satirlar.append(
                "WARNING: the headline contains figures that are NOT in SOURCE FACTS ("
                + "; ".join(d["ifade"] for d in dogrulanmamis[:4])
                + "). Treat them as wrong. Do not repeat them.")
    else:
        # Eski format (olgular alanı yok): eski davranış + sayısal iddiayı azaltan talimat.
        # 19 Ara (denetim, yönetici kararı): OLGUSUZ konuda sayı YOK. Eski talimat ("en çok iki
        # sayı, emin olduklarını") ölçümde 7 uydurma sayılı 100 kelimelik metni durduramadı ve
        # kapı kapalıydı. Artık sayı kapısı "hiç sayı yok" kipinde çalışır.
        satirlar.append(
            "\nNO SOURCE FACTS BLOCK is available for this topic, so NOTHING numeric can be "
            "verified. Therefore the script must contain NO numbers at all: no digits, no number "
            "words (except 'one' or 'two' used as ordinary words, like 'one side'), no dates, no "
            "'twice', 'double', 'half', 'dozens', 'millions'. Any figure in the headline is "
            "UNVERIFIED — do not repeat it. Describe scale with plain comparisons in words. "
            "Never invent a measurement.")
    satirlar.append(f"\nSTORY SHAPE — {iskelet['metin']}\n{ISKELET_ORTAK}")
    # 19 Ara (denetim): uzunluk kapıyla AYNI ölçüyle söylenir. Eski satır "82-92 words" diyordu;
    # 86-95 düz kelimelik 6 gerçek metnin Aria sesi (0,45 sn durakla kırpılmış) 34,9-41,9 sn çıktı (hedef 30-35, kapı 37).
    satirlar.append(f"\nLENGTH: {band[0]}-{band[1]} words in total (never above {band[3]}) — about "
                    f"{HEDEF_SURE_SN[0]:.0f}-{HEDEF_SURE_SN[1]:.0f} seconds when read aloud; numbers and "
                    f"dates are read as several words, so a script with many figures needs fewer words; "
                    f"at most 9 sentences. English only.")
    satirlar.append("Write the script now, in the OUTPUT FORMAT.")
    return "\n".join(satirlar)


_RE_HOOK_YAZI = re.compile(r"(?:^|\n)\W*ON[- ]?SCREEN\s+HOOK\s*:\s*(.*?)\s*(?=\n\s*\n|\n\W*(?:SCRIPT|ALT)|$)",
                           re.I | re.S)
HOOK_YAZI_AZAMI_KARAKTER = 30


def _hook_ayikla(ham: str) -> tuple[str, str]:
    """Model çıktısından 'ON-SCREEN HOOK:' alanını ayırır → (kalan_metin, hook_yazısı).

    # 19 Ara (denetim): montaj paketinin isteği — ilk saniyedeki büyük yazı için 2-5 kelime,
    # ≤30 karakter, ilk cümleyi tekrar etmeyen metin; senaryo çağrısının ÇIKTISINDA alan
    # olarak gelir (0 ek Gemini çağrısı). Alan yoksa '' (montaj özne adına düşer)."""
    m = _RE_HOOK_YAZI.search(ham or "")
    if not m:
        return ham or "", ""
    yazi = re.sub(r"\s+", " ", m.group(1)).strip().strip('"“”<>').strip()
    return (ham[:m.start()] + "\n" + ham[m.end():]).strip(), yazi


def _hook_yazisi_gecerli(yazi: str, senaryo: str, olgular: list[str], ozne: str) -> str:
    """Hook yazısı kurallara uyuyorsa yazının kendisi, değilse ''."""
    try:
        y = re.sub(r"[.!?…]+$", "", (yazi or "").strip())
        if not y or len(y) > HOOK_YAZI_AZAMI_KARAKTER or not 2 <= len(y.split()) <= 5:
            return ""
        ilk = (kapi.cumlelere_bol(senaryo) or [""])[0]
        if kapi._normal(y) == kapi._normal(ilk) or kapi._normal(y) in kapi._normal(ilk):
            return ""                                   # ilk cümleyi birebir tekrar ediyor
        if kapi.katalog_kodu_bul(y) or _sayi_denetle(y, olgular, ozne):
            return ""
        return y
    except Exception:
        return ""


def _sayi_denetle(metin: str, olgular: list[str], ozne: str) -> list:
    """Sayı kapısı; olgu bloğu YOKSA 'hiç sayı yok' kipinde (19 Ara denetim, yönetici kararı:
    olgusuz konuda model sayı uyduramasın). Eski hook_predictor imzası → eski davranış."""
    try:
        return kapi.sayi_kapisi(metin, olgular, ozne, sayisiz=not olgular)
    except TypeError:
        return kapi.sayi_kapisi(metin, olgular, ozne)


class SenaryoYokHatasi(RuntimeError):
    """Senaryo hiç üretilemedi (iki model de yanıt vermedi) — video yok, arıza değil."""


_RE_ALT_BASLIK = re.compile(r"\bALT(?:ERNATIVE|ERNATE)?\s+OPENINGS?\s*:?|\bALTERNATIVES?\s*:", re.I)


def _cikti_ayir(ham: str) -> tuple[str, list[str]]:
    """Model çıktısı → (senaryo, alternatif açılışlar). Başlık bulunamazsa tüm metin
    senaryodur (eski düz çıktı biçimi de çalışır)."""
    t = (ham or "").strip()
    t = re.sub(r"^```\w*\s*|\s*```$", "", t).strip()
    m = _RE_ALT_BASLIK.search(t)
    govde, alt = (t[:m.start()], t[m.end():]) if m else (t, "")
    govde = re.sub(r"^\W*SCRIPT\s*:?\s*", "", govde.strip(), flags=re.I)
    govde = re.sub(r"\s+", " ", govde).strip().strip('"“”').strip()
    alternatifler: list[str] = []
    for parca in re.split(r"(?:^|\s)(?:\d+[.)]|[-*•])\s+", alt):
        s = re.sub(r"\s+", " ", parca).strip().strip('"“”').strip()
        if s and 2 <= len(s.split()) <= 12:
            alternatifler.append(s if s[-1] in ".!?" else s + ".")
    return govde, alternatifler[:5]


def _acilis_sec(senaryo: str, alternatifler: list[str], ozne: str, olgular: list[str],
                ornekler: list[str]) -> str:
    """Ana açılış kapıdan geçmiyorsa modelin AYNI çağrıda verdiği alternatiflerden
    geçen ilkini takar — ek Gemini çağrısı harcamadan onarım."""
    cumleler = kapi.cumlelere_bol(senaryo)
    if len(cumleler) < 2 or not alternatifler:
        return senaryo
    eski, kalan = cumleler[0], " ".join(cumleler[1:])
    ornek_n = {kapi._normal(o) for o in list(ornekler) + list(kapi.ESKI_ORNEK_CUMLELER)}
    kotu = (kapi.acilis_kapisi(senaryo) or kapi._normal(eski) in ornek_n
            or _sayi_denetle(eski, olgular, ozne))
    if not kotu:
        return senaryo
    for alt in alternatifler:
        if kapi.acilis_kapisi(alt) or kapi._normal(alt) in ornek_n:
            continue
        if _sayi_denetle(alt, olgular, ozne):
            continue
        # Nesne adı yalnız eski açılıştaysa onu 2. cümle olarak koru (ad kaybolmasın).
        ad_kaybolur = bool(ozne) and ozne.lower() in eski.lower() and ozne.lower() not in kalan.lower()
        yeni = f"{alt} {eski} {kalan}" if ad_kaybolur else f"{alt} {kalan}"
        print(f"[seslendirici] Açılış alternatifle onarıldı (0 ek çağrı): '{eski}' → '{alt}'", flush=True)
        return yeni
    return senaryo


def _kapilar(senaryo: str, olgular: list[str], ozne: str, iskelet: dict, band: tuple,
             ornekler: list[str], gecmis: list[str]) -> dict:
    """Tüm deterministik kapılar. Her kapı ayrı korunur: biri patlarsa yalnız o atlanır."""
    sonuc = {"acilis": [], "kalip": [], "sayi": [], "kelime": [], "yumusak": [], "olgusuz": not olgular}
    try:
        sonuc["acilis"] = kapi.acilis_kapisi(senaryo)
    except Exception as h:
        print(f"[seslendirici] açılış kapısı çalışmadı ({str(h)[:80]}) — atlandı", flush=True)
    try:
        sonuc["kalip"] = kapi.kalip_kapisi(senaryo, ornekler, gecmis, soru_kapanis_serbest=iskelet["soru"])
    except Exception as h:
        print(f"[seslendirici] kalıp kapısı çalışmadı ({str(h)[:80]}) — atlandı", flush=True)
    try:
        sonuc["sayi"] = _sayi_denetle(senaryo, olgular, ozne)
    except Exception as h:
        print(f"[seslendirici] sayı kapısı çalışmadı ({str(h)[:80]}) — atlandı", flush=True)
    try:
        sonuc["kelime"] = _uzunluk_kapisi(senaryo)
    except Exception as h:
        print(f"[seslendirici] uzunluk kapısı çalışmadı ({str(h)[:80]}) — kelime sayısına dönüldü", flush=True)
        try:
            sonuc["kelime"] = kapi.kelime_kapisi(senaryo, band[2], band[3])
        except Exception:
            pass
    try:
        if kapi.dolgu_sayisi(senaryo) > 3:
            sonuc["yumusak"].append("STYLE: too many filler adjectives (massive/giant/cosmic...). Use each at most once.")
        tahmin = _tahmini_sure(senaryo, SESSIZLIK_KIRP)
        if SURE_KAPI_SN[0] <= tahmin < SURE_YUMUSAK_ALT_SN:
            sonuc["yumusak"].append(
                f"LENGTH: a little short (about {tahmin:.0f} seconds; target {HEDEF_SURE_SN[0]:.0f}-"
                f"{HEDEF_SURE_SN[1]:.0f}). Add one more concrete detail from the facts (no new numbers).")
        # (19 Ara denetim: olgusuz konuda sayı artık SERT kapıda — "hiç sayı yok" kipi)
    except Exception:
        pass
    return sonuc


def _sert_var(k: dict) -> bool:
    return bool(k["acilis"] or k["kalip"] or k["sayi"] or k["kelime"])


def _ceza(k: dict) -> int:
    return 100 * len(k["sayi"]) + 40 * len(k["kalip"]) + 30 * len(k["acilis"]) + 10 * len(k["kelime"]) + len(k["yumusak"])


def _geri_bildirim(k: dict, senaryo: str) -> str:
    """Reddedilen taslağa ÖZEL düzeltme talimatı.

    19 Ara HATA DÜZELTMESİ: eski döngüde kapı reddinde yazılan talimat `continue`
    sonrası tur başında yeniden atanan `ek` ile EZİLİYORDU; model "MAX 6 words"
    yerine eski "YOUR PREVIOUS HOOK WAS WEAK … MAX 8 words" metnini görüyordu
    (ölçüm: kapıyı geçemeyen 13 açılışın 11'i 7-8 kelime, yani 'MAX 8'e uymuş).
    Artık talimat yalnız burada, kapı sonuçlarından üretilir."""
    maddeler = list(k["acilis"]) + list(k["kalip"]) + list(k["kelime"])
    for s in k["sayi"]:
        if s.get("ad"):
            maddeler.append(f'NAME NOT IN SOURCE FACTS: "{s["ifade"]}" in "{s["cumle"]}" — use only names '
                            f"that appear in SOURCE FACTS (or the OBJECT NAME), or drop that sentence.")
        elif k.get("olgusuz"):
            maddeler.append(f'NUMBER IN A TOPIC WITHOUT SOURCE FACTS: "{s["ifade"]}" in "{s["cumle"]}" — '
                            f"this topic has no verified figures; say it without any number.")
        elif s.get("yon"):
            maddeler.append(f'CLAIM CONTRADICTS SOURCE FACTS: "{s["ifade"]}" in "{s["cumle"]}" — '
                            f"check the direction/comparison against the facts and fix it.")
        else:
            maddeler.append(
                f'NUMBER NOT IN SOURCE FACTS: "{s["ifade"]}" in "{s["cumle"]}" — use a figure '
                f"from the SOURCE FACTS block for that same property, or say it without any number.")
    maddeler += list(k["yumusak"])
    return (
        "\n\nYOUR PREVIOUS DRAFT WAS REJECTED BY AUTOMATIC CHECKS. Fix exactly these "
        "problems; keep everything that was fine; keep the same STORY SHAPE and OUTPUT FORMAT:\n"
        + "\n".join(f"- {m}" for m in maddeler)
        + f"\n\nPrevious draft:\n{senaryo}")


def _gemini_senaryo(istek: str, sicaklik: float, sistem: str | None = None) -> str:
    """Senaryo çağrısı — bridge'e 'senaryo' önceliğiyle (ana model payı korunur)."""
    sistem = SENARYO_SISTEM_PROMPTU if sistem is None else sistem
    try:
        return bridge.gemini_metin_uret(
            prompt=istek, sistem_promptu=sistem,
            sicaklik=sicaklik, max_token=2048, oncelik="senaryo")
    except TypeError:      # eski bridge imzası (oncelik yok) — aynı çağrı, önceliksiz
        return bridge.gemini_metin_uret(
            prompt=istek, sistem_promptu=sistem,
            sicaklik=sicaklik, max_token=2048)


def _kalip_temizle(senaryo: str, iskelet: dict) -> str:
    """Son çare (0 çağrı): hazır dolgu cümlesini ve şablon kapanışı metinden çıkar.
    Yalnız kısa, kendi başına duran cümleler silinir; içerik cümlesine dokunulmaz."""
    cumleler = kapi.cumlelere_bol(senaryo)
    if len(cumleler) < 4:
        return senaryo
    kalan: list[str] = []
    for i, c in enumerate(cumleler):
        kucuk = c.lower().replace("’", "'")
        dolgu = any(kp in kucuk for kp in kapi.ESKI_KALIPLAR) and len(c.split()) <= 7
        son = i == len(cumleler) - 1
        sablon_son = son and (re.match(r"^\W*would you\b", c, re.I)
                              or re.match(r"^\W*(which|what)\b.*\b(next|should we)\b", c, re.I)
                              or re.search(r"\b(subscribe|comment below)\b", c, re.I))
        if (dolgu or sablon_son) and i > 0:
            print(f"[seslendirici] Kalıp cümle metinden çıkarıldı: '{c}'", flush=True)
            continue
        kalan.append(c)
    return " ".join(kalan) if len(kalan) >= 3 else senaryo


# 19 Ara (denetim, yönetici kararı "~60 kelime"): onarım metni bunun altına düşüremez. 55 = yönetici
# eşiğinin yeni hedefe (70-80 düz kelime; eski 82-92) oranlanmışı; ~23 sn tahmini süreye denk.
ASGARI_KELIME_ONARIM = 55


def _korunan_cumleler(cumleler: list[str], ozne: str) -> set[int]:
    """Silinemez cümleler: açılış (0) ve nesneyi ADLANDIRAN tek cümle (adı başka yerde geçmiyorsa)."""
    korunan = {0} if cumleler else set()
    if ozne:
        adli = [i for i, c in enumerate(cumleler) if ozne.lower() in c.lower()]
        if len(adli) == 1:
            korunan.add(adli[0])
    return korunan


def _sayisiz_onar(senaryo: str, olgular: list[str], ozne: str, gemini: bool = True) -> str:
    """Sayı kapısını yeniden üretimde de geçemeyen taslak: sayılı cümleler TEK
    hedefli çağrıyla sayısız yeniden yazdırılır; yine geçmezse (ya da çağrı payı
    bittiyse: gemini=False) cümle silinir.

    # 19 Ara (denetim): silmenin TABANI yok idi — açılış ve nesneyi adlandıran cümle dahil
    # siliniyor; denetim (t_akis.py): eski kalıplı taslak 13 kelimeye (tahmini 5,6 sn), doğru
    # 101 kelimelik taslak 56 kelimeye (20 sn) inip "kabul edildi" ile yayına gidiyordu. Artık: açılış ve adlandıran cümle SİLİNMEZ; silme metni
    # ASGARI_KELIME_ONARIM'ın altına indirecekse silinmez. Silmeden önce TEK hedefli yeniden
    # yazım (çağrı payı varsa) denenir; o da tutmazsa metin DEĞİŞMEDEN döner ve
    # _SON_URETIM['kapi_tutmadi'] işaretlenir (çağıran en iyi taslağı kullanır)."""
    eksik = _sayi_denetle(senaryo, olgular, ozne)
    if not eksik:
        return senaryo
    cumleler = kapi.cumlelere_bol(senaryo)
    if not cumleler:
        return senaryo

    def _kalan_durum(cs: list[str]) -> tuple[list[int], bool]:
        bozuk = [i for i, c in enumerate(cs) if _sayi_denetle(c, olgular, ozne)]
        korunan = _korunan_cumleler(cs, ozne)
        kalan = " ".join(c for i, c in enumerate(cs) if i not in bozuk)
        silinebilir = (not (set(bozuk) & korunan)) and len(kalan.split()) >= ASGARI_KELIME_ONARIM
        return bozuk, silinebilir

    hedef = [i for i, c in enumerate(cumleler) if _sayi_denetle(c, olgular, ozne)
             or any(e["cumle"] == c.strip() for e in eksik)]
    # Hedefli yeniden yazım YALNIZ çağrı payı varsa (video başına en çok AZAMI_SENARYO_CAGRISI;
    # kota darboğaz — pay aşılmaz). Pay yoksa silme ya da (taban tutmazsa) en iyi taslak.
    try:
        if not gemini:
            raise RuntimeError("çağrı payı doldu")
        _SON_URETIM["hedefli_cagri"] = int(_SON_URETIM.get("hedefli_cagri", 0)) + 1
        istek = (
            "Rewrite each numbered sentence below so that it contains NO number of any kind "
            "(no digits, no number words, no 'twice', 'double', 'half', 'dozens', 'millions') and "
            "no name or comparison you are not sure of. "
            "Keep the meaning in plain qualitative words, keep it true, keep it about the same "
            "length, keep any name of the main object. Answer with one line per sentence in the form 'N: sentence'.\n\n"
            + "\n".join(f"{i + 1}: {cumleler[i]}" for i in hedef))      # 1'den numaralı
        # ayrı, kısa sistem talimatı: senaryo prompt'unun "SCRIPT: / ALT OPENINGS:" biçimi
        # burada istenmez (numaralı alternatifler cümle numarası sanılmasın)
        yanit = _gemini_senaryo(istek, 0.4, sistem=(
            "You edit single English sentences for a science voice-over. Follow the "
            "instruction exactly. Output only the requested numbered lines, nothing else."))
        for satir in yanit.splitlines():
            m = re.match(r"^\s*(\d+)\s*[:.)]\s*(.+)$", satir.strip())
            if m and int(m.group(1)) - 1 in hedef:
                sira = int(m.group(1)) - 1
                yeni = m.group(2).strip().strip('"“”')
                if yeni and not _sayi_denetle(yeni, olgular, ozne):
                    print(f"[seslendirici] Sayılı cümle sayısız yazıldı: '{cumleler[sira]}' → '{yeni}'", flush=True)
                    cumleler[sira] = yeni if yeni[-1] in ".!?" else yeni + "."
    except Exception as h:
        print(f"[seslendirici] sayısız yeniden yazım yapılamadı ({str(h)[:90]})", flush=True)
    bozuk, silinebilir = _kalan_durum(cumleler)
    if not bozuk:
        return " ".join(cumleler)
    if not silinebilir:
        # Hepsi silinemiyor: TABANI koruyarak silinebilecek kadarı silinir (korunan cümleler hariç,
        # en çok ihlal taşıyandan başlayarak); kalan doğrulanamayan cümleler kayda KAPI TUTMADI yazılır.
        # Yeniden yazılmış cümleler korunur (eskiden onarılan cümleler de atılıp ilk taslağa dönülüyordu).
        korunan = _korunan_cumleler(cumleler, ozne)
        sil: set[int] = set()
        for i in sorted((i for i in bozuk if i not in korunan),
                        key=lambda i: -len(_sayi_denetle(cumleler[i], olgular, ozne))):
            kalan = " ".join(c for j, c in enumerate(cumleler) if j not in sil | {i})
            if len(kalan.split()) >= ASGARI_KELIME_ONARIM:
                sil.add(i)
                print(f"[seslendirici] ⚠️ Doğrulanamayan sayı içeren cümle ÇIKARILDI: '{cumleler[i]}'", flush=True)
        kalanlar = [i for i in bozuk if i not in sil]
        print(f"[seslendirici] ⚠️ KAPI TUTMADI: {len(kalanlar)} doğrulanamayan cümle silinemedi (açılış/ad "
              f"cümlesi ya da metin {ASGARI_KELIME_ONARIM} kelimenin altına inerdi)", flush=True)
        _SON_URETIM.setdefault("kapi_tutmadi", []).append(
            "sayi: " + "; ".join(cumleler[i][:80] for i in kalanlar))
        return " ".join(c for j, c in enumerate(cumleler) if j not in sil)
    temiz: list[str] = []
    for i, c in enumerate(cumleler):
        if i in bozuk:
            print(f"[seslendirici] ⚠️ Doğrulanamayan sayı içeren cümle ÇIKARILDI: '{c}'", flush=True)
            continue
        temiz.append(c)
    return " ".join(temiz) if temiz else senaryo


def _fazlayi_kirp(senaryo: str, band: tuple) -> str:
    """Tüm denemelerden sonra hâlâ çok uzunsa (≥42 sn tahmini) ortadan cümle at."""
    cumleler = kapi.cumlelere_bol(senaryo)
    while len(cumleler) > 4 and _tahmini_sure(" ".join(cumleler), SESSIZLIK_KIRP) > 42:
        atilan = cumleler.pop(len(cumleler) - 2)
        print(f"[seslendirici] ⚠️ Süre tavanı için cümle atıldı: '{atilan}'", flush=True)
    return " ".join(cumleler)


def senaryo_uret(haber: dict) -> str:
    # FAZ 7 — 60 sn A/B: Pazartesi+Perşembe günlerinde 100-115 kelime uzun varyant
    # (~50-55 sn). Diğer günlerde standart (~30-35 sn).
    # Watch-time YPP için kritik — uzun varyant test sayar.
    # 19 Ara: UZUN_VARYANT_AKTIF=False (gerekçe ve ölçüm sabitin yanında).
    import datetime as _dt
    wd = _dt.datetime.utcnow().weekday()  # 0=Mon, 3=Thu
    hour = _dt.datetime.utcnow().hour
    # Uzun varyant: Pazartesi 12 UTC + Perşembe 16 UTC (haftada 2 video deneme)
    uzun_varyant = UZUN_VARYANT_AKTIF and ((wd == 0 and hour < 14) or (wd == 3 and 14 <= hour < 18))
    # FAZ 8: Çarşamba (DIALOG_GUN=2) — dialog formatı dene (ikili ses)
    dialog_varyant = (wd == DIALOG_GUN)

    band = _kelime_bandi(uzun_varyant)
    # FAIL-SOFT: hazırlık adımlarının her biri ayrı korunur; biri patlarsa o özellik
    # devre dışı kalır, senaryo yine üretilir.
    durum, iskelet, olgular, ozne, ornekler, gecmis = {}, ISKELETLER[0], [], "", [], []
    for ad, adim in (
            ("durum", lambda: _durum_oku()),
            ("iskelet", lambda: _iskelet_sec(durum)),
            ("olgular", lambda: kapi.olgu_satirlari(haber)),
            ("ozne", lambda: _ozne(haber)),
            ("ornekler", lambda: kapi.tirnakli_ornekler(SENARYO_SISTEM_PROMPTU, *(i["metin"] for i in ISKELETLER))),
            ("gecmis", lambda: _gecmis_cumleler(durum))):
        try:
            deger = adim()
        except Exception as h:
            print(f"[seslendirici] ⚠️ hazırlık adımı '{ad}' çalışmadı ({str(h)[:80]}) — atlandı", flush=True)
            continue
        if ad == "durum": durum = deger
        elif ad == "iskelet": iskelet = deger
        elif ad == "olgular": olgular = deger
        elif ad == "ozne": ozne = deger
        elif ad == "ornekler": ornekler = deger
        else: gecmis = deger
    print(f"[seslendirici] İskelet: {iskelet['ad']} · olgu satırı: {len(olgular)} · "
          f"hedef {band[0]}-{band[1]} kelime / {HEDEF_SURE_SN[0]:.0f}-{HEDEF_SURE_SN[1]:.0f} sn "
          f"(kapı: tahmini {SURE_KAPI_SN[0]:.0f}-{SURE_KAPI_SN[1]:.0f} sn)", flush=True)
    if not olgular:
        print("[seslendirici] ⚠️ haberler.json'da 'olgular' yok — sayı kapısı 'HİÇ SAYI YOK' kipinde "
              "(19 Ara denetim, yönetici kararı)", flush=True)

    try:
        temel_prompt = _senaryo_istegi(haber, olgular, iskelet, band)
    except Exception as h:
        print(f"[seslendirici] ⚠️ istek metni kurulamadı ({str(h)[:80]}) — yalın istek", flush=True)
        temel_prompt = (f"TOPIC HEADLINE: {haber.get('baslik', '')}\nReference: {haber.get('url', '')}\n"
                        f"Use at most TWO numbers, only ones you are certain of.\n"
                        f"STORY SHAPE — {iskelet['metin']}\nLENGTH: {band[0]}-{band[1]} words. English only.\n"
                        f"Write the script now, in the OUTPUT FORMAT.")
    if uzun_varyant:
        temel_prompt += (
            f"\n\nLONG-FORM VARIANT (test): aim for {band[0]}-{band[1]} words / ~50-55 sec.\n"
            f"Add 1-2 extra concrete details from the facts in the middle beats."
        )
    elif dialog_varyant:
        temel_prompt += (
            "\n\nDIALOG VARIANT (weekly test): write the script as a TWO-PERSON dialog.\n"
            f"Format STRICTLY:\n"
            f"  A: <line>\n"
            f"  B: <line>\n"
            f"  A: <line>\n"
            f"  ...\n"
            f"Roles: A = main narrator (curious, warm). B = reactive partner\n"
            f"  (surprised, asks short follow-ups: 'Wait, really?', 'How?', 'No way').\n"
            f"Keep the HOOK as A's first line (still max 5 words, truthful).\n"
            f"B's lines are SHORT (3-6 words).\n"
            f"Output ONLY the dialog lines."
        )

    # Eski döngünün tarihli notları (döngü 19 Ara'da yeniden yazıldı, notlar korunuyor):
    #   • "Çok kısa çıkarsa 1 kez daha dene + FAZ 8: Hook Predictor ile zayıf hook'u rejene"
    #   • "11 Ağu: hook kapısı (hook_predictor GEMINI_TASARRUF ile ölü olduğu için)"
    #   • "FAZ 8: Hook predictor" — skor artık hook_predictor.hook_puani (deterministik)
    # 19 Ara — KOTA: eski döngü her videoda 3 tam senaryo çağrısına kadar çıkıyordu
    # (ölçüm: 81 koşuda 109 'Hook kapısı RED' yeniden üretimi, 43/81'inde sonuç yine RED;
    # kelime tabanı da aynı döngüde çağrı yakıyordu). Yeni akış:
    #   1 çağrı = senaryo + 3 alternatif açılış → açılış onarımı çağrısız;
    #   yeniden üretim yalnız SERT kapı reddinde, reddin TAM gerekçesiyle, en çok 2 kez;
    #   toplam çağrı video başına en çok 3 (AZAMI_SENARYO_CAGRISI) — hedefli sayı onarımı dahil;
    #   kısa/uzun taslak tek başına yeniden üretim sebebi değil, bant dışıysa sebep.
    adaylar: list[tuple[int, int, str, dict]] = []
    hook_yazilari: dict[str, str] = {}
    _SON_URETIM.pop("kapi_tutmadi", None)
    _SON_URETIM.pop("hedefli_cagri", None)
    _SON_URETIM.pop("hook_yazisi", None)
    geri = ""
    cagri = 0
    for tur in range(1 + AZAMI_YENIDEN_URETIM):
        try:
            ham = _gemini_senaryo(temel_prompt + geri, 0.8 if tur == 0 else 0.7)
            cagri += 1
        except Exception as h:
            if not adaylar:
                # 19 Ara (denetim): iki model de yanıt vermedi (kota/ağ) → Traceback + kod 1 yerine
                # temiz "video yok" (main kod 5: slot açık, sonraki tetik telafi eder).
                # Programlama hatası (TypeError, NameError…) maskelenmez, yine yükselir.
                ag_ya_da_kota = (type(h).__module__.split(".")[0] in ("google", "httpx", "httpcore", "requests", "urllib3")
                                 or isinstance(h, (RuntimeError, ConnectionError, TimeoutError, OSError)))
                if ag_ya_da_kota and "API_KEY" not in str(h):     # anahtar yoksa yapılandırma hatası: sesli kalır
                    raise SenaryoYokHatasi(f"{type(h).__name__}: {str(h)[:160]}") from h
                raise
            print(f"[seslendirici] Yeniden üretim çağrısı başarısız ({str(h)[:90]}) — eldeki en iyi taslakla devam", flush=True)
            break
        if dialog_varyant:
            _SON_URETIM.update({"iskelet": iskelet["ad"], "cagri": cagri})
            return ham.strip('"').strip()
        try:
            ham, hook_ham = _hook_ayikla(ham)
            senaryo, alternatifler = _cikti_ayir(ham)
            if not senaryo:
                raise ValueError("boş senaryo")
            senaryo = _acilis_sec(senaryo, alternatifler, ozne, olgular, ornekler)
            k = _kapilar(senaryo, olgular, ozne, iskelet, band, ornekler, gecmis)
        except Exception as h:
            # FAIL-SOFT: yeni ayrıştırma/kapı kodu patlarsa ham metin kapısız kabul edilir.
            print(f"[seslendirici] ⚠️ kapı kodu hata verdi ({str(h)[:100]}) — taslak kapısız kabul edildi", flush=True)
            _SON_URETIM.update({"iskelet": iskelet["ad"], "cagri": cagri})
            return re.sub(r"\s+", " ", re.sub(r"^\W*SCRIPT\s*:?", "", (ham or "").split("ALT OPENINGS")[0], flags=re.I)).strip().strip('"')
        adaylar.append((_ceza(k), tur, senaryo, k))
        hook_yazilari[senaryo] = hook_ham
        puan, neden = kapi.hook_puani(senaryo)
        print(f"[seslendirici] Taslak {tur + 1}: {kapi.kelime_say(senaryo)} kelime (tahmini "
              f"{_tahmini_sure(senaryo, SESSIZLIK_KIRP):.1f} sn) · Hook skor: {puan}/10 — {neden[:80]}", flush=True)
        if not _sert_var(k):
            break
        for ad in ("acilis", "kalip", "sayi", "kelime"):
            for s in k[ad]:
                metin = s if isinstance(s, str) else f"sayı olgu bloğunda yok: {s['ifade']}"
                print(f"[seslendirici] Kapı RED ({ad}): {metin[:150]}", flush=True)
        if tur >= 1 and k["sayi"] and not (k["acilis"] or k["kalip"] or k["kelime"]):
            # Yeniden üretilen taslakta TEK sorun olgu dışı sayıysa 3. tam üretim yerine
            # hedefli "bu cümleyi sayısız yaz" çağrısı yapılır (daha ucuz, daha kesin).
            break
        if tur < AZAMI_YENIDEN_URETIM:
            print("[seslendirici] → yeniden üretiliyor (gerekçeli)", flush=True)
            geri = _geri_bildirim(k, senaryo)

    _, _, senaryo, k = min(adaylar, key=lambda a: (a[0], a[1]))
    en_iyi, en_iyi_k = senaryo, k
    if _sert_var(k):
        # Son çare onarımlar — sonsuz döngü yok, en çok 1 hedefli çağrı (yalnız sayı için).
        # 19 Ara (denetim, yönetici kararı): TABAN. Her onarım adımından sonra metin ölçülür;
        # adım metni kısaltıyorsa (< ASGARI_KELIME_ONARIM düz kelime ya da tahmini süre < kapı alt
        # sınırı) ya da nesne adını düşürüyorsa O ADIM UYGULANMAZ (önceki hal korunur) ve kayda
        # "KAPI TUTMADI" yazılır. Ölçüm (denetçi t_akis.py): eski kod 13 kelime / 5,6 sn'lik metni
        # "kabul edildi" ile sese veriyordu.
        def _kisa(m: str) -> bool:
            try:
                return (len(m.split()) < ASGARI_KELIME_ONARIM
                        or _tahmini_sure(m, SESSIZLIK_KIRP) < SURE_KAPI_SN[0]
                        or (bool(ozne) and ozne.lower() in en_iyi.lower() and ozne.lower() not in m.lower()))
            except Exception:
                return False

        def _adim(ad: str, yeni: str) -> None:
            nonlocal senaryo
            if yeni == senaryo:
                return
            if _kisa(yeni) and len(yeni.split()) < len(senaryo.split()):
                print(f"[seslendirici] ⚠️ KAPI TUTMADI: '{ad}' onarımı metni {len(yeni.split())} kelimeye "
                      f"indirecekti (taban {ASGARI_KELIME_ONARIM}) → bu adım uygulanmadı", flush=True)
                _SON_URETIM.setdefault("kapi_tutmadi", []).append(
                    f"{ad} onarimi kisaltacakti ({len(yeni.split())} kelime) -> uygulanmadi")
                return
            senaryo = yeni

        try:
            if k["kalip"]:
                _adim("kalip", _kalip_temizle(senaryo, iskelet))
            if _sayi_denetle(senaryo, olgular, ozne):
                # video başına en çok AZAMI_SENARYO_CAGRISI çağrı: pay bittiyse çağrısız onarım
                hedefli = cagri < AZAMI_SENARYO_CAGRISI
                once_h = int(_SON_URETIM.get("hedefli_cagri", 0))
                _adim("sayi", _sayisiz_onar(senaryo, olgular, ozne, gemini=hedefli))
                cagri += int(_SON_URETIM.get("hedefli_cagri", 0)) - once_h
            _adim("uzunluk", _fazlayi_kirp(senaryo, band))
            k = _kapilar(senaryo, olgular, ozne, iskelet, band, ornekler, gecmis)
        except Exception as h:
            print(f"[seslendirici] son çare onarım hata verdi ({str(h)[:90]}) — taslak olduğu gibi", flush=True)
        for ad in ("acilis", "kalip", "sayi", "kelime"):
            for s in k[ad]:
                metin = s if isinstance(s, str) else f"olgu bloğunda karşılığı yok: {s['ifade']}"
                print(f"[seslendirici] ⚠️ KAPI TUTMADI ({ad}) — son denemede de geçilemedi: {metin[:130]}", flush=True)
                _SON_URETIM.setdefault("kapi_tutmadi", []).append(f"{ad}: {metin[:120]}")
    _SON_URETIM.update({"iskelet": iskelet["ad"], "cagri": cagri})
    try:
        hy = _hook_yazisi_gecerli(hook_yazilari.get(en_iyi, "") or next(
            (v for v in hook_yazilari.values() if v), ""), senaryo, olgular, ozne)
        if hy:
            _SON_URETIM["hook_yazisi"] = hy
    except Exception:
        pass
    print(f"[seslendirici] Senaryo için Gemini çağrısı: {cagri}", flush=True)
    return senaryo


def senaryoyu_denetlet(senaryo: str, haber: dict) -> str:
    band = _kelime_bandi()
    baglam = (
        f"Bu metin ~30-35 saniyelik YouTube Shorts seslendirme senaryosu (uzay/astronomi).\n"
        f"Haber: {haber['baslik']}\n"
        f"Kaynak: {haber['url']}\n"
        f"Hedef: {band[0]}-{band[1]} İngilizce kelime. ASLA uzatma — kısa = yüksek "
        f"tamamlanma oranı (en kritik Shorts sinyali). {band[3]} kelimeyi aşan "
        f"revize KABUL EDİLEMEZ. İlk cümle en çok 5 kelime ve katalog kodu içermez; "
        f"metne yeni SAYI ekleme; dil İngilizce kalmalı."
    )
    try:
        rapor = bridge.metin_onay_iste(senaryo, baglam=baglam)
    except Exception as h:
        # 19 Ara: opsiyonel editör çağrısı (kota/ağ) koşuyu öldürmesin; kayıt dürüst kalsın.
        print(f"[seslendirici] Metin denetimi → DENETLENMEDI: çağrı yapılamadı ({str(h)[:90]})", flush=True)
        return senaryo.strip()
    print(f"[seslendirici] Metin denetimi → {rapor['karar']}: {rapor['ozet']}")
    if rapor.get("iyilestirmeler"):
        for i in rapor["iyilestirmeler"]:
            print(f"  ↪ {i}")
    revize = str(rapor.get("revize_metin", senaryo) or senaryo).strip()
    if revize == senaryo.strip():
        return revize
    # 19 Ara: editör revizesi deterministik kapıları BOZAMAZ (açılışı uzatma, sayı ekleme).
    try:
        olgular, ozne = kapi.olgu_satirlari(haber), _ozne(haber)
        def _ihlal(m: str) -> int:
            return (len(kapi.acilis_kapisi(m)) + len(_sayi_denetle(m, olgular, ozne))
                    + len(_uzunluk_kapisi(m)))
        if _ihlal(revize) > _ihlal(senaryo):
            print("[seslendirici] Revize kapıları bozuyor → taslak korundu", flush=True)
            return senaryo.strip()
    except Exception:
        pass
    return revize


# ═══════════════════════════════════════════════════════════════════════════
# ALTYAZI (ASS)
# ═══════════════════════════════════════════════════════════════════════════
_STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "to", "of", "in", "on",
    "at", "for", "and", "or", "but", "it", "its", "this", "that", "with",
    "as", "by", "be", "has", "have", "had", "you", "your", "can", "will",
    "just", "not", "no", "now", "so", "we", "they", "he", "she", "i",
    "from", "up", "out", "if", "all", "do", "does", "did", "what", "why",
}

# 19 Ara — ALTYAZI STİLİ. ÖLÇÜM (yayındaki kare, 720×1280): yazı yüksekliği ekranın
# %2,0'si, konum üstten %83,7-85,7 (Shorts arayüzünün başlık/kanal şeridinin içinde).
# Yeni: Anton 128 (montaj fonts/Anton-Regular.ttf + fontsdir verir; font bulunamazsa
# libass yedek fonta düşer, satır kendiliğinden kırılır), blok merkezi ekran
# yüksekliğinin %65'i, sağda Shorts düğme sütunu için 170 px boşluk, 2-3 kelimelik
# bloklar, kalın dış çizgi. Tamamı BÜYÜK HARF, ana kelime sarı.
ALTYAZI_FONT = "Anton"
# ÖLÇÜM (19 Ara, ffmpeg+libass ile siyah 1080×1920'e gerçek yakma, 29 senaryonun en
# geniş 8 bloğu): punto 128'de büyük harf yüksekliği 72 px (ekranın %3,8'i; eski %2,0),
# en geniş 16 karakterlik blok 570 px (güvenli alan 840 px), blok merkezi %65,5.
# Punto 96'da harf 60 px kalıyordu (Anton dar bir font) → 128 seçildi.
# Font klasörü verilmezse (yedek font) aynı bloklar iki satıra kırılıyor, taşma yok.
ALTYAZI_PUNTO = 128
ALTYAZI_SOL = 70                 # MarginL
ALTYAZI_SAG = 170                # MarginR — beğen/yorum/paylaş sütunu
ALTYAZI_X = (ALTYAZI_SOL + 1080 - ALTYAZI_SAG) // 2      # 490: güvenli alanın ortası
ALTYAZI_Y = 1250                 # 1920'nin %65,1'i (blok MERKEZİ)
ALTYAZI_MAX_KARAKTER = 16
ALTYAZI_MAX_KELIME = 3


def _ass_zaman(ms: float) -> str:
    """ASS zaman formatı: H:MM:SS.cc (centisecond)."""
    toplam = int(ms)
    sn, msec = divmod(toplam, 1000)
    saat, sn = divmod(sn, 3600)
    dk, sn = divmod(sn, 60)
    return f"{saat:d}:{dk:02d}:{sn:02d}.{msec // 10:02d}"


def _vurgu_kelime(kelimeler: list[str]) -> int:
    """Bloktaki en güçlü kelimenin index'i: en uzun stopword-olmayan."""
    en_iyi, en_uzun = 0, -1
    for i, k in enumerate(kelimeler):
        sade = "".join(c for c in k.lower() if c.isalnum())
        if sade in _STOPWORDS:
            continue
        if len(sade) > en_uzun:
            en_uzun, en_iyi = len(sade), i
    return en_iyi


def _ass_baslik() -> str:
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        # WrapStyle 0: smart wrap (uzun satırı otomatik kırar — taşma yasak)
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        # Eski: Arial Black 56, MarginV 260, alt-orta (Font 64 → 56, Margin L/R 60 → 80
        # taşma düzeltmeleri korunarak yeni ölçülere taşındı). Alignment 5 = orta-orta;
        # dikey konum her satırdaki \pos ile verilir (5'te MarginV dikkate alınmaz).
        f"Style: Pop,{ALTYAZI_FONT},{ALTYAZI_PUNTO},&H00FFFFFF,&H000000FF,&H00000000,&H96000000,"
        f"0,0,0,0,100,100,1,0,1,7,3,5,{ALTYAZI_SOL},{ALTYAZI_SAG},0,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
    )


def _gorunen(kelime: str) -> str:
    """Ekranda görünecek biçim: BÜYÜK HARF, kenar noktalaması atılmış."""
    return kelime.strip("\"“”‘’'()[]{}.,;:…").upper().replace("{", "").replace("}", "")


def _blok_satiri(bas_ms: float, bit_ms: float, kelimeler: list[str]) -> str | None:
    SARI = r"{\c&H0000FFFF&}"
    BEYAZ = r"{\c&H00FFFFFF&}"
    # Captacity-tarzı pop: ilk 140 ms'de hafif büyü-küçül, hızlı fade-in.
    giris = (rf"{{\an5\pos({ALTYAZI_X},{ALTYAZI_Y})\fad(50,0)"
             r"\t(0,70,\fscx108\fscy108)\t(70,140,\fscx100\fscy100)}")
    vi = _vurgu_kelime(kelimeler)
    parcalar = []
    for i, w in enumerate(kelimeler):
        g = _gorunen(w)
        if not g:
            continue
        if i == vi:
            # ana kelime: sarı + biraz daha büyük
            parcalar.append(rf"{SARI}{{\fscx112\fscy112}}{g}{{\fscx100\fscy100}}{BEYAZ}")
        else:
            parcalar.append(g)
    if not parcalar:
        return None      # görünür kelime yok (yalnız noktalama)
    return (f"Dialogue: 0,{_ass_zaman(bas_ms)},{_ass_zaman(bit_ms)},Pop,,0,0,0,,"
            f"{giris}{' '.join(parcalar)}")


def _akilli_grupla(kelimeler: list[str]) -> list[list[str]]:
    """Karakter sayısına göre grup oluştur — uzun kelime taşmasın; en çok 3 kelime."""
    gruplar: list[list[str]] = []
    mevcut: list[str] = []
    mevcut_uzunluk = 0
    for k in kelimeler:
        if len(k) >= ALTYAZI_MAX_KARAKTER:
            if mevcut:
                gruplar.append(mevcut); mevcut = []; mevcut_uzunluk = 0
            gruplar.append([k]); continue
        yeni = mevcut_uzunluk + len(k) + (1 if mevcut else 0)
        if (yeni > ALTYAZI_MAX_KARAKTER or len(mevcut) >= ALTYAZI_MAX_KELIME) and mevcut:
            gruplar.append(mevcut); mevcut = [k]; mevcut_uzunluk = len(k)
        else:
            mevcut.append(k); mevcut_uzunluk = yeni
    if mevcut: gruplar.append(mevcut)
    # tek kelimelik kuyruk kalmasın: 3+1 → 2+2
    if len(gruplar) >= 2 and len(gruplar[-1]) == 1 and len(gruplar[-2]) == 3:
        tasinan = gruplar[-2].pop()
        if len(tasinan) + 1 + len(gruplar[-1][0]) <= ALTYAZI_MAX_KARAKTER:
            gruplar[-1].insert(0, tasinan)
        else:
            gruplar[-2].append(tasinan)
    return gruplar


def _kelime_hizala(cues: list[tuple[int, int, str]], metin: str) -> list[dict]:
    """Kelime cue'larını özgün metne hizalar: bitişik öbekleri birleştirir
    ('J318' '.' '5-22' → 'J318.5-22'), cümle/yan cümle sonlarını işaretler."""
    belirtecler: list[dict] = []
    konum = 0
    kucuk = metin.replace("’", "'")
    for of, du, yazi in cues:
        t = (yazi or "").replace("’", "'")
        if not t.strip():
            continue
        idx = kucuk.find(t, konum)
        if idx == -1 or idx - konum > 40:
            idx_i = kucuk.lower().find(t.lower(), konum)
            idx = idx_i if (idx_i != -1 and idx_i - konum <= 40) else -1
        if idx == -1:
            ara = " "
        else:
            ara = kucuk[konum:idx]
            konum = idx + len(t)
        if belirtecler and ara == "" and idx != -1:
            belirtecler[-1]["yazi"] += t
            belirtecler[-1]["bit"] = (of + du) / 10000.0
            continue
        if belirtecler:
            if re.search(r"[.!?…]", ara):
                belirtecler[-1]["cumle_sonu"] = True
            elif re.search(r"[,;:—–]| - ", ara):
                belirtecler[-1]["yan_sonu"] = True
        belirtecler.append({"yazi": t, "bas": of / 10000.0, "bit": (of + du) / 10000.0,
                            "cumle_sonu": False, "yan_sonu": False})
    if belirtecler:
        belirtecler[-1]["cumle_sonu"] = True
    # yalnız noktalamadan oluşan öbekleri at (". " tek başına cue olabiliyor)
    return [b for b in belirtecler if re.search(r"[A-Za-z0-9]", b["yazi"])]


def _kelime_bloklari(cues: list[tuple[int, int, str]], metin: str) -> list[tuple[float, float, list[str]]]:
    """Kelime zamanlarından 2-3 kelimelik bloklar: (bas_ms, bit_ms, kelimeler)."""
    bel = _kelime_hizala(cues, metin)
    bloklar: list[tuple[float, float, list[str]]] = []
    mevcut: list[dict] = []

    def _kapat() -> None:
        if mevcut:
            bloklar.append((mevcut[0]["bas"], mevcut[-1]["bit"], [b["yazi"] for b in mevcut]))
            mevcut.clear()

    for i, b in enumerate(bel):
        uzunluk = sum(len(x["yazi"]) for x in mevcut) + len(mevcut) + len(b["yazi"])
        if mevcut and (uzunluk > ALTYAZI_MAX_KARAKTER or len(mevcut) >= ALTYAZI_MAX_KELIME
                       or b["bas"] - mevcut[-1]["bit"] > 350):
            _kapat()
        mevcut.append(b)
        sonraki = bel[i + 1] if i + 1 < len(bel) else None
        if b["cumle_sonu"] or b["yan_sonu"]:
            _kapat()          # blok cümle/virgül sınırını aşmaz ("JUPITER, IT" tek blokta olmaz)
        elif (len(mevcut) == 2 and sonraki is not None and i + 2 < len(bel)
              and not sonraki["cumle_sonu"] and bel[i + 2]["cumle_sonu"]
              and len(sonraki["yazi"]) + 1 + len(bel[i + 2]["yazi"]) <= ALTYAZI_MAX_KARAKTER):
            _kapat()      # 3+1 yerine 2+2: cümlenin son kelimesi tek başına kalmasın
    _kapat()
    # bitişler: sıradaki blok hemen geliyorsa ona kadar ekranda kal; durak varsa az bekle
    duzgun: list[tuple[float, float, list[str]]] = []
    for i, (bas, bit, kel) in enumerate(bloklar):
        if i + 1 < len(bloklar):
            sonraki_bas = bloklar[i + 1][0]
            bit = sonraki_bas if sonraki_bas - bit <= 300 else bit + 120
            bit = min(max(bit, bas + 250), max(sonraki_bas, bas + 1))   # asla sıradaki bloğa taşmaz
        else:
            bit = max(bit + 200, bas + 250)
        duzgun.append((bas, bit, kel))
    return duzgun


def _karaoke_ass(cues: list[tuple[int, int, str]], grup: int = 3, metin: str | None = None,
                 kelime_duzeyi: bool = False) -> str:
    """
    Captacity-tarzı animasyonlu viral altyazı (Captacity repo mantığı, kendi
    implementasyonumuz — ek bağımlılık yok).
    - 2-3 kelimelik hızlı bloklar
    - Her bloğa POP animasyonu (\\t ile scale büyüt-küçült)
    - Hızlı fade-in (\\fad)
    - Ana kelime SARI + büyütülmüş scale
    - Kalın siyah outline + gölge (sessiz izleyene maksimum okunabilirlik)

    19 Ara: kelime_duzeyi=True ise cue'lar edge-tts WordBoundary zamanlarıdır ve
    bloklar GERÇEK kelime zamanlarıyla yerleşir. ÖLÇÜM: cümle cue'sunun süresi
    cümle sonundaki ~1 sn sessizliği de kapsıyor ("…drifts entirely alone." cue'su
    6,10 sn, konuşma 5,24 sn'de bitiyor); kelime sayısıyla orantılanan bloklar bu
    yüzden kayıyordu. kelime_duzeyi=False (cümle cue'su) eski orantılı yoldur.
    """
    satirlar: list[str] = []

    if kelime_duzeyi and metin:
        try:
            for bas, bit, kel in _kelime_bloklari(cues, metin):
                satir = _blok_satiri(bas, bit, kel)
                if satir:
                    satirlar.append(satir)
        except Exception as h:
            print(f"[seslendirici] kelime-düzeyi altyazı kurulamadı ({str(h)[:80]}) → orantılı yol", flush=True)
            satirlar = []
        if satirlar:
            return _ass_baslik() + "\n".join(_cakismalari_kirp(satirlar)) + "\n"

    # 🔴 15 Eyl — ÜST ÜSTE BİNEN ALTYAZI. Emre: "Yazılar üst üste binmiş."
    # Sebep: grup süreleri cue'nun kendi `duration`'ından pay ediliyordu ama BİR
    # SONRAKİ cue'nun başlangıcı hesaba katılmıyordu. edge-tts artık yalnız
    # SentenceBoundary döndürüyor (WordBoundary YOK — canlı test: 2 cümle → 2 cue),
    # cümle süresi gerçek konuşmayla birebir örtüşmeyince satırlar üst üste bindi.
    # Üretimden sonra zamanlar kırpılıyor: hiçbir satır bir sonrakinin başlangıcını
    # geçemez. Gerçek metinle test: 1/10 çakışma → 0/10.
    # (19 Ara notu: 7.4.x'te WordBoundary `boundary=` parametresiyle istenebiliyor;
    # istenmezse varsayılan yine SentenceBoundary — bu dal o durumda çalışır.)
    for offset, duration, cue_metin in cues:
        kelimeler = [k for k in cue_metin.split() if _gorunen(k)]
        if not kelimeler:
            continue
        gruplar = _akilli_grupla(kelimeler)
        toplam = len(kelimeler)
        baslangic = offset
        for g in gruplar:
            pay = duration * (len(g) / toplam)
            bit = baslangic + pay
            satir = _blok_satiri(baslangic / 10000.0, bit / 10000.0, g)
            if satir:
                satirlar.append(satir)
            baslangic = bit
    satirlar = _cakismalari_kirp(satirlar)
    return _ass_baslik() + "\n".join(satirlar) + "\n"


def _cakismalari_kirp(satirlar: list[str]) -> list[str]:
    """Ardışık Dialogue satırlarının zamanlarını çakışmayacak şekilde kırp.
    Bir satır bir sonrakinin başlangıcını geçemez; en az 0,25 sn ekranda kalır."""
    def _sn(t: str) -> float:
        h, d, sn = t.split(":")
        return int(h) * 3600 + int(d) * 60 + float(sn)

    def _ass(x: float) -> str:
        x = max(x, 0.0)
        h = int(x // 3600); d = int((x % 3600) // 60); sn = x - h * 3600 - d * 60
        return f"{h}:{d:02d}:{sn:05.2f}"

    ayrik = []
    for l in satirlar:
        p = l.split(",", 4)
        ayrik.append([p[0], _sn(p[1]), _sn(p[2]), p[3], p[4]])
    for i in range(len(ayrik) - 1):
        if ayrik[i][2] > ayrik[i + 1][1]:
            ayrik[i][2] = max(ayrik[i + 1][1], ayrik[i][1] + 0.25)
    return [f"{a[0]},{_ass(a[1])},{_ass(a[2])},{a[3]},{a[4]}" for a in ayrik]


def _dialog_mu(metin: str) -> bool:
    """Senaryo 'A:' / 'B:' formatında mı?"""
    satirlar = [s.strip() for s in metin.splitlines() if s.strip()]
    a_b_satir = sum(1 for s in satirlar if s.startswith(("A:", "B:")))
    return a_b_satir >= 3


def _dialog_parse(metin: str) -> list[tuple[str, str]]:
    """[(speaker, text), ...] döner."""
    out = []
    for satir in metin.splitlines():
        satir = satir.strip()
        if not satir: continue
        if satir.startswith("A:"):
            out.append(("A", satir[2:].strip()))
        elif satir.startswith("B:"):
            out.append(("B", satir[2:].strip()))
    return out


async def _tts_tek_segment(metin: str, voice: str) -> tuple[bytes, list]:
    """Bir segmenti edge-tts ile sesli yap. Audio bytes + cues döner."""
    import asyncio as _aio
    son_hata = None
    for deneme in range(3):
        try:
            iletisim = edge_tts.Communicate(text=metin, voice=voice, rate=HIZ, pitch=PERDE, volume=SES_SEVIYESI)
            audio = bytearray()
            cues = []
            async for chunk in iletisim.stream():
                if chunk["type"] == "audio":
                    audio.extend(chunk["data"])
                elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                    cues.append((chunk["offset"], chunk["duration"], chunk["text"]))
            if audio and cues: return bytes(audio), cues
            raise RuntimeError("boş audio")
        except Exception as h:
            son_hata = h
            await _aio.sleep(min(2 ** (deneme + 2), 30))
    raise RuntimeError(f"TTS fail: {son_hata}")


async def _seslendir_dialog_async(metin: str, mp3_yolu: Path, ass_yolu: Path):
    """Dialog formatı için 2 sesle render et."""
    parcalar = _dialog_parse(metin)
    if not parcalar:
        # Parse fail → standart mod
        return await _seslendir_async(metin, mp3_yolu, ass_yolu)

    print(f"[seslendirici] DIALOG modu — {len(parcalar)} parça (A={SES} B={SES_IKINCI})")
    tum_cues = []
    audio_parcalar = []
    offset_ms = 0
    for speaker, txt in parcalar:
        voice = SES if speaker == "A" else SES_IKINCI
        audio, cues = await _tts_tek_segment(txt, voice)
        # Cues'leri offset'le kaydır
        for of, du, te in cues:
            tum_cues.append((of + offset_ms, du, te))
        audio_parcalar.append(audio)
        # En son cue'nun bitiş zamanı
        if cues:
            son = cues[-1]
            offset_ms += son[0] + son[1] + 200  # 200ms boşluk arası
        # Aralarda kısa silence ekle
        import io
        audio_parcalar.append(b"")  # placeholder

    # Audio dosyalarını birleştir + 200ms silence
    with open(mp3_yolu, "wb") as f:
        for ap in audio_parcalar:
            if ap: f.write(ap)
    if not tum_cues:
        raise RuntimeError("dialog cues boş")
    ass_yolu.write_text(_karaoke_ass(tum_cues), encoding="utf-8")
    print(f"   ↳ Dialog MP3 yazıldı, {len(tum_cues)} cue")
    return None


async def _edge_cue_al(metin: str) -> tuple[list, int]:
    """edge-tts'ten SADECE kelime cue'larını al (ses atılır). (cues, toplam_tick)."""
    iletisim = edge_tts.Communicate(text=metin, voice=SES, rate="+0%",
                                    pitch="+0Hz", volume=SES_SEVIYESI)
    cues: list[tuple[int, int, str]] = []
    async for chunk in iletisim.stream():
        if chunk["type"] in ("WordBoundary", "SentenceBoundary"):
            cues.append((chunk["offset"], chunk["duration"], chunk["text"]))
    toplam = (cues[-1][0] + cues[-1][1]) if cues else 0
    return cues, toplam


async def _gemini_tts_dene(metin: str, mp3_yolu: Path, ass_yolu: Path) -> list | None:
    """9 Tem: Ana ses Gemini TTS (Leda, doğal). Altyazı zamanlaması edge cue'larından
    Leda süresine ÖLÇEKLENİR. Başarılıysa cue listesi; değilse None → edge-tts fallback.
    (19 Ara: ASS'i artık ortak yol yazar; bu işlev yalnız cue döndürür.)"""
    try:
        import gemini_tts
    except ImportError:
        return None
    try:
        import asyncio as _aio
        sure_sn = await _aio.to_thread(gemini_tts.seslendir, metin, mp3_yolu)
        if not sure_sn:
            return None
        gemini_tick = int(sure_sn * 10_000_000)
        cues, edge_tick = await _edge_cue_al(metin)
        if not cues or edge_tick <= 0:
            kelimeler = metin.split()
            if not kelimeler:
                return None
            adim = gemini_tick / len(kelimeler)
            cues = [(int(i * adim), int(adim), k) for i, k in enumerate(kelimeler)]
        else:
            o = gemini_tick / edge_tick
            cues = [(int(of * o), int(du * o), te) for (of, du, te) in cues]
        print(f"[seslendirici] Gemini TTS (Leda) ✓ — {sure_sn:.1f}sn, "
              f"{len(cues)} cue (edge'den ölçekli)", flush=True)
        return cues
    except Exception as h:
        print(f"[seslendirici] Gemini TTS hata: {str(h)[:140]} → edge-tts", flush=True)
        return None


async def _edge_seslendir(metin: str, mp3_yolu: Path) -> tuple[list, bool]:
    """edge-tts ile MP3 yazar; (cues, kelime_duzeyi) döner.

    19 Ara: önce kelime zaman damgaları istenir (edge-tts ≥7.4 `boundary=`
    parametresi; ses aynı — ölçüm: iki cümle-modu üretimi arasındaki örnek farkı
    46,3, cümle↔kelime modu arasındaki 43,8; yani fark yalnız servis gürültüsü).
    Parametre yoksa (eski sürüm) ya da kelime cue'su gelmezse eski cümle yolu."""
    def _iletisim(sinir: str | None):
        ortak = dict(text=metin, voice=SES, rate=HIZ, pitch=PERDE, volume=SES_SEVIYESI)
        if sinir:
            try:
                return edge_tts.Communicate(boundary=sinir, **ortak)
            except TypeError:
                pass
        return edge_tts.Communicate(**ortak)

    for sinir in ("WordBoundary", None):
        kelime_cue: list[tuple[int, int, str]] = []
        cumle_cue: list[tuple[int, int, str]] = []
        with open(mp3_yolu, "wb") as ses:
            async for chunk in _iletisim(sinir).stream():
                if chunk["type"] == "audio":
                    ses.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    kelime_cue.append((chunk["offset"], chunk["duration"], chunk["text"]))
                elif chunk["type"] == "SentenceBoundary":
                    cumle_cue.append((chunk["offset"], chunk["duration"], chunk["text"]))
        if sinir and len(kelime_cue) >= max(3, int(0.6 * len(metin.split()))):
            return kelime_cue, True
        if cumle_cue:
            return cumle_cue, False
        if kelime_cue:
            return kelime_cue, True
    raise RuntimeError("edge-tts hiç altyazı zamanlaması döndürmedi.")


async def _seslendir_async(metin: str, mp3_yolu: Path, ass_yolu: Path) -> tuple[list, bool] | None:
    """
    MP3 ses üretir; (cues, kelime_duzeyi) döner. ASS'i `seslendir` yazar (sessizlik
    kırpma zaman haritası uygulandıktan sonra).
    Dialog formatı ('A:' / 'B:') varsa otomatik 2 ses kullanır (ASS'i kendi yazar → None).
    """
    # FAZ 8: Dialog detect
    if _dialog_mu(metin):
        return await _seslendir_dialog_async(metin, mp3_yolu, ass_yolu)

    # 9 Tem: Leda denendi → 10 Tem: LEDA_AKTIF=False (Emre: ton masalsı, Aria'ya dönüldü).
    if LEDA_AKTIF:
        leda_cues = await _gemini_tts_dene(metin, mp3_yolu, ass_yolu)
        if leda_cues:
            return leda_cues, False

    import asyncio as _aio
    son_hata: Exception | None = None
    for deneme in range(5):
        try:
            return await _edge_seslendir(metin, mp3_yolu)
        except Exception as hata:
            son_hata = hata
            bekle = min(2 ** (deneme + 2), 60)
            print(
                f"[seslendirici] edge-tts hata ({type(hata).__name__}) — "
                f"{bekle}s sonra yeniden ({deneme+1}/5)",
                flush=True,
            )
            await _aio.sleep(bekle)
    raise RuntimeError(f"edge-tts 5 denemede de başarısız: {son_hata}")


# ═══════════════════════════════════════════════════════════════════════════
# 19 Ara — SES ÖLÇÜMÜ, SESSİZLİK KIRPMA, SÜRE KAPISI
# ═══════════════════════════════════════════════════════════════════════════
def _ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _pcm_oku(yol: Path) -> array.array | None:
    """MP3 → 24 kHz mono 16-bit PCM (ffmpeg). Olmazsa None."""
    ff = _ffmpeg()
    if not ff:
        return None
    try:
        r = subprocess.run(
            [ff, "-v", "error", "-i", str(yol), "-f", "s16le", "-ac", "1",
             "-ar", str(ORNEK_HIZI), "-"],
            capture_output=True, timeout=90)
        if r.returncode != 0 or len(r.stdout) < 2 * ORNEK_HIZI // 10:
            return None
        pcm = array.array("h")
        pcm.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
        if sys.byteorder == "big":
            pcm.byteswap()
        return pcm
    except Exception:
        return None


def _cerceve_db(pcm: array.array, cerceve: int = ORNEK_HIZI // 100) -> list[float]:
    """10 ms'lik pencerelerin RMS düzeyi (dBFS)."""
    cikti: list[float] = []
    for i in range(0, len(pcm) - cerceve + 1, cerceve):
        toplam = 0
        for x in pcm[i:i + cerceve]:
            toplam += x * x
        rms = math.sqrt(toplam / cerceve)
        cikti.append(20 * math.log10(rms / 32768.0) if rms > 0 else -120.0)
    return cikti


def _sessiz_kosular(db: list[float], asgari_sn: float) -> list[tuple[int, int]]:
    """Eşiğin altında kalan ardışık pencere koşuları: [(ilk, son+1), …] (10 ms birim)."""
    kosular: list[tuple[int, int]] = []
    bas = None
    for i, v in enumerate(db):
        if v < SESSIZLIK_ESIK_DB:
            if bas is None:
                bas = i
        elif bas is not None:
            if (i - bas) * 0.01 >= asgari_sn:
                kosular.append((bas, i))
            bas = None
    if bas is not None and (len(db) - bas) * 0.01 >= min(asgari_sn, SON_BOSLUK_SN + 0.05):
        kosular.append((bas, len(db)))
    return kosular


def _ses_suresi(yol: Path) -> float | None:
    """MP3'ün GERÇEK süresi (sn): önce çözülmüş örnek sayısı, olmazsa mutagen."""
    pcm = _pcm_oku(yol)
    if pcm is not None and len(pcm) > 0:
        return len(pcm) / ORNEK_HIZI
    try:
        from mutagen.mp3 import MP3
        return float(MP3(str(yol)).info.length)
    except Exception:
        return None


def _zaman_haritasi(kesikler: list[tuple[float, float]]):
    """Atılan aralıklar (sn) → eski zamanı yeni zamana çeviren işlev."""
    def f(t: float) -> float:
        dusulen = 0.0
        for a, b in kesikler:
            if t >= b:
                dusulen += b - a
            elif t > a:
                dusulen += t - a
        return t - dusulen
    return f


def _sessizlik_kirp(mp3_yolu: Path, cues: list[tuple[int, int, str]]) -> tuple[list, dict] | None:
    """SESSIZLIK_ASGARI_SN'den (0,60) uzun sessizlikleri SESSIZLIK_HEDEF_SN'ye (0,45) indirir
    (19 Ara denetim: eski 0,45 → 0,30); cue'ları aynı haritayla kaydırır.

    Dönen: (yeni_cues, bilgi) ya da None (kırpma yapılmadı/geri alındı — özgün ses
    ve özgün cue'lar geçerli). Sesin tınısı/hızı değişmez: yalnız sessiz örnekler
    atılır; konuşma örnekleri yerinde kalır (ölçüm, 58 ses: gecikme 0 örnek).
    Yeniden kodlama LAME VBR V0 — ölçülen sinyal/gürültü 32,7 dB (128-160 kb/sn
    sabit hızda 26,0 dB, 48 kb/sn'de 19,4 dB çıktığı için VBR seçildi).

    DOĞRULAMA (her videoda): kırpılan her durağın ardından konuşmanın başladığı an
    yeni seste ölçülür; zaman haritasının öngördüğü andan HIZALAMA_TOLERANS_SN'den
    fazla saparsa ya da süre tutmazsa kırpma GERİ ALINIR.
    """
    ff = _ffmpeg()
    pcm = _pcm_oku(mp3_yolu)
    if not ff or pcm is None:
        return None
    db = _cerceve_db(pcm)
    toplam_sn = len(pcm) / ORNEK_HIZI
    yarim = SESSIZLIK_HEDEF_SN / 2
    kesikler: list[tuple[float, float]] = []
    baslangiclar: list[float] = []      # kırpılan durağın ardından konuşmanın başladığı an (özgün)
    for b, e in _sessiz_kosular(db, SESSIZLIK_ASGARI_SN):
        bas, bit = b * 0.01, e * 0.01
        if e >= len(db):                                   # ses sonu
            if toplam_sn - bas > SON_BOSLUK_SN + 0.05:
                kesikler.append((bas + SON_BOSLUK_SN, toplam_sn))
        elif b == 0:                                       # ses başı
            if bit > 0.25:
                kesikler.append((0.0, bit - 0.10))
                baslangiclar.append(bit)
        else:
            kesikler.append((bas + yarim, bit - yarim))
            baslangiclar.append(bit)
    kazanc = sum(b - a for a, b in kesikler)
    if kazanc < 0.5:
        return None
    f = _zaman_haritasi(kesikler)

    # yeni PCM: tutulan parçalar; kesim kenarlarında 5 ms yumuşatma (zaten sessizlik)
    yeni = array.array("h")
    yumusat = ORNEK_HIZI // 200
    onceki = 0
    for a, b in kesikler:
        parca = pcm[onceki:int(round(a * ORNEK_HIZI))]
        n = min(yumusat, len(parca))
        for i in range(n):
            parca[len(parca) - 1 - i] = int(parca[len(parca) - 1 - i] * i / n)
        if yeni:
            m = min(yumusat, len(parca))
            for i in range(m):
                parca[i] = int(parca[i] * i / m)
        yeni.extend(parca)
        onceki = int(round(b * ORNEK_HIZI))
    son_parca = pcm[onceki:]
    for i in range(min(yumusat, len(son_parca))):
        son_parca[i] = int(son_parca[i] * i / yumusat)
    yeni.extend(son_parca)

    gecici_wav = mp3_yolu.with_suffix(".kirp.wav")
    gecici_mp3 = mp3_yolu.with_suffix(".kirp.mp3")
    try:
        with wave.open(str(gecici_wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(ORNEK_HIZI)
            veri = array.array("h", yeni)
            if sys.byteorder == "big":
                veri.byteswap()
            w.writeframes(veri.tobytes())
        r = subprocess.run(
            [ff, "-y", "-v", "error", "-i", str(gecici_wav), "-codec:a", "libmp3lame",
             "-q:a", "0", "-ar", str(ORNEK_HIZI), "-ac", "1", str(gecici_mp3)],
            capture_output=True, timeout=120)
        if r.returncode != 0 or not gecici_mp3.exists():
            return None

        # ── DOĞRULAMA: yeni sesi çöz, her durak sonrası konuşma başlangıcını ölç ──
        pcm2 = _pcm_oku(gecici_mp3)
        if pcm2 is None:
            return None
        beklenen_sn = toplam_sn - kazanc
        if abs(len(pcm2) / ORNEK_HIZI - beklenen_sn) > 0.08:
            print(f"[seslendirici] sessizlik kırpma: süre tutmadı "
                  f"({len(pcm2) / ORNEK_HIZI:.2f} ≠ {beklenen_sn:.2f}) → geri alındı", flush=True)
            return None
        db2 = _cerceve_db(pcm2)
        en_buyuk_sapma = 0.0
        for t0 in baslangiclar:
            hedef = f(t0)
            i = max(0, int((hedef - 0.20) / 0.01))
            son = min(len(db2), int((hedef + 0.40) / 0.01))
            olculen = None
            while i < son:
                if db2[i] >= SESSIZLIK_ESIK_DB:
                    olculen = i * 0.01
                    break
                i += 1
            if olculen is None:
                en_buyuk_sapma = 9.9
                break
            en_buyuk_sapma = max(en_buyuk_sapma, abs(olculen - hedef))
        if en_buyuk_sapma > HIZALAMA_TOLERANS_SN:
            print(f"[seslendirici] sessizlik kırpma: hizalama sapması {en_buyuk_sapma * 1000:.0f} ms "
                  f"> {HIZALAMA_TOLERANS_SN * 1000:.0f} ms → geri alındı", flush=True)
            return None

        yeni_cues = []
        for of, du, te in cues:
            bas = f(of / 1e7)
            bit = f((of + du) / 1e7)
            yeni_cues.append((int(round(bas * 1e7)), max(int(round((bit - bas) * 1e7)), 1), te))
        gecici_mp3.replace(mp3_yolu)
        return yeni_cues, {"once_sn": toplam_sn, "sonra_sn": len(pcm2) / ORNEK_HIZI,
                           "durak": len(baslangiclar), "sapma_ms": en_buyuk_sapma * 1000,
                           "kesikler": kesikler}
    except Exception as h:
        print(f"[seslendirici] sessizlik kırpma hata ({str(h)[:90]}) → özgün ses", flush=True)
        return None
    finally:
        for g in (gecici_wav, gecici_mp3):
            try:
                g.unlink(missing_ok=True)
            except Exception:
                pass


def _sure_kapisi(sure_sn: float, metin: str, kirpildi: bool) -> str | None:
    """Gerçek ses süresi kabul edilebilir mi? None = geçti; aksi hâlde gerekçe."""
    try:
        beklenen = max(_tahmini_sure(metin, kirpildi), 1.0)
    except Exception:
        hiz = KELIME_HIZI_KIRPILMIS if kirpildi else KELIME_HIZI_HAM
        beklenen = max(kapi.kelime_say(metin), 1) / hiz
    if sure_sn > SURE_TAVAN_SN:
        return f"ses {sure_sn:.1f} sn > tavan {SURE_TAVAN_SN:.0f} sn"
    if sure_sn > beklenen * SURE_KAT_TAVAN:
        return f"ses {sure_sn:.1f} sn > beklenenin {SURE_KAT_TAVAN} katı ({beklenen:.1f} sn × {SURE_KAT_TAVAN})"
    if sure_sn < beklenen * SURE_KAT_TABAN:
        return f"ses {sure_sn:.1f} sn < beklenenin yarısı ({beklenen:.1f} sn) — kesik ses"
    if sure_sn < SURE_MUTLAK_TABAN_SN:
        return f"ses {sure_sn:.1f} sn < mutlak taban {SURE_MUTLAK_TABAN_SN:.0f} sn (metin çok kısa)"
    return None


def _acilis_bitis_sn(cues: list, kelime_duzeyi: bool, metin: str) -> float | None:
    """Açılış cümlesinin SESTE bittiği an (yalnız kelime cue'larıyla ölçülür)."""
    if not kelime_duzeyi:
        return None
    try:
        for b in _kelime_hizala(cues, metin):
            if b["cumle_sonu"]:
                return b["bit"] / 1000.0
    except Exception:
        pass
    return None


def seslendir(metin: str, mp3_yolu: Path, ass_yolu: Path, sure_kapisi: bool = False) -> dict:
    """Ses + ASS üretir. sure_kapisi=True (ana hat) ise gerçek süre kapıdan geçmek
    zorundadır: en çok SURE_YENIDEN_DENEME kez yeniden üretilir, yine olmazsa
    SureKapisiHatasi yükselir ve ses/altyazı dosyaları SİLİNİR (video üretilmez)."""
    bilgi: dict = {}
    red = None
    for deneme in range(1 + SURE_YENIDEN_DENEME):
        sonuc = asyncio.run(_seslendir_async(metin, mp3_yolu, ass_yolu))
        if sonuc is None:            # dialog yolu ASS'i kendi yazdı
            cues, kelime_duzeyi, kirpildi = None, False, False
        else:
            cues, kelime_duzeyi = sonuc
            kirpildi = False
            if SESSIZLIK_KIRP:
                try:
                    kirpma = _sessizlik_kirp(mp3_yolu, cues)
                except Exception as h:      # FAIL-SOFT: özgün ses + özgün cue
                    print(f"[seslendirici] sessizlik kırpma atlandı ({str(h)[:80]})", flush=True)
                    kirpma = None
                if kirpma:
                    cues, kb = kirpma
                    kirpildi = True
                    print(f"[seslendirici] Sessizlik kırpıldı: {kb['once_sn']:.2f} → {kb['sonra_sn']:.2f} sn "
                          f"({kb['durak']} durak, hizalama sapması en çok {kb['sapma_ms']:.0f} ms)", flush=True)
                    bilgi["kirpma"] = kb
            ass_yolu.write_text(_karaoke_ass(cues, metin=metin, kelime_duzeyi=kelime_duzeyi),
                                encoding="utf-8")
            acilis = _acilis_bitis_sn(cues, kelime_duzeyi, metin)
            if acilis is not None:
                bilgi["acilis_sn"] = acilis
                print(f"[seslendirici] Açılış cümlesi seste {acilis:.2f} sn'de bitiyor "
                      f"({'kelime' if kelime_duzeyi else 'cümle'} zaman damgası)", flush=True)
        sure = _ses_suresi(mp3_yolu)
        bilgi.update({"sure_sn": sure, "kelime_duzeyi": kelime_duzeyi, "kirpildi": kirpildi})
        if sure is None:
            print("[seslendirici] ⚠️ ses süresi ölçülemedi — süre kapısı atlandı", flush=True)
            return bilgi
        print(f"[seslendirici] Ses süresi: {sure:.2f} sn · {kapi.kelime_say(metin)} kelime", flush=True)
        if not sure_kapisi:
            return bilgi
        red = _sure_kapisi(sure, metin, kirpildi)
        if not red:
            return bilgi
        print(f"[seslendirici] Süre kapısı RED ({red}) — "
              f"{'ses yeniden üretiliyor' if deneme < SURE_YENIDEN_DENEME else 'son deneme'} "
              f"({deneme + 1}/{1 + SURE_YENIDEN_DENEME})", flush=True)
    for yol in (mp3_yolu, ass_yolu):
        try:
            Path(yol).unlink(missing_ok=True)
        except Exception:
            pass
    raise SureKapisiHatasi(f"Ses {1 + SURE_YENIDEN_DENEME} denemede de süre kapısını geçemedi: {red}")


def main() -> int:
    try:
        CIKTI_KLASORU.mkdir(exist_ok=True)
        damga = datetime.now().strftime("%Y%m%d_%H%M%S")

        print("[seslendirici] İlk haber okunuyor...")
        haber = ilk_haberi_oku()
        print(f"  → {haber['baslik']}")

        print("[seslendirici] Gemini ile senaryo üretiliyor...")
        try:
            taslak = senaryo_uret(haber)
        except SenaryoYokHatasi as hata:
            # 19 Ara (denetim): iki model de yanıt vermedi — arıza değil, bu koşuda video yok.
            print(f"[seslendirici] ⛔ SENARYO ÜRETİLEMEDİ (Gemini kota/ağ) — bu koşuda video yok, "
                  f"slot açık: {hata}", file=sys.stderr)
            return 5
        print("─" * 60)
        print(taslak)
        print("─" * 60)

        print("[seslendirici] Senaryo denetime gönderiliyor...")
        final_metin = senaryoyu_denetlet(taslak, haber)
        print("─" * 60)
        print("FİNAL METİN:")
        print(final_metin)
        print("─" * 60)

        txt_yolu = CIKTI_KLASORU / f"senaryo_{damga}.txt"
        mp3_yolu = CIKTI_KLASORU / f"seslendirme_{damga}.mp3"
        ass_yolu = CIKTI_KLASORU / f"altyazi_{damga}.ass"
        txt_yolu.write_text(final_metin, encoding="utf-8")
        # 19 Ara (denetim): montaj paketinin hook yazısı (0 ek çağrı; senaryo çıktısının alanı)
        hook_yolu = CIKTI_KLASORU / f"hook_{damga}.txt"
        try:
            hy = _hook_yazisi_gecerli(_SON_URETIM.get("hook_yazisi", ""), final_metin,
                                      kapi.olgu_satirlari(haber), _ozne(haber))
            if hy:
                hook_yolu.write_text(hy, encoding="utf-8")
                print(f"[seslendirici] Hook yazısı: “{hy}” → {hook_yolu.name}", flush=True)
            else:
                print("[seslendirici] Hook yazısı yok/kurala uymadı → montaj özne adını kullanır", flush=True)
        except Exception as h:
            print(f"[seslendirici] hook yazısı yazılamadı ({str(h)[:60]})", flush=True)

        _ses_kilidini_dogrula()
        print(f"[seslendirici] edge-tts ile ses + ASS altyazı üretiliyor ({SES})...")
        try:
            seslendir(final_metin, mp3_yolu, ass_yolu, sure_kapisi=True)
        except SureKapisiHatasi as hata:
            # Video ÜRETİLMEZ: metin dosyası da silinir ki montaj/yükleyici eski
            # çıktıya düşmesin; koşu hata koduyla durur (yayın olmaz).
            txt_yolu.unlink(missing_ok=True)
            hook_yolu.unlink(missing_ok=True)
            print(f"[seslendirici] ⛔ SÜRE KAPISI — yayın durduruldu: {hata}", file=sys.stderr)
            return 5

        boyut_kb = mp3_yolu.stat().st_size / 1024
        ass_dialog = ass_yolu.read_text(encoding="utf-8").count("Dialogue:")
        print(f"[seslendirici] MP3 hazır: {mp3_yolu.name} ({boyut_kb:.1f} KB)")
        print(f"[seslendirici] ASS hazır: {ass_yolu.name} ({ass_dialog} altyazı bloğu, sarı vurgulu)")
        print(f"[seslendirici] TXT hazır: {txt_yolu.name}")
        if _SON_URETIM.get("iskelet"):
            _durum_yaz(_SON_URETIM["iskelet"], final_metin, _SON_URETIM.get("kapi_tutmadi"))
        return 0
    except (FileNotFoundError, ValueError) as hata:
        print(f"[seslendirici] Veri hatası: {hata}", file=sys.stderr)
        return 2
    except RuntimeError as hata:
        print(f"[seslendirici] Gemini/bridge hatası: {hata}", file=sys.stderr)
        return 3
    except OSError as hata:
        print(f"[seslendirici] Dosya/ağ hatası: {hata}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())

"""
hook_predictor.py — Senaryo Hook Strength Predictor (Faz 8) + deterministik metin kapıları.

Seslendirici senaryosunun İLK 2 SANİYESİNDE izleyiciyi durduran bir hook var mı?

19 Ara: bu modül artık SAF PYTHON kapıların evi (0 Gemini çağrısı, stdlib dışında
bağımlılık yok — yukleyici de başlık için güvenle import edebilir):
    acilis_kapisi()   açılış cümlesi: söylenen kelime sayısı (süre), katalog kodu,
                      soru, yasaklı kalıp
    hook_puani()      aynı ölçütlerden 0-10 deterministik puan
    sayi_kapisi()     metindeki her sayı/birim "olgular" bloğunda karşılık buluyor mu
    kalip_kapisi()    hazır kalıp cümle / prompt örneğinin birebir kopyası / kapanış
    kelime_kapisi()   hedef süreyi tutturacak kelime bandı
Neden: main.yml'de GEMINI_TASARRUF=1 olduğu için eski Gemini puanlayıcı 29/29 koşuda
sahte "10/10 — tasarruf modu" döndürüyordu; kota günün 3-4. videosunda bitiyor.

Kullanım (modül):
    from hook_predictor import hook_skor_ver
    skor, sebep, oneri = hook_skor_ver(senaryo)
"""
import math
import re
import sys
from pathlib import Path

PANEL_KOK = Path(__file__).parent


# 19 Ara: prompt uzaya çevrildi. Eski metin başka nişten kalmıştı ("animal, place",
# "Octopuses have three hearts.", "max 8 words") ve seslendirici'deki 6 kelime
# kuralıyla çelişiyordu. Bu prompt YALNIZ tasarruf modu KAPALIYKEN kullanılır.
SISTEM = """You are a YouTube Shorts retention expert for a SPACE / ASTRONOMY channel.
You score the OPENING HOOK of a Shorts script — only the FIRST sentence (the first
2 seconds when spoken).

The hook decides if a viewer keeps watching or scrolls past.

A GOOD hook:
- At most 5 spoken words (it must be finished in about 2.4 seconds)
- A concrete, startling image or claim about a space object or phenomenon
- No catalog designation in it (TOI-849b, PSO J318.5-22 ...) — the name comes in sentence 2
- NO clickbait words (shocking, insane, crazy, you won't believe)
- NO question mark
- NO generic openers ("did you know...", "let me tell you...", "today we look at...")

A BAD hook:
- Vague ("space is amazing")
- Question opener
- Boring statement of fact without surprise
- Longer than 6 words
- Starts with a catalog code the viewer cannot picture

Score 0-10:
  0-3 = bad hook, viewer scrolls
  4-5 = mediocre, average retention
  6-7 = good, holds attention
  8-10 = excellent, instant grab

Output JSON only:
  {"score": 7, "reason": "concrete image + surprise", "alt_hook": "<a better 5-word opening>"}
"""


# ═══════════════════════════════════════════════════════════════════════════
# CÜMLE / KELİME ARAÇLARI
# ═══════════════════════════════════════════════════════════════════════════
_KISALTMA = {"dr", "mr", "mrs", "ms", "st", "vs", "etc", "approx", "no", "fig", "u.s", "e.g", "i.e"}


def cumlelere_bol(metin: str) -> list[str]:
    """Metni cümlelere böler. Ondalık ("1.3"), katalog kodu ("J318.5-22") ve
    kısaltmalarda BÖLMEZ. 19 Ara: eski `split(".")[0]` "PSO J318.5-22 drifts…"
    açılışını "PSO J318" diye kesip 2 kelime sayıyordu (kapıdan sahte geçiş)."""
    metin = re.sub(r"\s+", " ", (metin or "").strip())
    if not metin:
        return []
    cumleler: list[str] = []
    bas = 0
    for m in re.finditer(r"[.!?…]+[\"')\]”’]*(?=\s|$)", metin):
        son = m.end()
        once = metin[bas:m.start()]
        son_kelime = once.split()[-1].lower() if once.split() else ""
        if m.group().startswith(".") and (son_kelime in _KISALTMA or re.fullmatch(r"[a-z]", son_kelime)):
            continue  # "St." / "A." gibi — cümle sonu değil
        parca = metin[bas:son].strip()
        if parca:
            cumleler.append(parca)
        bas = son
    kalan = metin[bas:].strip()
    if kalan:
        cumleler.append(kalan)
    return cumleler


_BIR = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
        "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
        "seventeen", "eighteen", "nineteen"]
_ON = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_BIRLER = {k: i for i, k in enumerate(_BIR)}
_ONLAR = {k: i * 10 for i, k in enumerate(_ON) if k}
_CARPAN = {"hundred": 100.0, "thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}


def _tamsayi_okunus(n: int) -> list[str]:
    """Tamsayının İngilizce okunuşu (kelime listesi) — söylenen kelime sayımı için."""
    if n < 20:
        return [_BIR[n]]
    if n < 100:
        return [_ON[n // 10]] + ([_BIR[n % 10]] if n % 10 else [])
    if n < 1000:
        return [_BIR[n // 100], "hundred"] + (_tamsayi_okunus(n % 100) if n % 100 else [])
    for ad, buyukluk in (("trillion", 10 ** 12), ("billion", 10 ** 9), ("million", 10 ** 6), ("thousand", 1000)):
        if n >= buyukluk:
            return _tamsayi_okunus(n // buyukluk) + [ad] + (_tamsayi_okunus(n % buyukluk) if n % buyukluk else [])
    return [str(n)]


def soylenen_kelimeler(metin: str) -> list[str]:
    """Metnin SESLİ okunuşundaki kelimeler. Sayılar okunduğu gibi açılır
    ("100,000" → one hundred thousand = 3 kelime), tireli sözcükler ayrılır
    ("light-years" → 2), katalog kodundaki harf-rakam öbekleri tek tek sayılır."""
    kelimeler: list[str] = []
    for ham in re.split(r"[\s‐-―/]+|(?<=[A-Za-z])-(?=[A-Za-z\d])|(?<=\d)-(?=[A-Za-z\d])", metin or ""):
        t = ham.strip("\"'“”‘’()[]{}.,;:!?…*")
        if not t:
            continue
        m = re.fullmatch(r"(\d[\d,]*)(?:\.(\d+))?(s|%)?", t)
        if m:
            tam = int(m.group(1).replace(",", ""))
            if m.group(3) == "s" and 1000 <= tam <= 2100:      # "1960s" → nineteen sixties
                kelimeler += _tamsayi_okunus(tam // 100) + _tamsayi_okunus(tam % 100 or 0)
            elif 1100 <= tam <= 2099 and "," not in m.group(1) and not m.group(2):
                kelimeler += _tamsayi_okunus(tam // 100) + (_tamsayi_okunus(tam % 100) if tam % 100 else ["hundred"])
            else:
                kelimeler += _tamsayi_okunus(tam) if tam < 10 ** 15 else [t]
            if m.group(2):
                kelimeler += ["point"] + [_BIR[int(c)] for c in m.group(2)]
            if m.group(3) == "%":
                kelimeler.append("percent")
            continue
        # harf+rakam karışık (TOI849b, J318, 1606b): her öbek ayrı söylenir
        parcalar = re.findall(r"[A-Za-z]+(?:['’][A-Za-z]+)?|\d+", t)
        if len(parcalar) > 1 and any(p.isdigit() for p in parcalar):
            for p in parcalar:
                kelimeler += _tamsayi_okunus(int(p)) if p.isdigit() and int(p) < 10 ** 15 else [p]
        else:
            kelimeler.append(t)
    return kelimeler


def kelime_say(metin: str) -> int:
    return len(soylenen_kelimeler(metin))


def hece_say(kelime: str) -> int:
    w = re.sub(r"[^a-z]", "", kelime.lower())
    if not w:
        return 0
    n = len(re.findall(r"[aeiouy]+", w))
    if w.endswith("e") and not w.endswith(("le", "ee", "ie")) and n > 1:
        n -= 1
    if w.endswith("es") and n > 1 and not re.search(r"(s|x|z|ch|sh|c|g|i)es$", w):
        n -= 1
    if w.endswith("ed") and n > 1 and not re.search(r"[td]ed$", w):
        n -= 1
    return max(n, 1)


def acilis_cumlesi(senaryo: str) -> str:
    c = cumlelere_bol(senaryo)
    return c[0] if c else ""


# ═══════════════════════════════════════════════════════════════════════════
# AÇILIŞ (HOOK) KAPISI
# ═══════════════════════════════════════════════════════════════════════════
# 19 Ara ÖLÇÜM (29 yayınlanmış senaryo, gerçek edge-tts Aria -10% sesi, kelime
# zaman damgaları; katalog kodu/rakam içermeyen açılışlar): açılış cümlesinin SESİ
# 5 kelimede 2,06-2,74 sn (n=4, medyan 2,27), 6 kelimede 2,34-3,15 sn (n=7, medyan
# 2,70), 8 kelimede 2,90-3,94 sn (n=7) sonra bitiyor. "PSO J318.5-22 drifts entirely
# alone." 5,24 sn, "Gliese 667 Cc orbits a glowing red star." 4,34 sn sürüyor (kod
# hece hece okunuyor). 29 açılışın yalnız 4'ü 2,4 sn'ye sığıyordu.
ACILIS_AZAMI_KELIME = 5
ACILIS_AZAMI_HECE = 10          # 5 kelime ama çok heceli açılışlar 2,7 sn'yi geçiyor
# 19 Ara (denetim): hece sınırı HECE_TAVANI_OLCUM ile doğrulandı (bkz. seslendirici istemi:
# kural artık istemde de yazıyor; önceden kapı istemde olmayan kuralı uyguluyordu).
KELIME_HIZI_ACILIS = 2.06       # kelime/sn (kanal ölçümü; geri bildirim metni için)

# 17 Haz 2026 — bot/spam detection riski: tipik yapay zekâ açılışları YASAK.
_YASAK_ACILIS = re.compile(
    r"^(did you know|ever wonder|ever wondered|have you ever|meet the|imagine|"
    r"picture this|let me tell you|today we|in this video|welcome|here.s (a|an|the|why)|"
    r"what if)\b", re.I)
# 19 Ara: somut görüntü yerine kaynak/genelleme ile başlayan açılışlar
_SOLUK_ACILIS = re.compile(
    # 19 Ara (denetim): çıplak "nasa" yasağı "NASA crashed a probe deliberately." gibi SOMUT
    # eylem açılışını da reddediyordu; yalnız kaynak gösteren kullanım ("NASA says…") soluk sayılır.
    r"^(scientists|astronomers|researchers|experts|nasa (?:says|said|found|finds|confirms|confirmed|"
    r"announced|reports?|reported|believes|thinks|scientists|researchers|data|just)|according to|"
    r"the universe is|space is|the cosmos is|our universe is|in space,|"
    # 19 Ara (denetim): "in space," virgülle bitiyor; sondaki \b virgül+boşlukta eşleşmediği için
    # "In space, metal welds itself." geçiyordu (istemde yasak, kapıda değildi).
    r"there is a|there are|this is (a|an|the))(?:\b|(?<=,))", re.I)

# Katalog adları (açılışta YASAK, sayı kapısında "sayı" sayılmaz)
_KATALOG_ONEK = (
    r"TOI|Kepler|Gliese|GJ|HD|HIP|HR|HAT-P|WASP|KOI|K2|KIC|TIC|LHS|LP|LTT|Wolf|Ross|"
    r"Abell|NGC|IC|UGC|Messier|PSO|PSR|SGR|WISE|2MASS|OGLE|MACS|GRB|SN|TRAPPIST|"
    r"Stephenson|Westerlund|Luyten|Lacaille|Struve|Barnard|Sharpless|Arp|CoRoT|XO|"
    r"Teegarden|GW|FRB|ULAS|SDSS|EBLM|TYC|BD|CD|WD|V|UY|VY|RW|WOH"
)
# Bilinen görev/araç adları: sayıları "ölçüm" değildir ama açılışta serbesttir.
_GOREV_ONEK = (
    r"Apollo|Voyager|Pioneer|Artemis|Mariner|Viking|Venera|Luna|Vostok|Soyuz|"
    r"Chandrayaan|Hayabusa|Chang.e|Skylab|Gemini|Mercury-Atlas|Falcon|Saturn V|Juno|"
    r"Surveyor|Ranger|Galileo|Cassini|Explorer|Sputnik|Salyut|Starship|Tiangong|Shenzhou"
)
_RE_KOD_KARISIK = re.compile(r"(?<![\w.])[A-Za-z]+\d[\w.+\-]*\*?|(?<![\w.,])\d+[b-h]\b")
_RE_KOD_ONEKLI = re.compile(
    rf"\b(?:{_KATALOG_ONEK})[ \-]\d[\d.\-+]*(?:[ ]?[A-Za-z]{{1,2}}\b(?![a-z]))?")
_RE_GOREV = re.compile(rf"\b(?:{_GOREV_ONEK})[ \-]?(?:\d+|[IVX]+\b)", re.I)
_RE_FLAMSTEED = re.compile(r"\b\d{1,3} [A-Z][a-z]+(?:i|ae|is|um)\b(?: [A-Z][a-z]+is)?(?: [b-h]\b)?")
_RE_YILDIZLI = re.compile(r"\b[A-Z][A-Za-z]* ?[A-Z]\*")          # Sagittarius A*
_RE_ADLI_HARF = re.compile(r"\b[A-Z][a-z]+ (?:[A-Z][a-z]+ )?[b-h]\b(?! [a-z]*ing\b)")  # Proxima Centauri b


# 19 Ara (denetim): kimya/teknik kısaltmalar katalog kodu değildir ("H2O covers this moon." RED oluyordu)
_KOD_DEGIL = re.compile(r"^(?:H2O|CO2|O2|H2|N2|O3|CH4|NH3|SO2|H2S|D2O|He3|He4|C60|3D|4K|8K|5G|G2|R2)$", re.I)


def katalog_kodu_bul(metin: str) -> str:
    """Metindeki ilk katalog adını döndürür ('' = yok). Görev adları (Apollo 11)
    katalog SAYILMAZ."""
    gorevler = [m.span() for m in _RE_GOREV.finditer(metin)]

    def _gorev_ici(a: int, b: int) -> bool:
        return any(ga <= a and b <= gb for ga, gb in gorevler)

    for desen in (_RE_KOD_ONEKLI, _RE_KOD_KARISIK, _RE_FLAMSTEED, _RE_YILDIZLI):
        for m in desen.finditer(metin):
            if not _gorev_ici(*m.span()) and not _KOD_DEGIL.match(m.group().strip()):
                return m.group().strip()
    return ""


def tahmini_sure_sn(cumle: str) -> float:
    """Açılış cümlesinin tahmini okunma süresi (yalnız geri bildirim/log için)."""
    return round(kelime_say(cumle) / KELIME_HIZI_ACILIS, 1)


def acilis_kapisi(senaryo: str) -> list[str]:
    """Saf-Python açılış kapısı. Boş liste = geçti. Her öğe modele geri verilecek
    İngilizce, somut bir düzeltme talimatıdır.

    11 Ağu notu (korundu): Gemini kapısı değil — main.yml'de GEMINI_TASARRUF=1
    olduğu için Gemini puanlayıcı ölüydü; bu kapı 0 API çağrısı harcar.
    """
    h = acilis_cumlesi(senaryo)
    if not h:
        return ["OPENING: the script is empty."]
    sorun: list[str] = []
    n = kelime_say(h)
    kod = katalog_kodu_bul(h)
    if kod:
        sorun.append(
            f'OPENING: "{h}" contains the catalog name "{kod}", which takes seconds to '
            f"read aloud and means nothing to the viewer yet. Open with what the object IS "
            f"or DOES (no designation), and name it in the SECOND sentence.")
    if n > ACILIS_AZAMI_KELIME:
        sorun.append(
            f'OPENING: "{h}" is {n} spoken words (~{tahmini_sure_sn(h)} s). The maximum is '
            f"{ACILIS_AZAMI_KELIME} spoken words (~2.4 s); numbers count as they are read aloud.")
    elif sum(hece_say(k) for k in soylenen_kelimeler(h)) > ACILIS_AZAMI_HECE:
        sorun.append(
            f'OPENING: "{h}" has too many syllables to be said in 2.4 seconds. '
            f"Use shorter words (at most {ACILIS_AZAMI_HECE} syllables in total).")
    if "?" in h:
        sorun.append("OPENING: it must be a statement, not a question.")
    if _YASAK_ACILIS.match(h):
        sorun.append(f'OPENING: "{h}" starts with a banned AI-style opener. Start with the image itself.')
    elif _SOLUK_ACILIS.match(h):
        sorun.append(f'OPENING: "{h}" starts with a source or a generality. Start with the concrete image or claim.')
    if n < 2:
        sorun.append("OPENING: it must be a full sentence of 3 to 5 words.")
    return sorun


def hook_puani(senaryo: str) -> tuple[int, str]:
    """0-10 deterministik açılış puanı + Türkçe gerekçe. 0 Gemini çağrısı.

    Ölçütler: söylenen kelime sayısı (süre), ilk kelimeler (yasaklı/soluk kalıp),
    katalog kodu, soru işareti, somutluk (sayı ya da güçlü fiil)."""
    h = acilis_cumlesi(senaryo)
    if not h:
        return 0, "boş senaryo"
    puan = 10
    neden: list[str] = []
    n = kelime_say(h)
    if n > ACILIS_AZAMI_KELIME:
        puan -= min(2 * (n - ACILIS_AZAMI_KELIME), 6)
        neden.append(f"{n} kelime (~{tahmini_sure_sn(h)} sn)")
    elif n < 3:
        puan -= 2
        neden.append("çok kısa")
    kod = katalog_kodu_bul(h)
    if kod:
        puan -= 4
        neden.append(f"katalog kodu '{kod}'")
    if "?" in h:
        puan -= 3
        neden.append("soru")
    if _YASAK_ACILIS.match(h):
        puan -= 5
        neden.append("yasaklı açılış kalıbı")
    elif _SOLUK_ACILIS.match(h):
        puan -= 3
        neden.append("soluk/genel açılış")
    if re.search(r"\b(shocking|insane|crazy|mind.?blowing|you won.t believe|unbelievable)\b", h, re.I):
        puan -= 3
        neden.append("clickbait kelimesi")
    if re.search(r"\b(is|are|was|were) (a|an|the)\b", h, re.I) and not re.search(r"\d", h):
        puan -= 1
        neden.append("tanım cümlesi (eylem yok)")
    puan = max(0, min(10, puan))
    return puan, ("; ".join(neden) if neden else f"{n} kelime, somut ve kısa")


# ═══════════════════════════════════════════════════════════════════════════
# SAYI KAPISI — metindeki her sayı/birim OLGU BLOĞUNDA karşılık bulmalı
# ═══════════════════════════════════════════════════════════════════════════
# 19 Ara ÖLÇÜM: kaynakla karşılaştırılan 19 sayısal iddianın 12'si yanlıştı
# (TOI-849b "forty times denser than water" → gerçek 5,2 g/cm³; 40 kütleden kaymış;
# Kepler-1606b "three times wider", "67 days" → 2,07 yarıçap, 196,4 gün).
_UZUNLUK_KM = {"ly": 9.4607e12, "pc": 3.0857e13, "kpc": 3.0857e16, "mpc": 3.0857e19,
               "au": 1.495979e8, "km": 1.0, "mil": 1.609344, "m": 1e-3, "ft": 3.048e-4}
_SURE_SN = {"yil": 31557600.0, "gun": 86400.0, "saat": 3600.0, "dk": 60.0, "sn": 1.0}

# (regex, birim, aile) — sıra önemli: uzun kalıplar önce
_BIRIM_DESEN: list[tuple[re.Pattern, str, str]] = [(re.compile(d, re.I), b, a) for d, b, a in [
    (r"^(?:light[- ]?years?|ly)\b", "ly", "uzunluk"),
    (r"^(?:kiloparsecs?|kpc)\b", "kpc", "uzunluk"),
    (r"^(?:megaparsecs?|mpc)\b", "mpc", "uzunluk"),
    (r"^(?:parsecs?|pc)\b", "pc", "uzunluk"),
    (r"^(?:astronomical units?|au)\b", "au", "uzunluk"),
    (r"^(?:square|sq\.?) (?:miles?|kilometers?|kilometres?|km)\b", "alan", "alan"),
    (r"^(?:kilometers?|kilometres?|km) (?:per|an?|/) ?(?:hour|h)\b|^km/h\b|^kph\b", "km/sa", "hiz"),
    (r"^(?:miles?) (?:per|an) hour\b|^mph\b", "mil/sa", "hiz"),
    (r"^(?:kilometers?|kilometres?|km) (?:per|a|/) ?(?:second|s)\b|^km/s\b", "km/sn", "hiz"),
    (r"^(?:miles?) (?:per|a) second\b", "mil/sn", "hiz"),
    (r"^(?:kilometers?|kilometres?|km)\b", "km", "uzunluk"),
    (r"^(?:miles?|mi)\b", "mil", "uzunluk"),
    (r"^(?:meters?|metres?)\b", "m", "uzunluk"),
    (r"^(?:feet|foot|ft)\b", "ft", "uzunluk"),
    (r"^(?:degrees? |°\s?)?(?:celsius|centigrade)\b|^°\s?c\b", "C", "sicaklik"),
    (r"^(?:degrees? |°\s?)?fahrenheit\b|^°\s?f\b", "F", "sicaklik"),
    (r"^(?:degrees? )?kelvins?\b|^k\b(?![a-z])", "K", "sicaklik"),
    (r"^(?:degrees?|°)", "derece", "sicaklik"),
    (r"^(?:earth[- ])?(?:years?|yr|yrs)\b", "yil", "sure"),
    (r"^(?:earth[- ])?(?:days?)\b", "gun", "sure"),
    (r"^(?:earth[- ])?(?:hours?|hrs?)\b", "saat", "sure"),
    (r"^(?:minutes?|mins?)\b", "dk", "sure"),
    (r"^(?:seconds?|secs?)\b", "sn", "sure"),
    (r"^(?:percent|per cent|%)", "yuzde", "oran"),
    (r"^(?:times|x\b|×|-?fold)", "kat", "oran"),
    (r"^(?:earth|solar|jupiter|sun|lunar)[- ]?(?:mass|masses|radii|radius|diameters?)\b", "goreli", "oran"),
    (r"^(?:earths|suns|jupiters|moons|milky ways)\b", "goreli", "oran"),
    (r"^(?:g/cm|grams? per cubic|kg/m)", "yogunluk", "yogunluk"),
    (r"^(?:kilograms?|kg|tons?|tonnes?)\b", "kutle", "kutle"),
]]

# Boyut (hangi özellik?) — sayının çevresindeki kelimelerden
_BOYUT_DESEN: list[tuple[str, re.Pattern]] = [(ad, re.compile(d, re.I)) for ad, d in [
    ("yogunluk", r"\bdens(?:e|er|ity|est)\b|g/cm"),
    ("kutle", r"\bmass(?:es|ive)?\b|\bheav(?:y|ier|iest)\b|\bweigh(?:s|t|ed|ing)?\b|\bas much as\b"),
    ("boyut", r"\bwid(?:e|er|th)\b|\bacross\b|\bdiameter\b|\bradi(?:us|i)\b|\btall(?:er)?\b|\bdimensions?\b|"
              r"\bhigh(?:er)?\b|\bheight\b|\blong(?:er)?\b|\blength\b|\blarger\b|\bbigger\b|"
              r"\bsize\b|\bspans?\b|\bthick\b|\bdeep\b|\bdepth\b"),
    ("uzaklik", r"\baway\b|\bdistan(?:ce|t)\b|\bfrom (?:earth|us|the sun|our)\b|\bsemi-major\b"),
    ("sicaklik", r"\bdegrees?\b|°|\bcelsius\b|\bfahrenheit\b|\bkelvin\b|\bhott?(?:er)?\b|"
                 r"\bcold(?:er)?\b|\btemperatures?\b"),
    ("parlaklik", r"\bbright(?:er|ness)?\b|\blumino(?:us|sity)\b|\bshines?\b|\boutshines?\b"),
    ("cekim", r"\bgravity\b|\bgravitational\b"),
    ("isinim", r"\bstarlight\b|\bsunlight\b|\bradiation\b|\binsolation\b"),
    ("donem", r"\borbits?\b|\byear (?:lasts|is|on)\b|\bperiod\b|\bevery\b|\brotat\w+\b|\bspins?\b"),
    ("yas", r"\bold\b|\bage\b|\bago\b"),
    ("hiz", r"\bspeed\b|\bvelocity\b|\bper (?:hour|second)\b|\bmph\b|km/[hs]\b|\bfast(?:er)?\b|\bwinds?\b"),
]]

_BELIRSIZ = {"dozens": (12, 100), "hundreds": (100, 1e3), "thousands": (1e3, 1e6),
             "millions": (1e6, 1e9), "billions": (1e9, 1e12), "trillions": (1e12, 1e15)}
_COKLU = {"double": 2, "doubles": 2, "doubled": 2, "twice": 2, "triple": 3, "triples": 3,
          "tripled": 3, "thrice": 3, "quadruple": 4}
_KESIR = {"half": 0.5, "third": 1 / 3, "thirds": 1 / 3, "quarter": 0.25, "quarters": 0.25,
          "fifth": 0.2, "fifths": 0.2, "tenth": 0.1, "tenths": 0.1}
_OLCU_SONRASI = re.compile(
    r"^(?:light|year|day|hour|minute|second|mile|kilometer|kilometre|percent|degree|"
    r"million|billion|trillion|thousand|hundred|astronomical|parsec|meter|metre|foot|"
    r"earth mass|solar mass|third|quarter|fifth|tenth)", re.I)


def _maskele(metin: str, ozne: str = "") -> str:
    """Katalog/görev adlarındaki rakamları sayı çıkarımından gizler (uzunluk korunur)."""
    def _x(m: re.Match) -> str:
        return re.sub(r"[\dA-Za-z]", "_", m.group())
    # önce öznenin kendisi (genel desenler adı parçalayıp eşleşmeyi bozmasın: "Stephenson 2 DFK 1")
    if ozne and re.search(r"\d", ozne):
        metin = re.sub(re.escape(ozne), _x, metin, flags=re.I)
    for desen in (_RE_GOREV, _RE_KOD_ONEKLI, _RE_KOD_KARISIK, _RE_FLAMSTEED, _RE_YILDIZLI):
        metin = desen.sub(_x, metin)
    metin = re.sub(r"\bPlanet (?:Nine|X|Ten)\b|\bSeven Sisters\b|\bBig Bang\b", _x, metin)
    return metin


def _birim_oku(sonrasi: str) -> tuple[str, str, int]:
    """Sayıdan sonraki metinden (birim, aile, tüketilen karakter)."""
    s = sonrasi.lstrip(" -")
    bosluk = len(sonrasi) - len(s)
    for desen, birim, aile in _BIRIM_DESEN:
        m = desen.match(s)
        if m:
            return birim, aile, bosluk + m.end()
    return "", "", 0


def _taban_deger(deger: float, birim: str, aile: str) -> float:
    if aile == "uzunluk":
        return deger * _UZUNLUK_KM[birim]
    if aile == "sure":
        return deger * _SURE_SN[birim]
    if aile == "hiz":
        return deger * {"km/sa": 1 / 3600, "mil/sa": 1.609344 / 3600, "km/sn": 1.0, "mil/sn": 1.609344}[birim]
    if aile == "sicaklik":
        if birim == "C":
            return deger + 273.15
        if birim == "F":
            return (deger - 32) * 5 / 9 + 273.15
        return deger
    return deger


def aile_on(sonrasi: str) -> str:
    """Sayıdan sonra birim var mı (aile adı; yoksa '')."""
    return _birim_oku(sonrasi)[1]


def _boyutlar(baglam: str) -> set[str]:
    return {ad for ad, desen in _BOYUT_DESEN if desen.search(baglam)}


_SAYI_KELIME = r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|" \
               r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|" \
               r"forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|trillion)"
_RE_SAYI = re.compile(
    rf"(?P<rakam>(?<![\w.])\d[\d,]*(?:\.\d+)?)(?P<us>\s?[×x]\s?10\^?[-−]?\d+)?(?P<onyil>s\b)?(?:[ -](?P<rcarpan>(?:hundred|thousand|million|billion|trillion)\b(?:[ -](?:hundred|thousand|million|billion|trillion)\b)*))?"
    rf"|(?P<yarim>\bhalf an?\s+(?:hundred|thousand|million|billion|trillion)\b)"
    # 19 Ara (denetim): kesir "kelime"den ÖNCE denenir: "two thirds of the light" 2 + 1/3 diye
    # iki sayı okunuyordu (0,667 olmalı).
    rf"|(?P<kesir>\b(?:(?:one|two|three|four|an?) )?(?:half|thirds?|quarters?|fifths?|tenths?)\b(?= (?:of|the|as|its|a |an )))"
    rf"|(?P<kelime>\b(?:an?\s+(?=(?:hundred|thousand|million|billion|trillion|dozen)\b))?{_SAYI_KELIME}\b(?:(?:[ -]| and )(?:{_SAYI_KELIME}|a half)\b)*)"
    rf"|(?P<belirsiz>\b(?:(?:tens|hundreds|thousands) of )?(?:dozens|hundreds|thousands|millions|billions|trillions)\b)"
    rf"|(?P<coklu>\b(?:double[sd]?|twice|triple[sd]?|thrice|quadruple)\b)"
    rf"|(?P<dozen>\ban? dozen\b)",
    re.I)


def _kelime_sayi_degeri(ifade: str) -> float | None:
    toplam, simdiki, gordu = 0.0, 0.0, False
    sozler = re.findall(r"[a-z]+", ifade.lower())
    for i, k in enumerate(sozler):
        if k in ("a", "an"):
            if i + 1 < len(sozler) and sozler[i + 1] == "half":
                continue                      # "seven and a half" = 7,5 (a → 1 değil)
            simdiki = 1.0
        elif k == "and":
            continue
        elif k == "half":
            simdiki += 0.5
            gordu = True
        elif k in _BIRLER:
            simdiki += _BIRLER[k]
            gordu = True
        elif k in _ONLAR:
            simdiki += _ONLAR[k]
            gordu = True
        elif k == "hundred":
            simdiki = (simdiki or 1.0) * 100
            gordu = True
        elif k in _CARPAN:
            toplam += (simdiki or 1.0) * _CARPAN[k]
            simdiki = 0.0
            gordu = True
    return (toplam + simdiki) if gordu else None


def sayilari_cikar(metin: str, ozne: str = "") -> list[dict]:
    """Metindeki sayısal iddialar: {ifade, deger|aralik, birim, aile, taban, boyut, cumle}."""
    bulunan: list[dict] = []
    for cumle in cumlelere_bol(metin) or [metin]:
        m_cumle = _maskele(cumle, ozne)
        eslesmeler = list(_RE_SAYI.finditer(m_cumle))
        _soz = re.findall(r"[A-Za-z]{4,}", cumle)
        baslik_bicimi = len(_soz) >= 3 and sum(w[0].isupper() for w in _soz) / len(_soz) >= 0.6
        for i, m in enumerate(eslesmeler):
            ifade = cumle[m.start():m.end()].strip()
            sonrasi = m_cumle[m.end():m.end() + 40]
            deger: float | None = None
            aralik = None
            us_carpan = 1.0
            if m.group("rakam"):
                try:
                    deger = float(m.group("rakam").replace(",", ""))
                    if m.group("us"):
                        # 19 Ara (denetim): "2.5×10^15" üç ayrı sayı (2,5 · 10 · 15) okunuyordu
                        us_carpan = 10.0 ** int(re.sub(r"^.*10\^?", "", m.group("us")).replace("−", "-"))
                        deger *= us_carpan
                except (ValueError, OverflowError):
                    continue
                for c in re.findall(r"[a-z]+", (m.group("rcarpan") or "").lower()):
                    deger *= _CARPAN[c]
            elif m.group("yarim"):
                deger = 0.5 * _CARPAN[re.findall(r"[a-z]+", ifade.lower())[-1]]
            elif m.group("kelime"):
                kelimeler = re.findall(r"[a-z]+", ifade.lower())
                # Özel ad içindeki sayı kelimesi ("Seven Sisters") sayı değildir
                # (Baş Harfleri Büyük yazılmış başlıklarda bu istisna uygulanmaz; ardından
                #  birim ya da sayı kelimesi geliyorsa da uygulanmaz: "Three Times Taller".)
                if (ifade[:1].isupper() and m.start() > 0 and not baslik_bicimi
                        and re.match(r"\s+[A-Z][a-z]", m_cumle[m.end():m.end() + 4] or "")
                        and not _birim_oku(sonrasi)[0]):
                    continue
                if kelimeler == ["one"]:
                    # "one side", "no one", "one of" sayısal iddia değil; "one percent" öyle
                    if not _OLCU_SONRASI.match(sonrasi.lstrip(" -")):
                        continue
                    # 19 Ara (denetim): "One day, it will explode." deyimdir (bir gün), süre değil
                    if re.match(r"\s+day(?:\s*,|\s+(?:it|we|you|they|this|that|the|a|an|our|its|humans?|"
                                r"someone|people|soon|may|might|will|could|in the)\b)", sonrasi, re.I):
                        continue
                    # 19 Ara (denetim): "One year there lasts 290 days" / "One day on Venus is…" —
                    # birimin TANIMI; iddia arkadaki sayıdadır (yanlış RED: t3 'One year').
                    if re.match(r"\s+(?:day|year|orbit|rotation)\s+(?:there|here|on\b|lasts|takes|is\b|equals|in\b|of\b)",
                                sonrasi, re.I):
                        continue
                deger = _kelime_sayi_degeri(ifade)
                if deger is None:
                    continue
            elif m.group("belirsiz"):
                k = re.findall(r"[a-z]+", ifade.lower())
                alt, ust = _BELIRSIZ[k[-1]]
                if len(k) == 3:      # "hundreds of millions"
                    carp = {"tens": 10, "hundreds": 100, "thousands": 1000}[k[0]]
                    alt, ust = alt * carp, alt * carp * 10
                aralik = (alt, ust)
            elif m.group("coklu"):
                deger = float(_COKLU[ifade.lower()])
            elif m.group("kesir"):
                k = re.findall(r"[a-z]+", ifade.lower())
                pay = {"one": 1, "two": 2, "three": 3, "four": 4, "a": 1, "an": 1}.get(k[0], 1) if len(k) > 1 else 1
                # "half the planet", "half of it" gibi bölüşümler ölçüm değildir
                # 19 Ara (denetim): "half of Earth's mass" de ölçümdür (kaçıyordu: olgu 0,692)
                if k[-1] == "half" and not re.match(
                        r"\s+(?:of |the |as |its )?(?:(?:the )?(?:earth|sun|moon|jupiter|mars)(?:'s|’s) )?"
                        r"(?:size|mass|width|diameter|distance|age|speed|"
                        r"radius|weight|gravity|brightness|light|sunlight|starlight|as )", sonrasi, re.I):
                    continue
                deger = pay * _KESIR[k[-1]]
            elif m.group("dozen"):
                deger = 12.0
            birim, aile, tuketilen = _birim_oku(sonrasi)
            if m.group("coklu"):
                birim, aile = "kat", "oran"
            # eksi sıcaklık: "minus 39 degrees", "(-39.1 °C)", "39 degrees below zero"
            if aile == "sicaklik" and deger is not None and (
                    re.search(r"(?:\b(?:minus|negative)\s+|(?:^|[\s(/;:])[-−]\s?)$", m_cumle[:m.start()], re.I)
                    or re.match(r"[\s\w°]{0,22}\bbelow(?: zero)?\b", sonrasi, re.I)):
                deger = -deger
            if m.group("rakam") and m.group("onyil"):
                birim, aile = "yilsayisi", ""
            # boyut bağlamı: bu sayı ile komşu sayılar arasındaki kelimeler
            sol = eslesmeler[i - 1].end() if i > 0 else 0
            sag = eslesmeler[i + 1].start() if i + 1 < len(eslesmeler) else len(m_cumle)
            # 19 Ara (denetim): cümlede iki sayı varsa bağlam YAN CÜMLE sınırında kesilir.
            # Önceden "forty times heavier than Earth and forty times wider" içindeki ikinci
            # sayının bağlamına "heavier" de giriyor, genişlik iddiası kütle olgusuyla doğrulanıyordu.
            if i > 0:
                ara = m_cumle[sol:m.start()]
                kesim = [x.end() for x in re.finditer(r"[,;:—–]| and | but | while | yet | with | in | at ", ara)]
                # önceki sayının birimi ("times", "Earth masses") ara metnin başındadır; atla
                sol = sol + (kesim[-1] if kesim else min(len(ara), _birim_oku(ara)[2]))
            if i + 1 < len(eslesmeler):
                ara = m_cumle[m.end():sag]
                kesim = re.search(r"[,;:—–]| and | but | while | yet ", ara)
                if kesim:
                    sag = m.end() + kesim.start()
            baglam = m_cumle[max(sol, m.start() - 45):min(sag, m.end() + 55)]
            # 19 Ara (denetim): tarihteki gün sayısı ("September 5, 1977") ölçüm değildir; olgu
            # satırındaki "5" metindeki "five times as massive" iddiasını doğruluyordu.
            tarih_gunu = bool(m.group("rakam") and not aile_on(sonrasi) and (
                re.search(_AY_ADI + r"\s+$", m_cumle[:m.start()]) or re.match(r"(?:st|nd|rd|th)?\s+" + _AY_ADI + r"\b", sonrasi)))
            # 19 Ara (denetim): yuvarlama yönü ve payı sayının ÖNÜNDEKİ niteleyiciden okunur:
            # "more than 250 years" (olgu 247,9) yanlış, "ten times heavier" (8,92) %12 sapma.
            onu = m_cumle[max(0, m.start() - 22):m.start()].lower()
            yon = ("alt" if re.search(r"(?:more than|over|above|at least|exceeds?|beyond|upwards of)\s+(?:an? )?$", onu)
                   else "ust" if re.search(r"(?:less than|under|below|fewer than|at most|up to|nearly|almost|"
                                           r"just under|not quite|short of)\s+(?:an? )?$", onu) else "")
            yaklasik = bool(re.search(r"(?:about|around|roughly|some|approximately|nearly|almost|close to|"
                                      r"~|≈|more than|over|less than|under|up to)\s+(?:an? )?$", onu))
            kayit = {"ifade": (ifade + " " + sonrasi[:tuketilen].strip(" -")).strip() if tuketilen else ifade,
                     "yon": yon, "yaklasik": yaklasik,
                     "tarih_gunu": tarih_gunu, "us_carpan": us_carpan,
                     "deger": deger, "aralik": aralik, "birim": birim, "aile": aile,
                     "boyut": _boyutlar(baglam), "cumle": cumle.strip(),
                     "bas": m.start(), "bit": m.end(),
                     "isik": bool(re.search(r"\blight\b", m_cumle, re.I))}
            if deger is not None and aile:
                kayit["taban"] = _taban_deger(deger, birim, aile)
            bulunan.append(kayit)
    return bulunan


def _tek_anlamli(v: float) -> bool:
    if v <= 0:
        return False
    us = math.floor(math.log10(v))
    oran = v / (10 ** us)
    return abs(oran - round(oran)) < 1e-9


def _yakin(v: float, f: float, yuvarlak: bool | None = None, pay: float = 0.15) -> bool:
    """Yuvarlama payı: %5; tek anlamlı basamağa yuvarlanmış sayıda %15
    ("seven hundred" ↔ 730, "forty" ↔ 39,1, "three" ↔ 3,44).
    `yuvarlak`: birim çevrilmiş (taban) değerler karşılaştırılırken özgün sayının
    tek basamaklı olup olmadığı dışarıdan verilir ("twenty thousand light-years" ↔ 18,900)."""
    if f == 0:
        return v == 0
    fark = abs(v - f) / abs(f)
    if yuvarlak is None:
        yuvarlak = _tek_anlamli(v)
    return fark <= 0.05 or (fark <= pay and yuvarlak)


def _yildan_sure(s: dict, olgu_sayilari: list[dict]) -> bool:
    """"almost fifty years" / "a thousand years ago" ↔ olgudaki YIL (1977, 1054): geçen süre.

    # 19 Ara (denetim): olgu bloğuna dayanan "It has been flying for almost fifty years"
    # (fırlatma 1977) ve "exploded almost a thousand years ago" (1054) yanlış RED oluyordu.
    Yalnız geçmişe bakan bağlamda ("ago", "for", "since", "old"…) ve pay ±1,5 yıl / %5.
    """
    if s.get("aile") != "sure" or s.get("birim") != "yil" or s.get("deger") is None or s["deger"] < 5:
        return False
    if not re.search(r"\b(ago|since|for|over|old|been|past|last|later|after|earlier|before)\b", s.get("cumle", ""), re.I):
        return False
    try:
        import datetime as _dt
        simdi = _dt.date.today().year
    except Exception:
        return False
    v = s["deger"]
    for o in olgu_sayilari:
        ov = o.get("deger")
        if (ov is not None and not o.get("aile") and 800 <= ov <= simdi and float(ov).is_integer()
                and re.fullmatch(r"\d{3,4}", o.get("ifade", "").strip().rstrip(",;"))   # "1977," (tarih içinde)
                and abs((simdi - ov) - v) <= max(1.5, 0.05 * v)):
            return True
    return False


_KATI_BOYUT = {"kutle", "yogunluk", "uzaklik", "boyut", "sicaklik", "parlaklik", "cekim", "isinim"}
_AY_ADI = (r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
           r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?")
_FIZIKSEL_AILE = {"uzunluk", "sure", "hiz", "sicaklik", "yogunluk", "kutle", "alan"}
_GORELI_NESNE = {"sun": r"\b(?:suns?|solar|sun's)\b", "earth": r"\bearth(?:s|'s)?\b",
                 "jupiter": r"\bjupiter(?:s|'s)?\b", "moon": r"\b(?:moons?|lunar)\b",
                 "milky way": r"\bmilky ways?\b"}


def _goreli_nesne(ifade: str) -> str:
    kucuk = ifade.lower().replace("’", "'")
    for ad, desen in _GORELI_NESNE.items():
        if re.search(desen, kucuk):
            return ad
    return ""


def _yil_gibi(s: dict) -> bool:
    v = s.get("deger")
    return (v is not None and s.get("aile") in ("", None) and 1500 <= v <= 2100
            and float(v).is_integer() and not re.search(r"[a-z]", s.get("ifade", "").rstrip("s").lower()))


def _karsilik_var(s: dict, olgu_sayilari: list[dict], olgu_metni: str) -> bool:
    if s["aralik"]:
        alt, ust = s["aralik"]
        if re.search(rf"\b{re.escape(s['ifade'].split()[-1])}\b", olgu_metni, re.I):
            return True
        return any(o["deger"] is not None and alt <= o["deger"] < ust for o in olgu_sayilari)
    v = s["deger"]
    yuvarlak = _tek_anlamli(v)
    # 19 Ara (denetim): tek anlamlı yuvarlak sayıda pay %15 → niteleyicisiz ("ten times heavier")
    # %10; "about/roughly/nearly…" ile %15 kalır (t3: 8,92 ↔ "ten times heavier" geçiyordu).
    pay = 0.15 if s.get("yaklasik") else 0.10

    def _yk(a: float, b: float, y: bool | None = None) -> bool:
        return _yakin(a, b, y, pay)
    # 19 Ara (denetim): YÖN. "more than X" → olgu X'ten büyük olmalı; "nearly/less than X" → küçük.
    # Aynı aile (ya da ikisi de birimsiz) olgularda yönü tutmayan değer aday olmaktan çıkar.
    if s.get("yon") and not s.get("_yon_suzuldu"):
        sv = s.get("taban", v)
        kalan = []
        for o in olgu_sayilari:
            if o.get("deger") is not None and (o.get("aile") or "") == (s.get("aile") or ""):
                ov = o.get("taban", o["deger"]) if s.get("aile") else o["deger"]
                if s["yon"] == "alt" and ov < sv * 0.999:
                    continue
                if s["yon"] == "ust" and ov > sv * 1.001:
                    continue
            kalan.append(o)
        return _karsilik_var(dict(s, _yon_suzuldu=True), kalan, olgu_metni)
    # Küçük sayma sözleri ("two sides", "three stars") ölçüm iddiası sayılmaz:
    # kapıyı boşuna yeniden üretime sokmasın (yeniden üretim = 1 Gemini çağrısı).
    # 19 Ara (denetim): kesir ("half of Earth's mass" = 0,5) sayma sözü değildir, ölçümdür.
    if not s["aile"] and v <= 3 and float(v).is_integer() and re.fullmatch(r"[A-Za-z]+", s["ifade"].strip()):
        return True
    # Yıl / on yıl ("1846", "the 1960s"): yüzde payı anlamsız → birebir (on yılda aynı on yıl)
    if _yil_gibi(s):
        for o in olgu_sayilari:
            if o["deger"] is None:
                continue
            if s["birim"] == "yilsayisi":
                if v <= o["deger"] < v + 10 and float(o["deger"]).is_integer():
                    return True
            elif o["deger"] == v:
                return True
        return False
    if _yildan_sure(s, olgu_sayilari):
        return True
    s_nesne = _goreli_nesne(s["ifade"]) if s["birim"] == "goreli" else ""
    for o in olgu_sayilari:
        if o["deger"] is None:
            continue
        if bool(o.get("tarih_gunu")) != bool(s.get("tarih_gunu")):
            continue
        # 19 Ara (denetim): çap = 2 × yarıçap. Olgu "radius: ~5.5 light-years" iken "11 light-years
        # across" doğrudur (yanlış RED'di); tersine "5.5 light-years across" YANLIŞTIR (kaçıyordu).
        if s["aile"] == "uzunluk" and o["aile"] == "uzunluk" and "taban" in s and "taban" in o:
            s_cap = bool(re.search(r"\b(?:across|wide|diameter|span|spans)\b", s.get("cumle", "")[max(0, s["bit"] - 5):s["bit"] + 60], re.I))
            o_yaricap = bool(re.search(r"\bradius\b", o.get("etiket_ya_da_onu", ""), re.I))
            o_cap = bool(re.search(r"\b(?:across|wide|diameter|span|spans|size|dimensions)\b", o.get("etiket_ya_da_onu", ""), re.I))
            s_yaricap = bool(re.search(r"\bradius\b", s.get("cumle", "")[max(0, s["bas"] - 40):s["bit"] + 40], re.I))
            if s_cap and o_yaricap and not o_cap:
                if _yk(s["taban"], 2 * o["taban"], yuvarlak):
                    return True
                continue
            if s_yaricap and o_cap and not o_yaricap:
                if _yk(2 * s["taban"], o["taban"], yuvarlak):
                    return True
                continue
        # yüzde ↔ oran: "80 percent of Earth's gravity" ↔ "surface gravity: 0.817 g"
        if (s["birim"] == "yuzde" and not o["aile"] and 0 < o["deger"] < 10
                and (s["boyut"] & o["boyut"] & {"cekim", "kutle", "boyut", "parlaklik", "yogunluk"})
                and _yk(v / 100.0, o["deger"])):
            return True
        # boyut uyumu: ikisi de belliyse kesişmeli (kütle ≠ yoğunluk, uzaklık ≠ çap).
        # Yalnız uzunluk ve oran/birimsiz sayılarda uygulanır: diğer ailelerde birim
        # özelliği zaten belirler ve bağlam sözcükleri yanlış RED üretir.
        sb, ob = s["boyut"] & _KATI_BOYUT, o["boyut"] & _KATI_BOYUT
        if sb and ob and not (sb & ob) and s["aile"] in ("uzunluk", "oran", ""):
            continue
        # fiziksel birimli iddia birimsiz bir olgu sayısıyla doğrulanamaz
        # ("seven light-years" ↔ "known planets: 7" eşleşmez)
        if s["aile"] in _FIZIKSEL_AILE and o["aile"] != s["aile"] and not (
                s["aile"] == "sure" and o["birim"] == "ly"):
            continue
        if not s["aile"] and o["aile"] in _FIZIKSEL_AILE:
            continue
        # "two thousand Milky Ways" yalnız Samanyolu'ndan söz eden bir olguyla eşleşir
        if s_nesne and not re.search(_GORELI_NESNE[s_nesne], o.get("cumle", "").lower().replace("’", "'")):
            continue
        # olgu bir aralıksa ("408–548 light-years") arasındaki her değer geçerlidir
        if "menzil_alt" in o and (s["aile"] == o["aile"] or not (s["aile"] and o["aile"])):
            sv = s.get("taban", v) if s["aile"] else v
            ust = o.get("taban", o["deger"]) if o["aile"] else o["deger"]
            if o["menzil_alt"] * 0.95 <= sv <= ust * 1.05:
                return True
        if s["aile"] and o["aile"]:
            if s["aile"] == o["aile"]:
                if s["aile"] in ("uzunluk", "sure", "hiz"):
                    if _yk(s["taban"], o["taban"], yuvarlak):
                        return True
                elif s["aile"] == "sicaklik":
                    if "derece" in (s["birim"], o["birim"]):
                        if _yk(v, o["deger"]):
                            return True
                    elif _yk(s["taban"], o["taban"], yuvarlak) and (
                            s["birim"] == o["birim"] or abs(s["taban"] - o["taban"]) <= 0.03 * max(o["taban"], 1)):
                        return True
                elif _yk(v, o["deger"]):
                    return True
            elif (s["aile"] == "sure" and s["birim"] == "yil" and o["birim"] == "ly"
                  and s["isik"] and _yk(v, o["deger"])):
                return True      # ışığın yolculuk süresi = ışık yılı cinsinden uzaklık
            continue
        if _yk(v, o["deger"]):
            return True
    return False


def olgu_satirlari(haber: dict) -> list[str]:
    """haberler.json öğesindeki 'olgular' alanını düz satır listesine çevirir.
    Kabul edilen biçimler: [str, …] · [{etiket/deger/birim/kaynak…}, …] · {ad: değer} · str.
    Alan yoksa / boşsa [] (eski format → sayı kapısı çalışmaz, yalnız talimat sıkılaşır).

    KONU paketi öğeye 'ozet' (kaynaktan çekilmiş Wikipedia giriş özeti) de yazıyor;
    özet cümleleri de doğrulanmış kaynak sayılır ve "summary: …" satırı olarak eklenir
    (ör. Boötes Void'de infobox olgusu yok ama özet "60 galaxies", "62 megaparsecs" diyor)."""
    haber = haber or {}
    o = haber.get("olgular")
    ozet_satirlari: list[str] = []
    try:
        # 19 Ara (denetim): özet YALNIZ kaynaktan çekilmişse olgudur. Evergreen listesindeki
        # 'ozet' editör sloganıdır ("Raging for over 350 years", "Olympus Mons is three times
        # Everest" — ikisi de YANLIŞ); "summary:" diye SOURCE FACTS bloğuna giriyor ve sayı
        # kapısını bu yanlışlara göre açıyordu (15/15 evergreen). Reddit/HN özeti de kaynak değil.
        if haber.get("kaynak") == "olgu-havuzu" or (o and haber.get("kaynak") != "gemini-fallback"):
            for c in cumlelere_bol(str(haber.get("ozet") or ""))[:8]:
                c = re.sub(r"\s+", " ", c).strip()
                if len(c) >= 20:
                    ozet_satirlari.append("summary: " + c[:300])
    except Exception:
        ozet_satirlari = []
    if not o:
        return ozet_satirlari
    satirlar: list[str] = []
    try:
        if isinstance(o, str):
            satirlar = o.splitlines()
        elif isinstance(o, dict):
            satirlar = [f"{k}: {v}" for k, v in o.items()]
        else:
            for oge in o:
                if isinstance(oge, str):
                    satirlar.append(oge)
                elif isinstance(oge, dict):
                    etiket = next((oge[k] for k in ("etiket", "ad", "alan", "label", "name", "ozellik") if oge.get(k)), "")
                    deger = next((oge[k] for k in ("deger", "value", "metin", "olgu", "text") if oge.get(k) not in (None, "")), "")
                    birim = oge.get("birim") or oge.get("unit") or ""
                    if deger != "":
                        satirlar.append(f"{etiket}: {deger} {birim}".strip(": ").strip())
                    else:
                        satirlar.append("; ".join(f"{k}: {v}" for k, v in oge.items()
                                                  if k not in ("kaynak", "source", "url") and v not in (None, "")))
                elif oge is not None:
                    satirlar.append(str(oge))
    except Exception:
        return []
    temiz = [re.sub(r"\s+", " ", str(s)).strip(" -•\t")[:300] for s in satirlar]
    temiz = [s for s in temiz if s][:24]
    # KONU paketi özet cümlelerini 'olgular'a kendisi de koyabiliyor → aynı cümle iki kez gitmesin
    birlesik = " ".join(temiz)
    return temiz + [o for o in ozet_satirlari if o[len("summary: "):][:60] not in birlesik]


def _sayisiz_ihlaller(metin: str, ozne: str = "") -> list[dict]:
    """OLGUSUZ kip: doğrulanacak kaynak yok → metinde ölçüm sayısı OLMAMALI.
    Küçük sayma sözleri ("two moons", "one side") ve sıfır serbesttir."""
    eksik = []
    for s in sayilari_cikar(metin, ozne):
        if s["deger"] == 0:
            continue
        if (not s["aile"] and s["deger"] is not None and s["deger"] <= 3
                and re.fullmatch(r"[A-Za-z]+", s["ifade"].strip())):
            continue
        eksik.append({"ifade": s["ifade"], "cumle": s["cumle"]})
    return eksik


def yon_ihlalleri(metin: str, olgular: list[str]) -> list[dict]:
    """Sayı taşımayan yön/kıyas iddiaları (olgu_kaynak.yon_ihlalleri — tek doğruluk kaynağı).
    FAIL-SOFT: olgu_kaynak yoksa/patlarsa [] (kapı eski davranışına döner)."""
    try:
        import olgu_kaynak as _ok
        bulunan = _ok.yon_ihlalleri(metin, list(olgular))
    except Exception:
        return []
    cumleler = cumlelere_bol(metin) or [metin]
    cikti = []
    for ifade, _neden in bulunan:
        cumle = next((c for c in cumleler if ifade in c), metin)
        cikti.append({"ifade": ifade, "cumle": cumle.strip(), "yon": True})
    return cikti


_RE_YUZEY_ADI = re.compile(r"\b[A-Z][a-z]+(?: [A-Z][a-z]+)? (?:Mare|Mons|Montes|Lacus|Planitia|Patera|Chasma|"
                           r"Regio|Vallis|Planum|Crater|Sinus|Rupes|Dorsum|Tholus)\b")


def _ad_norm(x: str) -> str:
    return re.sub(r"[\s\-–_.'’]", "", (x or "").lower())


def ad_ihlalleri(metin: str, olgular: list[str], ozne: str = "") -> list[dict]:
    """Olgu bloğunda ve özne adında GEÇMEYEN katalog adı / yüzey şekli adı → ihlal.

    # 19 Ara (denetim): "Gliese 581g holds a permanent liquid ocean" (çürütülmüş başka gezegen)
    # ve "Krao Mare is the largest sea on Titan" (ad hatası; doğrusu Kraken Mare) iki kapıdan
    # da geçiyordu. Kural istemde zaten var ("SOURCE FACTS = ONLY numbers and NAMES").
    Yalnız önekli katalog adları (TOI-, Gliese, HD, NGC…) ve Mare/Mons/Lacus… adları
    denetlenir: genel özel adlar (Earth, NASA, Hubble) yanlış RED üretmesin diye dışarıda.
    """
    if not olgular or not metin:
        return []
    blok = _ad_norm(" ".join(olgular) + " " + (ozne or ""))
    cumleler = cumlelere_bol(metin) or [metin]
    cikti, gorulen = [], set()
    gorevler = [m.span() for m in _RE_GOREV.finditer(metin)]
    for desen in (_RE_KOD_ONEKLI, _RE_YUZEY_ADI):
        for m in desen.finditer(metin):
            ad = m.group().strip()
            if any(ga <= m.start() and m.end() <= gb for ga, gb in gorevler) or _KOD_DEGIL.match(ad):
                continue
            n = _ad_norm(ad)
            if not n or n in gorulen or n in blok:
                continue
            gorulen.add(n)
            cumle = next((c for c in cumleler if ad in c), metin)
            # nesnenin kendi takma adı ("Betelgeuse (HD 39801) is…") yanlış RED olmasın:
            # özne adının HEMEN yanında (±25 karakter) geçen KATALOG adı denetlenmez.
            # Yüzey adları (Krao Mare … on Titan) bu istisnaya girmez.
            if (ozne and desen is _RE_KOD_ONEKLI
                    and _ad_norm(ozne) in _ad_norm(metin[max(0, m.start() - 25):m.end() + 25])):
                continue
            cikti.append({"ifade": ad, "cumle": cumle.strip(), "ad": True})
    return cikti


def sayi_kapisi(metin: str, olgular: list[str], ozne: str = "", sayisiz: bool = False) -> list[dict]:
    """Metindeki sayıların olgu bloğunda karşılığı olmayanları döndürür
    ([] = geçti). Yazılı sayılar dahildir ("forty" = 40). Katalog adlarındaki
    rakamlar sayı sayılmaz. Olgu bloğu boşsa kapı ÇALIŞMAZ ([] döner) —
    `sayisiz=True` ise tersine HİÇBİR ölçüm sayısına izin verilmez (olgusuz konu).

    # 19 Ara (denetim): yön/kıyas iddiaları ("less starlight than Earth", "barely larger",
    # "past Jupiter's orbit") da burada denetlenir (olgu_kaynak.yon_ihlalleri ile ortak).
    """
    if not olgular:
        return _sayisiz_ihlaller(metin, ozne) if sayisiz else []
    olgu_metni = "\n".join(olgular)
    olgu_sayilari: list[dict] = []
    for satir in olgular:
        bulunan = sayilari_cikar(satir, ozne)
        # satır etiketi ("distance from Earth:", "density:") satırdaki TÜM sayıların özelliğidir
        etiket = satir.split(":", 1)[0] if ":" in satir[:60] else ""
        etiket_boyut = _boyutlar(etiket) if etiket and not etiket.lower().startswith("summary") else set()
        # "408–548 light-years", "24,000 to 28,000 light-years": aralık → arası da doğrudur
        for b1, b2 in zip(bulunan, bulunan[1:]):
            if (b1["cumle"] == b2["cumle"] and b1["deger"] is not None and b2["deger"] is not None
                    and b1["deger"] < b2["deger"]
                    and re.fullmatch(r"\s*(?:[–—-]|to|and)\s*~?", b2["cumle"][b1["bit"]:b2["bas"]] or "x")
                    and (b2["cumle"][b1["bit"]:b2["bas"]].strip() != "and"
                         or re.search(r"\bbetween\s*$", b2["cumle"][:b1["bas"]]))):
                # 19 Ara (denetim): "1.26–2.5×10^15" — üs aralığın İKİ ucuna da aittir; alt uç 1,26
                # kalınca 1,26…2,5e15 aralığı her küçük sayıyı ("five times as massive") doğruluyordu.
                if b2.get("us_carpan", 1.0) != 1.0 and b1.get("us_carpan", 1.0) == 1.0:
                    b1["deger"] = b1["deger"] * b2["us_carpan"]
                    if b1["deger"] >= b2["deger"]:
                        continue
                if not b1["aile"] and b2["aile"]:
                    b1.update(birim=b2["birim"], aile=b2["aile"])
                    b1["taban"] = _taban_deger(b1["deger"], b1["birim"], b1["aile"])
                b2["menzil_alt"] = b1.get("taban", b1["deger"]) if b2["aile"] else b1["deger"]
                b1["boyut"] = set(b1["boyut"]) | set(b2["boyut"])
        for b in bulunan:
            # çap/yarıçap ayrımı için: etiketli satırda etiket, özet cümlesinde sayının ÖNÜNDEKİ sözler
            b["etiket_ya_da_onu"] = etiket if etiket_boyut or (etiket and not etiket.lower().startswith("summary")) \
                else b["cumle"][max(0, b["bas"] - 40):b["bit"] + 45]
            b["boyut"] = set(b["boyut"]) | etiket_boyut
            b["cumle"] = satir
        olgu_sayilari += bulunan
    # Çevrim satırları: km ↔ mil ve °C/K ↔ °F Python'da hesaplanır, serbesttir.
    eksik = []
    for s in sayilari_cikar(metin, ozne):
        if s["deger"] == 0:
            continue
        if not _karsilik_var(s, olgu_sayilari, olgu_metni):
            eksik.append({"ifade": s["ifade"], "cumle": s["cumle"]})
    eksik += [y for y in yon_ihlalleri(metin, olgular) if not any(y["cumle"] == e["cumle"] for e in eksik)]
    try:
        eksik += [y for y in ad_ihlalleri(metin, olgular, ozne) if not any(y["cumle"] == e["cumle"] for e in eksik)]
    except Exception:
        pass       # FAIL-SOFT: ad kapısı patlarsa sayı kapısı eski davranışıyla sürer
    return eksik


def sayi_adedi(metin: str, ozne: str = "") -> int:
    return len(sayilari_cikar(metin, ozne))


# ═══════════════════════════════════════════════════════════════════════════
# KALIP KAPISI — hazır cümle, prompt örneği kopyası, şablon kapanış
# ═══════════════════════════════════════════════════════════════════════════
# 19 Ara ÖLÇÜM (29 yayınlanmış senaryo): "And it gets stranger." 22/29, hazır üç
# re-hook'tan biri 29/29, "Would you …?" kapanışı 21/29, 29/29 soruyla bitiyor;
# run 889 açılışı ("Black holes devour entire galaxies.") ve kapanışı ("The universe
# still hides countless wonders like this one.") eski prompt örneklerinin birebir kopyası.
ESKI_KALIPLAR = (
    "it gets stranger", "it gets weirder", "then it gets worse", "it gets even stranger",
    "not the mystery", "not the strangest part", "there's a catch", "there is a catch",
    "here's the twist", "here is the twist", "but wait", "the universe still hides",
    "countless wonders", "cover next", "explore next", "hit subscribe", "subscribe for",
    "like and subscribe", "comment below", "let me know in the comments",
    "nightmare fuel", "far more extreme than our imagination",
)
# Eski prompt'un örnek cümleleri — modelin ezberinden çıktıya sızmasın diye kalıcı liste.
ESKI_ORNEK_CUMLELER = (
    "Jupiter has 95 known moons.", "This star explodes every year.",
    "Black holes spin near light speed.", "This star explodes every single year.",
    "Neutron stars spin 700 times per second.", "Saturn would float in a giant bathtub.",
    "Beyond Neptune, ice worlds hide secrets.", "13.8 billion years and counting.",
    "Black holes devour entire galaxies.", "Light cannot escape this region of space.",
    "Something strange happens inside neutron stars.", "JWST found a galaxy that shouldn't exist.",
    "Quasars outshine entire galaxies combined.", "The Veil Nebula glows where a star once died.",
    "Pluto is smaller than the USA.", "Jupiter could fit 1,300 Earths.",
    "The universe still hides countless wonders like this one.",
    "Would you visit this planet?", "Mars or Europa — where first?",
    "Which cosmic mystery should we cover next?", "Hit subscribe for daily cosmic facts.",
    "Subscribe for one cosmic fact daily.",
)
DOLGU_KELIMELER = ("massive", "giant", "cosmic", "bizarre", "incredible", "mysterious", "amazing", "extreme")


def _normal(cumle: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"[’']", "", cumle.lower())).strip()


def tirnakli_ornekler(*metinler: str) -> list[str]:
    """Prompt metinlerindeki tırnak içi örnek cümleler (≥3 kelime)."""
    cikti: list[str] = []
    for t in metinler:
        for m in re.finditer(r'"([^"\n]{8,140})"', t or ""):
            if len(m.group(1).split()) >= 3:
                cikti.append(m.group(1))
    return cikti


def kalip_kapisi(senaryo: str, ornek_cumleler: tuple | list = (), gecmis_cumleler: tuple | list = (),
                 soru_kapanis_serbest: bool = False) -> list[str]:
    """Şablon/kopya kapısı. Boş liste = geçti."""
    sorun: list[str] = []
    cumleler = cumlelere_bol(senaryo)
    if not cumleler:
        return ["The script is empty."]
    kucuk = re.sub(r"[’]", "'", senaryo.lower())
    for k in ESKI_KALIPLAR:
        if k in kucuk:
            sorun.append(f'STOCK PHRASE: "{k}" is a banned filler line. Make the turn with a real fact instead.')
    ornek_n = {_normal(o) for o in list(ornek_cumleler) + list(ESKI_ORNEK_CUMLELER)}
    gecmis_n = {_normal(g) for g in gecmis_cumleler}
    for c in cumleler:
        n = _normal(c)
        if len(n.split()) < 3:
            continue
        if n in ornek_n:
            sorun.append(f'COPIED EXAMPLE: "{c}" is copied word for word from the instructions. Write your own sentence about THIS topic.')
        elif len(n.split()) >= 4 and n in gecmis_n:
            sorun.append(f'REPEATED SENTENCE: "{c}" was already used in a recent video. Write a new one.')
    son = cumleler[-1]
    if re.match(r"^\W*would you\b", son, re.I):
        sorun.append(f'ENDING: "{son}" is the worn-out "Would you ...?" closer. End as the STORY SHAPE says.')
    elif re.match(r"^\W*(which|what)\b.*\b(next|should we)\b", son, re.I):
        sorun.append(f'ENDING: "{son}" is a generic "what next" closer. End as the STORY SHAPE says.')
    elif "?" in son and not soru_kapanis_serbest:
        sorun.append(f'ENDING: "{son}" is a question. This story shape must END WITH A STATEMENT (a concrete fact that points back to the opening).')
    elif "?" in son and soru_kapanis_serbest and not re.search(r"\bor\b", son, re.I):
        sorun.append(f'ENDING: "{son}" must offer two concrete options from the script joined by "or".')
    if re.search(r"\b(subscribe|like and|share this|comment)\b", son, re.I):
        sorun.append("ENDING: no subscribe/like/comment/share request.")
    if re.search(r"^\s*(?:[A-Z][A-Z ]{2,}:|\d+[.)]\s|[-*#])", senaryo, re.M):
        sorun.append("FORMAT: the script must be plain spoken sentences — no labels, lists or headings.")
    return sorun


def dolgu_sayisi(senaryo: str) -> int:
    kucuk = senaryo.lower()
    return sum(len(re.findall(rf"\b{k}\b", kucuk)) for k in DOLGU_KELIMELER)


def kelime_kapisi(senaryo: str, asgari: int, azami: int) -> list[str]:
    n = kelime_say(senaryo)
    if n < asgari:
        return [f"LENGTH: the script is {n} spoken words; it must be {asgari}-{azami}. Add one more concrete detail from the facts (no new numbers)."]
    if n > azami:
        return [f"LENGTH: the script is {n} spoken words; it must be {asgari}-{azami}. Cut the weakest sentence."]
    return []


# ═══════════════════════════════════════════════════════════════════════════
# ESKİ ARAYÜZ — hook_skor_ver (seslendirici + CLI)
# ═══════════════════════════════════════════════════════════════════════════
def hook_skor_ver(senaryo: str) -> tuple[int, str, str]:
    """Returns (skor, sebep, onerilen_alt_hook).

    19 Ara: tasarruf modunda SAHTE "10/10 — tasarruf modu" yerine deterministik
    Python puanı döner (0 Gemini çağrısı). Gemini yolu yalnız GEMINI_TASARRUF
    kapalıyken çalışır; orada da hata/parse sorunu artık sahte 10 değil,
    deterministik puandır."""
    ilk_cumle = acilis_cumlesi(senaryo)
    if not ilk_cumle: return 0, "boş senaryo", ""

    d_skor, d_sebep = hook_puani(senaryo)

    import os as _os
    if _os.environ.get("GEMINI_TASARRUF") == "1":
        return d_skor, f"{d_sebep} (deterministik; Gemini çağrılmadı)", ""
    if len(ilk_cumle.split()) > 12:
        ilk_cumle = " ".join(ilk_cumle.split()[:12]) + "..."

    try:
        import bridge
    except ImportError:
        return d_skor, f"{d_sebep} (bridge yok; deterministik)", ""

    prompt = f'Score this Shorts hook (first sentence only):\n\n"{ilk_cumle}"\n\nReturn JSON.'

    try:
        cevap = bridge.gemini_metin_uret(
            prompt=prompt, sistem_promptu=SISTEM,
            sicaklik=0.3, max_token=200,
        )
        import json
        m = re.search(r"\{.*\}", cevap, re.DOTALL)
        if not m: return d_skor, f"{d_sebep} (Gemini parse edilemedi; deterministik)", ""
        d = json.loads(m.group())
        # Deterministik kapı kesin ihlal buluyorsa Gemini'nin iyimser puanı onu ezemez.
        g_skor = int(d.get("score", d_skor))
        return min(g_skor, d_skor + 2), d.get("reason", "—"), d.get("alt_hook", "")
    except Exception as h:
        return d_skor, f"{d_sebep} (Gemini hata: {str(h)[:80]}; deterministik)", ""


def main():
    if len(sys.argv) < 2:
        print("Kullanım: python hook_predictor.py 'senaryo metni'")
        return 1
    skor, sebep, alt = hook_skor_ver(sys.argv[1])
    print(f"Hook skor: {skor}/10")
    print(f"Sebep: {sebep}")
    if alt: print(f"Önerilen alternatif: {alt}")
    for s in acilis_kapisi(sys.argv[1]):
        print(f"Kapı: {s}")
    return 0 if skor >= 6 else 1


if __name__ == "__main__":
    sys.exit(main())

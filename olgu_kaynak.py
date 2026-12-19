"""
olgu_kaynak.py — konu için GERÇEK olgu çekici + deterministik sayı kapısı.

# 19 Ara: NEDEN VAR. Ölçüm (29 koşu, 12-19 Ara): konu başlığını da sayıları da
# Gemini uyduruyordu; kaynakla karşılaştırılan 19 iddianın 12'si yanlıştı
# ("TOI-849b sudan 40 kat yoğun" → gerçek 5,2 g/cm³; "TOI-715 b 42 ışık yılı"
# → 42 PARSEK = 137 ışık yılı). Wikipedia URL'si hiç okunmuyordu.
# Bu modül konu seçildikten SONRA olguları kaynaktan çeker:
#   1) Wikipedia (tek istek: giriş özeti + 0. bölüm wikitext'i → infobox alanları)
#   2) Ötegezegense NASA Exoplanet Archive TAP (anahtarsız, pscomppars tablosu)
# ve kısa, birimli, kaynaklı satırlar üretir:
#   "radius: 3.64 Earth radii (NASA Exoplanet Archive)"
# Olgular İNGİLİZCE ve ondalık NOKTAYLA yazılır: tüketici İngilizce senaryo
# istemi + aşağıdaki sayı kapısıdır (Türkçe virgül ikisini de bozar).
#
# 0 Gemini çağrısı. Anahtar/secret yok. Her ağ isteği zaman aşımlı; her hata
# None/boş döner (FAIL-SOFT: çağıran konuyu atlar, koşu ölmez).

Dışa açık:
    olgulari_topla(konu)          -> dict | None
    sayi_kapisi(metin, olgular, ozet="", adlar=()) -> list[str]   (ihlal listesi)
    supheli_mi(ozet)              -> str | None
"""
from __future__ import annotations

import html
import math
import re
import time

import requests

KULLANICI_AJANI = {"User-Agent": "astro-facts-fetcher/1.0 (python-requests)"}
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_REST = "https://en.wikipedia.org/api/rest_v1/page/summary/"
NASA_TAP = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
ZAMAN_ASIMI = 12          # sn — tek istek
NASA_ZAMAN_ASIMI = 20     # sn — TAP daha yavaş (ölçüm 19 Ara: 1-4 sn)
BEKLEME_TAVANI = 8        # sn — 429 Retry-After için üst sınır
AZAMI_OLGU = 24           # haberler.json'a yazılacak en çok satır
AZAMI_OZET_CUMLE = 4      # özetten olgu satırına alınacak sayılı cümle

# Çürütülmüş / aday / kuramsal nesne süzgeci (Gliese 581g vakası: Wikipedia ilk
# cümle "was a candidate exoplanet"). İlk iki cümlede geçerse konu ALINMAZ.
_SUPHELI = re.compile(
    r"\b(candidate|unconfirmed|hypothetical|hypothesi[sz]ed|disputed|refuted|retracted|"
    r"doubtful|putative|purported|dubious|fictional)\b", re.I)


def supheli_mi(ozet: str) -> str | None:
    """Özetin ilk iki cümlesinde aday/çürütülmüş/kuramsal ifadesi varsa o kelimeyi döner."""
    ilk = " ".join(re.split(r"(?<=[.!?])\s+", (ozet or "").strip())[:2])
    m = _SUPHELI.search(ilk)
    return m.group(0).lower() if m else None


# ---------------------------------------------------------------------------
# AĞ
# ---------------------------------------------------------------------------
# Ağ sayaçları — haberci "kaynak erişilemiyor" durumunu buradan anlar ve olgu aşamasını
# erken keser (6 aday × 5 deneme × 12 sn zaman aşımı beklenmesin).
DURUM = {"istek": 0, "ag_hatasi": 0, "kisit_429": 0}


def _get(url: str, params: dict | None, zaman_asimi: float, deneme: int = 3):
    """Zaman aşımlı GET. 429'da Retry-After kadar (tavanlı) bekler. Hata → None."""
    for d in range(deneme):
        DURUM["istek"] += 1
        try:
            r = requests.get(url, params=params, headers=KULLANICI_AJANI, timeout=zaman_asimi)
        except requests.RequestException as hata:
            DURUM["ag_hatasi"] += 1
            print(f"[olgu] ağ hatası ({type(hata).__name__}) {url[:60]} — deneme {d + 1}/{deneme}", flush=True)
            time.sleep(1.5)
            continue
        if r.status_code == 429:
            DURUM["kisit_429"] += 1
            try:
                bekle = float(r.headers.get("retry-after", "3"))
            except ValueError:
                bekle = 3.0
            time.sleep(min(bekle + 1, BEKLEME_TAVANI))
            continue
        if r.status_code == 200:
            return r
        if r.status_code in (400, 404):
            return None
        time.sleep(1.5)
    return None


def wiki_cek(baslik: str) -> dict | None:
    """Tek istekte özet + infobox wikitext'i. Olmazsa REST özetine düşer (wikitext'siz)."""
    r = _get(WIKI_API, {
        "action": "query", "titles": baslik, "redirects": 1, "format": "json", "formatversion": 2,
        "prop": "revisions|extracts|description|pageprops", "rvprop": "content", "rvsection": 0,
        "rvslots": "main", "exintro": 1, "explaintext": 1, "ppprop": "disambiguation",
    }, ZAMAN_ASIMI)
    if r is not None:
        try:
            p = r.json()["query"]["pages"][0]
            if not p.get("missing"):
                wt = ""
                try:
                    wt = p["revisions"][0]["slots"]["main"]["content"]
                except (KeyError, IndexError, TypeError):
                    wt = ""
                return {
                    "baslik": p.get("title", baslik),
                    "ozet": (p.get("extract") or "").strip(),
                    "tanim": p.get("description", "") or "",
                    "wikitext": wt,
                    "anlam_ayrimi": "disambiguation" in (p.get("pageprops") or {}),
                }
            return None
        except (ValueError, KeyError, IndexError, TypeError):
            pass
    # Yedek: REST summary (ayrı uç; yalnız özet verir)
    r = _get(WIKI_REST + requests.utils.quote(baslik.replace(" ", "_"), safe=""), None, ZAMAN_ASIMI, deneme=2)
    if r is None:
        return None
    try:
        j = r.json()
    except ValueError:
        return None
    if j.get("type") not in ("standard", "disambiguation"):
        return None
    return {"baslik": j.get("title", baslik), "ozet": (j.get("extract") or "").strip(),
            "tanim": j.get("description", "") or "", "wikitext": "",
            "anlam_ayrimi": j.get("type") == "disambiguation"}


_NASA_SUTUN = ("pl_name,hostname,pl_rade,pl_bmasse,pl_orbper,pl_eqt,pl_dens,pl_insol,"
               "sy_dist,disc_year,discoverymethod,pl_orbsmax,sy_pnum,st_teff")


def nasa_cek(pl_name: str) -> dict | None:
    """NASA Exoplanet Archive pscomppars — yalnız ONAYLI gezegenler. Yoksa None."""
    ad = (pl_name or "").replace("'", "''")
    if not ad:
        return None
    r = _get(NASA_TAP, {"query": f"select {_NASA_SUTUN} from pscomppars where pl_name='{ad}'",
                        "format": "json"}, NASA_ZAMAN_ASIMI, deneme=2)
    if r is None:
        return None
    try:
        satirlar = r.json()
    except ValueError:
        return None
    return satirlar[0] if isinstance(satirlar, list) and satirlar else None


# ---------------------------------------------------------------------------
# WIKITEXT → TEMİZ DEĞER
# ---------------------------------------------------------------------------
_BIRIM = {
    "earth radius": "Earth radii", "earth radii": "Earth radii", "r_earth": "Earth radii",
    "earth mass": "Earth masses", "earth masses": "Earth masses", "m_earth": "Earth masses",
    "earths": "Earths", "earth": "Earths",
    "jupiter radius": "Jupiter radii", "r_jup": "Jupiter radii", "rj": "Jupiter radii",
    "jupiter mass": "Jupiter masses", "m_jup": "Jupiter masses", "mj": "Jupiter masses",
    "solar mass": "solar masses", "m_sun": "solar masses", "msun": "solar masses", "m_solar": "solar masses",
    "solar radius": "solar radii", "r_sun": "solar radii", "rsun": "solar radii", "r_solar": "solar radii",
    "solar luminosity": "times the Sun's luminosity", "l_sun": "times the Sun's luminosity",
    "d": "days", "day": "days", "days": "days", "yr": "years", "y": "years", "a": "years",
    "h": "hours", "hr": "hours", "min": "minutes", "s": "seconds",
    "deg": "°", "°": "°", "g/cm3": "g/cm³", "g/cm^3": "g/cm³", "kg/m3": "kg/m³",
    "m/s2": "m/s²", "km2": "km²", "km3": "km³", "au": "AU", "ly": "light-years",
    "kly": "thousand light-years", "mly": "million light-years", "gly": "billion light-years",
    "myr": "million years", "gyr": "billion years", "kyr": "thousand years",
}
_OLCEK_SABLON = {
    "solarmass": "solar masses", "msun": "solar masses", "msolar": "solar masses",
    "solarradius": "solar radii", "rsun": "solar radii", "rsolar": "solar radii",
    "solarluminosity": "times the Sun's luminosity", "lsun": "times the Sun's luminosity",
    "lsolar": "times the Sun's luminosity",
    "earthmass": "Earth masses", "mearth": "Earth masses", "me": "Earth masses",
    "earthradius": "Earth radii", "rearth": "Earth radii", "re": "Earth radii",
    "jupitermass": "Jupiter masses", "mjup": "Jupiter masses", "mjupiter": "Jupiter masses", "mj": "Jupiter masses",
    "jupiterradius": "Jupiter radii", "rjup": "Jupiter radii", "rjupiter": "Jupiter radii", "rj": "Jupiter radii",
}
_AYLAR = ["", "January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
_SIL_SABLON = re.compile(
    r"^(ipa|ipac|respell|efn|refn|sfn|sfnp|sfnm|r|rp|citation needed|cn|cite|citation|ref|note|"
    r"ra|dec|coord|location mark|infobox|odlist|sky|see below|clarify|when|dubious|update|"
    r"failed verification|better source|by whom|according to whom|use dmy|use mdy|short description|"
    r"about|for|other uses|redirect|distinguish|featured|good article|pp|hatnote|main|portal|"
    r"time interval|age in|as of|font color|color box|legend|image|multiple image|audio|listen)", re.I)
_BAGLAC = {"x": " × ", "×": " × ", "xx": " × ", "*": " × ", "by": " × ", "-": "–", "–": "–", "to": "–", "and": " and ",
           "±": " ± ", "+/-": " ± ", "+-": " ± ", "or": " or "}


def _birim(u: str) -> str:
    u = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", u or "").replace("''", "").strip()
    u = re.sub(r"^[x×] of ", "times ", u)
    return _BIRIM.get(u.lower(), u)


def _ust_duzey_bol(govde: str) -> list[str]:
    """Şablon gövdesini üst düzey '|' karakterlerinden böler ({{ }} ve [[ ]] içini korur)."""
    parcalar, derin, kose, bas, i = [], 0, 0, 0, 0
    n = len(govde)
    while i < n:
        iki = govde[i:i + 2]
        if iki == "{{":
            derin += 1; i += 2; continue
        if iki == "}}":
            derin -= 1; i += 2; continue
        if iki == "[[":
            kose += 1; i += 2; continue
        if iki == "]]":
            kose -= 1; i += 2; continue
        if govde[i] == "|" and derin == 0 and kose == 0:
            parcalar.append(govde[bas:i]); bas = i + 1
        i += 1
    parcalar.append(govde[bas:])
    return parcalar


def _arg_ayir(parcalar: list[str]) -> tuple[list[str], dict[str, str]]:
    konum, adli = [], {}
    for p in parcalar:
        m = re.match(r"^\s*([A-Za-z_][\w \-]*?)\s*=(.*)$", p, re.S)
        if m:
            adli[m.group(1).strip().lower()] = m.group(2).strip()
        else:
            konum.append(p.strip())
    return konum, adli


def _sayi_mi(s: str) -> bool:
    return bool(re.match(r"^[~≈<>≤≥+\-−]?\s*\d[\d,.\s]*$", (s or "").strip()))


def _f(s: str) -> float | None:
    try:
        return float(re.sub(r"[,\s~≈<>≤≥+]", "", s).replace("−", "-"))
    except (ValueError, TypeError):
        return None


def _bicim(x: float) -> str:
    """Okunur sayı: 3 anlamlı basamak, binlik ayraçlı, gereksiz sıfır yok."""
    if x == 0:
        return "0"
    a = abs(x)
    if a >= 1000:
        return f"{round(x, -int(math.floor(math.log10(a))) + 2):,.0f}"
    if a >= 100:
        return f"{x:.0f}"
    if a >= 10:
        return f"{x:.1f}".rstrip("0").rstrip(".")
    if a >= 1:
        return f"{x:.2f}".rstrip("0").rstrip(".")
    return f"{x:.3g}"


# {{convert}} için: kaynak birim → (hedef etiket, çarpan) — yalnız sık görülen astronomi birimleri
_DONUSUM = {
    "pc": ("light-years", 3.26156), "kpc": ("light-years", 3261.56),
    "mpc": ("million light-years", 3.26156), "gpc": ("billion light-years", 3.26156),
    "kly": ("light-years", 1000.0), "mly": ("million light-years", 1.0), "gly": ("billion light-years", 1.0),
    "km": ("mi", 0.621371), "mi": ("km", 1.609344), "m": ("ft", 3.28084), "ft": ("m", 0.3048),
    "au": ("million km", 149.5978707), "kg": ("lb", 2.20462), "lb": ("kg", 0.453592),
    "km/s": ("mi/s", 0.621371), "km/h": ("mph", 0.621371), "mph": ("km/h", 1.609344),
    "ly": ("light-years", 1.0), "t": ("tonnes", 1.0),
}


def _convert(konum: list[str], adli: dict[str, str]) -> str:
    sayilar, baglaclar, i = [], [], 0
    while i < len(konum):
        t = konum[i].strip()
        if _sayi_mi(t):
            sayilar.append(t); i += 1; continue
        if t.lower() in _BAGLAC and sayilar and i + 1 < len(konum) and _sayi_mi(konum[i + 1]):
            baglaclar.append(_BAGLAC[t.lower()]); i += 1; continue
        break
    if not sayilar:
        return ""
    birim = konum[i].strip() if i < len(konum) else ""
    govde = sayilar[0]
    for b, s in zip(baglaclar, sayilar[1:]):
        govde += b + s
    olcek = ""
    mo = re.match(r"^e(3|6|9|12)(.+)$", birim)
    if mo:  # {{convert|778.479|e6km|AU}} → "778.479 million km"
        olcek = {"3": "thousand ", "6": "million ", "9": "billion ", "12": "trillion "}[mo.group(1)]
        birim = mo.group(2)
    b_k = birim.lower()
    if b_k == "k":  # sıcaklık
        v = _f(sayilar[0])
        if v is not None and adli.get("disp") == "out":
            return f"{_bicim(v - 273.15)} °C / {_bicim((v - 273.15) * 9 / 5 + 32)} °F"
        ek = f" ({_bicim(v - 273.15)} °C / {_bicim((v - 273.15) * 9 / 5 + 32)} °F)" if v is not None else ""
        return f"{govde} K{ek}"
    if b_k in ("c", "°c"):
        v = _f(sayilar[0])
        ek = f" ({_bicim(v * 9 / 5 + 32)} °F)" if v is not None else ""
        return f"{govde} °C{ek}"
    if b_k in _DONUSUM:
        hedef, carpan = _DONUSUM[b_k]
        ana = _f(sayilar[0])
        # "9.55 ± 0.31 Mpc" → yalnız ana değeri çevir; aralıkta iki ucu da çevir
        if ana is None:
            return f"{govde} {_birim(birim)}"
        if b_k in ("ly",):
            return f"{govde} light-years"
        if baglaclar and baglaclar[0] in ("–", " × ", " and ", " or ") and len(sayilar) > 1 and _f(sayilar[1]) is not None:
            cev = baglaclar[0].join(_bicim(_f(s) * carpan) for s in sayilar if _f(s) is not None)
        else:
            cev = _bicim(ana * carpan)
        return f"{govde} {olcek}{_birim(birim)} ({cev} {olcek}{hedef})"
    return f"{govde} {olcek}{_birim(birim)}".strip()


def _val(konum: list[str], adli: dict[str, str]) -> str:
    if not konum:
        return ""
    govde = konum[0].strip()
    # {{val|0.2|-|1.5}} / {{val|9|x|4}} → aralık/çarpım; aksi halde 2.+ konumlar HATA payıdır, atılır
    j = 1
    while j + 1 < len(konum) and konum[j].strip().lower() in _BAGLAC and _sayi_mi(konum[j + 1]):
        govde += _BAGLAC[konum[j].strip().lower()] + konum[j + 1].strip()
        j += 2
    if adli.get("e"):
        govde += f"×10^{adli['e'].strip()}"
    birim = adli.get("u") or adli.get("ul") or ""
    on = adli.get("p", "")
    son = adli.get("s", "")
    return f"{on}{govde}{son}" + (f" {_birim(birim)}" if birim else "")


def _sablon_coz(icerik: str) -> str:
    """Tek bir {{...}} şablonunun (iç şablonları ÇÖZÜLMÜŞ) gövdesini düz metne çevirir."""
    parcalar = _ust_duzey_bol(icerik)
    ad = parcalar[0].strip().lower().replace("_", " ")
    konum, adli = _arg_ayir(parcalar[1:])
    if ad in ("val", "value"):
        return _val(konum, adli)
    if ad in ("sigfig", "round", "rnd", "formatnum", "decimals", "number", "0"):
        return konum[0] if konum else ""
    if ad == "solar radius calculator":
        # Wikipedia'nın kendi hesap şablonu (type=LT): R = sqrt(L) · (5772/T)²  [Stefan–Boltzmann]
        s_ = [v for v in (_f(k) for k in konum) if v]
        if adli.get("type", "").upper() == "LT" and len(s_) >= 2 and s_[1] > 0:
            r_ = math.sqrt(s_[0]) * (5772.0 / s_[1]) ** 2
            try:
                d_ = int(adli.get("decimals", "0"))
            except ValueError:
                d_ = 0
            r_ = round(r_, d_)
            return f"{r_:,.0f}" if d_ <= 0 else f"{r_:,.{d_}f}"
        return ""
    if ad in ("convert", "cvt"):
        return _convert(konum, adli)
    sade = re.sub(r"[\s\-]", "", ad)
    if sade in _OLCEK_SABLON:
        return (konum[0] + " " if konum and _sayi_mi(konum[0]) else "") + _OLCEK_SABLON[sade]
    if ad in ("nowrap", "nobr", "small", "smaller", "big", "center", "mvar", "math", "var", "nobold",
              "nowr", "resize", "larger", "em", "strong", "angbr", "tmath", "longitem", "nowraplinks",
              "normal", "plain text", "longlink", "avoid wrap", "wrap", "nobreak", "noitalic", "pad"):
        return konum[-1] if konum else ""
    if ad in ("abbr", "tooltip", "tt"):
        return konum[0] if konum else ""
    if ad in ("lang", "langx", "transliteration", "transl", "script"):
        return konum[-1] if konum else ""
    if ad in ("ubl", "unbulleted list", "unbulleted", "plainlist", "flatlist", "hlist", "bulleted list",
              "ublist", "plain list", "collapsible list"):
        return "; " + "; ".join(x.lstrip("* ").strip() for k in konum
                                for x in re.split(r"\n\s*\*+", k) if x.strip("* \n"))
    if ad in ("snd", "spnd", "ndash", "en dash", "–", "nsndns", "sndash", "spaced ndash"):
        return "–"
    if ad in ("mdash", "em dash", "emdash", "—"):
        return "—"
    if ad in ("nbsp", "thinsp", "hsp", "space", "spaces", "px2", "0"):
        return " "
    if ad in ("e", "10^", "e-sp"):
        return f"×10^{konum[0]}" if konum else ""
    if ad in ("times", "x", "×"):
        return "×"
    if ad in ("plusmn", "±", "pm", "+-", "+/-"):
        return "±" + (konum[0] if konum else "")
    if ad in ("approx", "circa", "c.", "ca.", "sim", "~", "about"):
        return "~" + (konum[0] if konum else "")
    if ad in ("sfrac", "frac", "fraction"):
        if len(konum) >= 3:
            return f"{konum[0]} {konum[1]}/{konum[2]}"
        return "/".join(konum[:2]) if konum else ""
    if ad in ("sup",):
        return "^" + (konum[0] if konum else "")
    if ad in ("sub", "chem", "chem2"):
        return "".join(konum)
    if ad.startswith(("start date", "end date", "birth date", "launch date", "dts", "date")):
        s = [k for k in konum if re.match(r"^\d+$", k)]
        if len(s) >= 3 and 1 <= int(s[1]) <= 12:
            return f"{int(s[2])} {_AYLAR[int(s[1])]} {s[0]}"
        if len(s) == 2 and 1 <= int(s[1]) <= 12:
            return f"{_AYLAR[int(s[1])]} {s[0]}"
        return s[0] if s else (konum[0] if konum else "")
    if _SIL_SABLON.match(ad):
        return ""
    return ""  # bilinmeyen şablon: tahmin etme, at


def _sablonlari_ac(s: str, azami_tur: int = 12) -> str:
    """En içteki {{...}} şablonundan dışa doğru çözer."""
    ic = re.compile(r"\{\{([^{}]*)\}\}", re.S)
    for _ in range(azami_tur):
        yeni = ic.sub(lambda m: _sablon_coz(m.group(1)), s)
        if yeni == s:
            break
        s = yeni
    return s


def _on_temizlik(wt: str) -> str:
    wt = re.sub(r"<!--.*?-->", "", wt, flags=re.S)
    wt = re.sub(r"<ref[^>]*/\s*>", "", wt)
    wt = re.sub(r"<ref[^>]*>.*?</ref>", "", wt, flags=re.S)
    # <math> içindeki LaTeX süslü parantezleri {{ }} eşleşmesini bozuyor (Stephenson 2 DFK 1 yarıçapı)
    wt = re.sub(r"<math[^>]*>.*?</math>", "", wt, flags=re.S)
    wt = re.sub(r"<nowiki[^>]*>.*?</nowiki>", "", wt, flags=re.S)
    return wt


def _temizle(ham: str) -> str:
    """Infobox alan değerini düz, kısa metne çevirir. Çözülemeyen kalıntı varsa '' döner."""
    s = _sablonlari_ac(ham)
    s = re.sub(r"\[\[(?:File|Image):[^\]]*\]\]", "", s, flags=re.I)
    s = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\[https?://\S+\s+([^\]]+)\]", r"\1", s)
    s = re.sub(r"<br\s*/?>", "; ", s, flags=re.I)
    s = re.sub(r"<sup>\s*(.*?)\s*</sup>", r"^\1", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\xa0", " ").replace("'''", "").replace("''", "")
    s = s.replace("×10^", "×10^").replace("−", "-")
    s = re.sub(r"\(\s*[;,]?\s*\)", "", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s*;\s*(;\s*)+", "; ", s)
    s = re.sub(r"\s+([,;.)])", r"\1", s).strip(" ;,")
    if any(k in s for k in ("{{", "}}", "[[", "]]", "|")) or len(s) > 150 or not s:
        return ""
    return s


def infobox_alanlari(wikitext: str) -> list[tuple[str, str, str]]:
    """0. bölümdeki infobox/starbox şablonlarının (şablon_adı, alan, ham_değer) üçlüleri."""
    wt = _on_temizlik(wikitext or "")
    sonuc: list[tuple[str, str, str]] = []
    i, n = 0, len(wt)
    while i < n:
        j = wt.find("{{", i)
        if j < 0:
            break
        m = re.match(r"\{\{\s*((?:infobox|starbox)[^|}\n]*)", wt[j:], re.I)
        if not m:
            i = j + 2
            continue
        # eşleşen }} bul
        derin, k = 0, j
        while k < n:
            if wt[k:k + 2] == "{{":
                derin += 1; k += 2; continue
            if wt[k:k + 2] == "}}":
                derin -= 1; k += 2
                if derin == 0:
                    break
                continue
            k += 1
        govde = wt[j + 2:k - 2]
        ad = m.group(1).strip().lower()
        parcalar = _ust_duzey_bol(govde)[1:]
        for p in parcalar:
            mm = re.match(r"^\s*([A-Za-z_][\w \-]*?)\s*=(.*)$", p, re.S)
            if mm and mm.group(2).strip():
                sonuc.append((ad, mm.group(1).strip().lower().replace(" ", "_"), mm.group(2).strip()))
        i = k
    return sonuc


# alan → (etiket, tür, çıplak sayıya eklenecek birim)
_ORTAK = {
    "mean_radius": ("mean radius", "boyut", ""), "equatorial_radius": ("equatorial radius", "boyut", ""),
    "mean_diameter": ("mean diameter", "boyut", ""), "dimensions": ("dimensions", "boyut", ""),
    "diameter": ("diameter", "boyut", ""), "width": ("width", "boyut", ""), "length": ("length", "boyut", ""),
    "depth": ("depth", "boyut", ""), "peak": ("height", "boyut", ""), "elevation": ("height", "boyut", ""),
    "size": ("size", "boyut", ""), "radius_ly": ("radius", "boyut", "light-years"),
    "mass": ("mass", "kutle", ""), "mass_msol": ("mass", "kutle", "solar masses"),
    "launch_mass": ("launch mass", "kutle", ""), "density": ("density", "yogunluk", ""),
    "surface_grav": ("surface gravity", "cekim", ""), "escape_velocity": ("escape velocity", "hiz", ""),
    "avg_speed": ("average orbital speed", "hiz", ""), "rotation": ("rotation period", "donus", ""),
    "sidereal_day": ("rotation period", "donus", ""), "period": ("orbital period", "yorunge_suresi", ""),
    "semimajor": ("orbital distance (semi-major axis)", "yorunge_uzakligi", ""),
    "perihelion": ("closest approach to its star", "yorunge_uzakligi", ""),
    "aphelion": ("farthest point from its star", "yorunge_uzakligi", ""),
    "eccentricity": ("orbital eccentricity", "dismerkezlik", ""),
    "satellites": ("known moons", "sayi", ""), "axial_tilt": ("axial tilt", "egim", ""),
    "single_temperature": ("temperature", "sicaklik", ""), "mean_temp": ("mean temperature", "sicaklik", ""),
    "surface_pressure": ("surface pressure", "basinc", ""),
    "dist_ly": ("distance from Earth", "uzaklik", "light-years"), "distance": ("distance from Earth", "uzaklik", ""),
    "stars": ("number of stars", "sayi", ""), "age": ("age", "yas", ""),
    "age_myr": ("age", "yas", "million years"), "age_gyr": ("age", "yas", "billion years"),
    "z": ("redshift", "kirmizi_kayma", ""), "discovered": ("discovered", "kesif", ""),
    "discovery_date": ("discovered", "kesif", ""), "discovery": ("discovered", "kesif", ""),
    "discoverer": ("discovered by", "ad", ""), "discovery_method": ("discovery method", "ad", ""),
    "satellite_of": ("orbits", "ad", ""), "star": ("host star", "ad", ""), "host": ("host galaxy", "ad", ""),
    "location": ("location", "ad", ""), "type": ("type", "ad", ""),
    "constellation": ("constellation", "ad", ""), "constellation_name": ("constellation", "ad", ""),
    "constell": ("constellation", "ad", ""), "notes": ("note", "not", ""),
    "launch_date": ("launched", "tarih", ""), "landing_date": ("landed", "tarih", ""),
    "mission_duration": ("mission duration", "sure", ""), "operator": ("operator", "ad", ""),
    "launch_rocket": ("launch rocket", "ad", ""), "mission_type": ("mission type", "ad", ""),
    "progenitor_type": ("progenitor star type", "ad", ""), "last_p": ("last perihelion", "tarih", ""),
    "next_p": ("next perihelion", "tarih", ""), "appmag_v": ("apparent magnitude", "kadir", ""),
    "observation_arc": ("observation arc", "sure", ""),
}
_YILDIZ = {
    "mass": ("mass", "kutle", "solar masses"), "radius": ("radius", "boyut", "solar radii"),
    "luminosity": ("luminosity", "parlaklik", "times the Sun's luminosity"),
    "luminosity_bolometric": ("luminosity", "parlaklik", "times the Sun's luminosity"),
    "temperature": ("surface temperature", "sicaklik", "K"),
    "rotational_velocity": ("rotational velocity", "hiz", "km/s"),
    "rotation": ("rotation period", "donus", ""), "class": ("spectral type", "ad", ""),
}
_SIRA = ["boyut", "kutle", "yogunluk", "sicaklik", "parlaklik", "uzaklik", "yorunge_suresi", "donus",
         "yorunge_uzakligi", "hiz", "cekim", "yas", "sayi", "kesif", "tarih", "sure", "basinc", "egim",
         "dismerkezlik", "kirmizi_kayma", "kadir", "ad", "not"]


def _kelvin_ek(v: float) -> str:
    return f"({_bicim(v - 273.15)} °C / {_bicim((v - 273.15) * 9 / 5 + 32)} °F)"


def _birim_ekle(deger: str, birim: str) -> str:
    """';' ile ayrılmış her ÇIPLAK sayı parçasına varsayılan birimi ekler (K ise °C/°F de)."""
    if not birim:
        return deger
    parcalar = []
    for parca in deger.split(";"):
        p = parca.strip()
        if p and not re.search(r"[A-Za-z°%]", re.sub(r"×10\^", "", p)):
            if birim == "K":
                v = _f(re.split(r"[–\s]", p.lstrip("~≈"))[0])
                p = f"{p} K" + (f" {_kelvin_ek(v)}" if v is not None else "")
            else:
                p = f"{p} {birim}"
        parcalar.append(p)
    return "; ".join(x for x in parcalar if x)


_SAYISAL_BAS = re.compile(
    r"^[~≈<>≤≥±+\-−(\s]*(?:(?:over|about|approx\.?|approximately|up to|at least|circa|c\.|around|nearly|"
    r"z =|t ?eq:?)\s*)*\d", re.I)
_TARIHSEL = {"kesif", "tarih", "sure"}
_STARBOX_IZINLI = ("starbox observe", "starbox character", "starbox astrometry", "starbox detail")
_SABLON_OZEL = {  # şablonun kendi tanımındaki varsayılan birim
    "infobox galaxy": {"mass": ("mass", "kutle", "solar masses")},
    "infobox globular cluster": {"mass": ("mass", "kutle", "solar masses")},
    "infobox open cluster": {"mass": ("mass", "kutle", "solar masses")},
}
_GENEL_ETIKET = [  # {{infobox|labelN=…|dataN=…}} (ör. Sun) için etiket → tür
    (r"radius|diameter|circumference", "boyut"), (r"\bmass\b", "kutle"), (r"density", "yogunluk"),
    (r"temperature", "sicaklik"), (r"luminosity", "parlaklik"), (r"\bage\b", "yas"),
    (r"distance", "uzaklik"), (r"rotation", "donus"), (r"velocity|speed", "hiz"),
    (r"gravity", "cekim"), (r"volume", "hacim"),
]


def _son_islem(tur: str, deger: str) -> str:
    """Okunurluk: K → °C/°F, km → mi (yalnız tek ve yalın değerlerde)."""
    if tur == "sicaklik" and "°C" not in deger:
        m = re.search(r"(\d[\d,]*\.?\d*)\s*K\b", deger)
        if m and _f(m.group(1)) is not None:
            deger = deger[:m.end()] + " " + _kelvin_ek(_f(m.group(1))) + deger[m.end():]
    if tur in ("boyut", "yorunge_uzakligi") and not re.search(r"\bmi\b|miles", deger):
        m = re.match(r"^(~?\s*(?:over |about )?)(\d[\d,]*\.?\d*)\s*km\b(?!/|²|³|\d)", deger)
        if m and _f(m.group(2)) is not None:
            deger = deger[:m.end()] + f" ({_bicim(_f(m.group(2)) * 0.621371)} mi)" + deger[m.end():]
    return deger


def wiki_olgulari(wikitext: str) -> list[dict]:
    """Infobox alanlarından {tur, metin} olguları. Kaynak etiketi: (Wikipedia).

    Her etiketten yalnız İLK değer alınır: çoklu yıldız kutularında (Rigel A/B/C) ilki
    ana bileşendir; 'starbox orbit' (yoldaşın yörüngesi) hiç okunmaz.
    """
    olgular, gorulen_etiket = [], set()
    alanlar = infobox_alanlari(wikitext)
    # genel {{infobox}}: labelN/dataN çiftleri
    etiketler = {a[5:]: h for sb, a, h in alanlar if sb == "infobox" and a.startswith("label")}
    for sablon, alan, ham in alanlar:
        if sablon.startswith("starbox") and not sablon.startswith(_STARBOX_IZINLI):
            continue
        if sablon == "infobox" and alan.startswith("data") and alan[4:] in etiketler:
            etiket = _temizle(etiketler[alan[4:]]).lower()
            tur = next((t for rx, t in _GENEL_ETIKET if re.search(rx, etiket)), None)
            if not etiket or tur is None:
                continue
            birim = ""
        else:
            harita = dict(_ORTAK)
            if sablon.startswith("starbox"):
                harita.update(_YILDIZ)
            harita.update(_SABLON_OZEL.get(sablon, {}))
            if alan not in harita:
                continue
            etiket, tur, birim = harita[alan]
        if etiket in gorulen_etiket:
            continue
        deger = _temizle(ham)
        if not deger:
            continue
        # "(elapsed)" gibi çözülemeyen şablondan kalan boş parçaları at
        deger = "; ".join(x.strip() for x in deger.split(";")
                          if x.strip() and not re.match(r"^\(?(elapsed|total:?|planned)\)?:?$", x.strip(), re.I)
                          and "elapsed" not in x.lower())
        deger = _birim_ekle(deger, birim)
        # aynı parçanın tekrarı ("274 m/s²; 274 m/s²") tek yazılır
        deger = "; ".join(dict.fromkeys(x.strip() for x in deger.split(";") if x.strip()))
        if tur == "sure":
            # "Planetary mission:; 1em; Interstellar mission:" — süre birimi taşımayan parça çöp
            deger = "; ".join(x for x in deger.split("; ")
                              if re.search(r"\d[\d,.]*\s*(years?|yrs?|months?|days?|hours?|hrs?|minutes?|min|seconds?|[dh]\b)", x))
        if not deger:
            continue
        if tur in ("ad", "not"):
            if len(deger) > 70:
                continue
        elif tur in _TARIHSEL:
            if not re.search(r"\d", deger):
                continue
        elif not _SAYISAL_BAS.match(deger):
            continue   # sayıyla başlamayan sayısal alan = şablon çözülemedi; tahmin yürütme
        if tur == "yas" and not re.search(r"year|yr|[MG]yr|million|billion", deger, re.I):
            continue
        deger = _son_islem(tur, deger)
        gorulen_etiket.add(etiket)
        olgular.append({"tur": tur, "metin": f"{etiket}: {deger} (Wikipedia)", "kaynak": "Wikipedia"})
    olgular.sort(key=lambda o: _SIRA.index(o["tur"]) if o["tur"] in _SIRA else 99)
    return olgular


def nasa_olgulari(s: dict) -> list[dict]:
    """NASA Exoplanet Archive satırından olgular. Boş sütun = satır yok."""
    K = "NASA Exoplanet Archive"
    o: list[dict] = []

    def ekle(tur, metin):
        o.append({"tur": tur, "metin": f"{metin} ({K})", "kaynak": K})

    def sayi(a):
        v = s.get(a)
        return float(v) if isinstance(v, (int, float)) else None

    r = sayi("pl_rade")
    if r:
        ekle("boyut", f"radius: {_bicim(r)} Earth radii = {_bicim(r)} times as wide as Earth")
    m = sayi("pl_bmasse")
    if m:
        ekle("kutle", f"mass: {_bicim(m)} Earth masses")
    d = sayi("pl_dens")
    if d:
        ekle("yogunluk", f"density: {_bicim(d)} g/cm³ = {_bicim(d)} times the density of water")
    p = sayi("pl_orbper")
    if p:
        ek = ""
        if p < 3:
            ek = f" = {_bicim(p * 24)} hours"
        elif p > 800:
            ek = f" = {_bicim(p / 365.25)} Earth years"
        ekle("yorunge_suresi", f"orbital period (its year): {_bicim(p)} Earth days{ek}")
    t = sayi("pl_eqt")
    if t:
        ekle("sicaklik", f"equilibrium temperature: {_bicim(t)} K ({_bicim(t - 273.15)} °C / "
                         f"{_bicim((t - 273.15) * 9 / 5 + 32)} °F)")
    f = sayi("pl_insol")
    if f:
        if f < 1:
            ekle("isinim", f"starlight received: {_bicim(f)} times what Earth gets from the Sun "
                           f"({_bicim(f * 100)}% — LESS than Earth)")
        else:
            ekle("isinim", f"starlight received: {_bicim(f)} times what Earth gets from the Sun "
                           f"({_bicim((f - 1) * 100)}% MORE than Earth)" if f < 3 else
                 f"starlight received: {_bicim(f)} times what Earth gets from the Sun")
    u = sayi("sy_dist")
    if u:
        # 19 Ara: yalnız IŞIK YILI yazılır. "TOI-715 b 42 ışık yılı" hatası parsek
        # değerinin ışık yılı diye okunmasıydı — parsek değeri bloğa hiç girmez.
        ekle("uzaklik", f"distance from Earth: {_bicim(u * 3.26156)} light-years")
    a = sayi("pl_orbsmax")
    if a:
        ekle("yorunge_uzakligi", f"orbital distance from its star: {_bicim(a)} AU (Earth–Sun distance = 1 AU)")
    n = sayi("sy_pnum")
    if n and n > 1:
        ekle("sayi", f"known planets in this system: {int(n)}")
    if s.get("hostname"):
        ekle("ad", f"host star: {s['hostname']}")
    y = s.get("disc_year")
    if y:
        ekle("kesif", f"discovered: {int(y)}" + (f", method: {s['discoverymethod']}" if s.get("discoverymethod") else ""))
    return o


_GEZEGEN_AU = [("Mercury", 0.387), ("Venus", 0.723), ("Earth", 1.0), ("Mars", 1.524),
               ("Jupiter", 5.203), ("Saturn", 9.537), ("Uranus", 19.19), ("Neptune", 30.07)]
_GUNES_YARICAP_KM = 695_700.0
_GUNES_YARICAP_AU = 0.00465047
_ISIK_KM_SN = 299_792.458


def turetilmis_olgular(olgular: list[dict]) -> list[dict]:
    """Kaynak değerden HESAPLANAN, senaryonun en çok yanlış yaptığı kıyaslar.

    Örnek hata: "Betelgeuse Jüpiter'in yörüngesini aşar" (gerçek: 640-764 Güneş
    yarıçapı = en çok 3,55 AU; Jüpiter 5,2 AU), "bir milyar Güneş sığar" (en çok
    446 milyon), "ışık çevresini 2 saatte dolaşır" (Stephenson 2-18: 7,5-8,7 saat).
    Saf aritmetik; kaynak satırı yoksa hiçbir şey üretmez.
    """
    ek: list[dict] = []
    for o in olgular:
        m = re.match(r"radius: (.+?) solar radii", o["metin"])
        if not m:
            continue
        degerler = [v for v in (_f(x) for x in re.findall(r"\d[\d,]*\.?\d*", m.group(1))) if v]
        # hata payı gibi küçük sayıları değil, yarıçap değerlerini al
        degerler = [v for v in degerler if v >= max(degerler) * 0.2] if degerler else []
        if not degerler:
            continue
        lo, hi = min(degerler), max(degerler)

        def ar(f_, lo=lo, hi=hi):
            return _bicim(f_(lo)) if lo == hi else f"{_bicim(f_(lo))}–{_bicim(f_(hi))}"

        au_hi = hi * _GUNES_YARICAP_AU
        if hi >= 5:
            ek.append({"tur": "hacim", "kaynak": "hesap",
                       "metin": f"volume: {ar(lambda r: r ** 3)} Suns could fit inside it (derived from radius)"})
        if au_hi >= 0.3:
            icte = [g for g, a in _GEZEGEN_AU if a <= au_hi]
            dista = [g for g, a in _GEZEGEN_AU if a > au_hi]
            cumle = f"radius in AU: {ar(lambda r: r * _GUNES_YARICAP_AU)} AU"
            if icte:
                cumle += (f"; placed where the Sun is, it would reach past the orbit of {icte[-1]}"
                          + (f" but NOT as far as the orbit of {dista[0]}" if dista else ""))
            ek.append({"tur": "yaricap_au", "kaynak": "hesap", "metin": cumle + " (derived from radius)"})
            ek.append({"tur": "isik_suresi", "kaynak": "hesap",
                       "metin": "light would need "
                                + ar(lambda r: 2 * math.pi * r * _GUNES_YARICAP_KM / _ISIK_KM_SN / 3600)
                                + " hours to travel once around its circumference (derived from radius)"})
        break
    return ek


def _ozet_kisalt(ozet: str, azami: int = 650) -> str:
    ozet = re.sub(r"\s+", " ", ozet or "").strip()
    if len(ozet) <= azami:
        return ozet
    kes = ozet[:azami]
    son = max(kes.rfind(". "), kes.rfind("? "), kes.rfind("! "))
    return kes[:son + 1] if son > 200 else kes


def olgulari_topla(konu: dict) -> dict | None:
    """Havuz konusu ({ad, wiki, kategori, nasa?}) → olgu paketi.

    Dönüş: {"ozet", "olgular": [str], "turler": [str], "kaynaklar": [str], "wiki_baslik", "tanim"}
    None: konu KULLANILMAZ (ağ yok / sayfa yok / anlam ayrımı / aday-çürütülmüş /
          ötegezegen ama NASA'da onaylı değil / yeterli sayısal olgu yok).
    """
    try:
        w = wiki_cek(konu.get("wiki") or konu.get("ad") or "")
        if not w or w.get("anlam_ayrimi") or not w.get("ozet"):
            print(f"[olgu] {konu.get('ad')}: Wikipedia özeti alınamadı → atla", flush=True)
            return None
        s = supheli_mi(w["ozet"])
        if s:
            print(f"[olgu] {konu.get('ad')}: özet '{s}' diyor (aday/çürütülmüş) → atla", flush=True)
            return None
        olgular: list[dict] = []
        kaynaklar = [f"https://en.wikipedia.org/wiki/{w['baslik'].replace(' ', '_')}"]
        if konu.get("nasa"):
            n = nasa_cek(konu["nasa"])
            if n:
                olgular += nasa_olgulari(n)
                kaynaklar.append("NASA Exoplanet Archive (pscomppars)")
            elif konu.get("kategori") == "otegezegen":
                # Havuz kurulurken onaylıydı; şimdi satır gelmiyorsa ya servis kapalı ya
                # gezegen listeden düştü. İkisinde de doğrulanmamış sayıyla yayın yok.
                print(f"[olgu] {konu.get('ad')}: NASA satırı yok → atla", flush=True)
                return None
        try:
            olgular += wiki_olgulari(w.get("wikitext", ""))
        except Exception as hata:  # ayrıştırıcı hatası olguyu öldürmesin
            print(f"[olgu] infobox ayrıştırılamadı ({type(hata).__name__}: {str(hata)[:60]})", flush=True)
        try:
            olgular += turetilmis_olgular(olgular)
        except Exception:
            pass
        ozet = _ozet_kisalt(w["ozet"])
        sayisal = [o for o in olgular if o["tur"] not in ("ad", "not") and re.search(r"\d", o["metin"])]
        ozet_sayi = len(_metin_sayilari(ozet))
        if not (len(sayisal) >= 3 or (len(sayisal) >= 1 and ozet_sayi >= 2) or ozet_sayi >= 3):
            print(f"[olgu] {konu.get('ad')}: sayısal olgu yetersiz "
                  f"(infobox {len(sayisal)}, özet {ozet_sayi}) → atla", flush=True)
            return None
        # Özetin SAYI taşıyan cümleleri de olgu satırıdır (kaynak metni aynen): infobox'ı
        # olmayan konularda (Boötes Void, Vega program…) blok boş kalmasın; infobox'ı
        # olanlarda da en iyi kıyas çoğu kez özettedir ("about 2.5 times the elevation of Everest").
        ozet_satir = []
        for cumle in re.split(r"(?<=[.!?])\s+", ozet):
            cumle = cumle.strip()
            if 25 <= len(cumle) <= 280 and _metin_sayilari(cumle):
                ozet_satir.append({"tur": "ozet", "metin": f"{cumle} (Wikipedia summary)", "kaynak": "Wikipedia"})
        sayili = [o for o in olgular if o["tur"] not in ("ad", "not")]
        adli = [o for o in olgular if o["tur"] in ("ad", "not")]
        olgular = (sayili + ozet_satir[:AZAMI_OZET_CUMLE] + adli)[:AZAMI_OLGU]
        return {
            "ozet": ozet,
            "olgular": [o["metin"] for o in olgular],
            "turler": [o["tur"] for o in olgular],
            "kaynaklar": kaynaklar,
            "wiki_baslik": w["baslik"],
            "tanim": w.get("tanim", ""),
        }
    except Exception as hata:
        print(f"[olgu] beklenmeyen hata ({type(hata).__name__}: {str(hata)[:80]}) → atla", flush=True)
        return None


# ---------------------------------------------------------------------------
# SAYI KAPISI — metindeki her sayı olgu bloğunda var mı? (0 Gemini çağrısı)
# ---------------------------------------------------------------------------
_BIRLER = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
           "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
           "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_ONLAR = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
          "eighty": 80, "ninety": 90}
_BUYUK = {"hundred": 100, "thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12,
          "quadrillion": 1e15}
_KATLAR = {"half": 0.5, "twice": 2, "double": 2, "doubles": 2, "triple": 3, "thrice": 3, "quadruple": 4,
           "dozen": 12, "quarter": 0.25}
_SAYI_KELIME = "|".join(sorted(list(_BIRLER) + list(_ONLAR) + list(_BUYUK), key=len, reverse=True))
_RX_KELIME = re.compile(rf"\b(?:(?:{_SAYI_KELIME})(?:[\s-]+(?:and\s+)?(?:{_SAYI_KELIME}))*)\b", re.I)
_RX_RAKAM = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s*(?:×|x)\s*10\s*\^\s*(-?\d+))?"
    r"(?:[\s-]*(hundred|thousand|million|billion|trillion|quadrillion))?"
    r"(\s*%| percent)?", re.I)
_RX_KAT = re.compile(r"\b(half|twice|doubles?|triple|thrice|quadruple|dozen|quarter)\b", re.I)
_AD_ONCESI_SERBEST = {"about", "over", "nearly", "almost", "only", "just", "under", "around", "roughly",
                      "every", "all", "its", "the", "in", "at", "for", "after", "some", "each", "with",
                      "within", "top", "what", "how", "why", "and", "but", "then", "now", "than", "by",
                      "is", "are", "of", "to", "from", "on", "that", "this", "it", "a", "an", "has",
                      "holds", "spans", "weighs", "orbits", "takes", "lasts", "reaches", "hits"}


def _kelime_sayi(s: str) -> float | None:
    toplam, gecerli, bulundu = 0.0, 0.0, False
    for k in re.split(r"[\s-]+", s.lower()):
        if k == "and" or not k:
            continue
        if k in _BIRLER:
            gecerli += _BIRLER[k]; bulundu = True
        elif k in _ONLAR:
            gecerli += _ONLAR[k]; bulundu = True
        elif k == "hundred":
            gecerli = (gecerli or 1) * 100; bulundu = True
        elif k in _BUYUK:
            toplam += (gecerli or 1) * _BUYUK[k]; gecerli = 0; bulundu = True
        else:
            return None
    return toplam + gecerli if bulundu else None


def _metin_sayilari(metin: str) -> list[dict]:
    """Metindeki sayılar: [{deger, bas, son, ham, yuzde}] — rakam, sayı sözcüğü, kat sözcüğü."""
    bulunan: list[dict] = []
    dolu = [False] * (len(metin) + 1)

    def isaretle(a, b):
        for i in range(a, b):
            dolu[i] = True

    for m in _RX_RAKAM.finditer(metin):
        v = _f(m.group(1))
        if v is None:
            continue
        son = m.end()
        if m.group(2):
            v *= 10 ** int(m.group(2))
        if m.group(3):
            v *= _BUYUK[m.group(3).lower()]
            # "3 million billion" gibi ardışık büyüklükler
            ek = re.match(r"[\s-]+(thousand|million|billion|trillion)\b", metin[son:], re.I)
            if ek:
                v *= _BUYUK[ek.group(1).lower()]; son += ek.end()
        bulunan.append({"deger": v, "bas": m.start(), "son": son, "ham": metin[m.start():son],
                        "yuzde": bool(m.group(4))})
        isaretle(m.start(), son)
    for m in _RX_KELIME.finditer(metin):
        if any(dolu[m.start():m.end()]):
            continue
        ham = m.group(0)
        if ham.lower() in ("one", "a", "and"):
            continue  # "one of the …" olgu iddiası değil
        v = _kelime_sayi(ham)
        if v is None:
            continue
        # "a hundred/thousand/million" tek başına → 1×
        bulunan.append({"deger": v, "bas": m.start(), "son": m.end(), "ham": ham, "yuzde": False})
        isaretle(m.start(), m.end())
    for m in _RX_KAT.finditer(metin):
        if any(dolu[m.start():m.end()]):
            continue
        bulunan.append({"deger": _KATLAR[m.group(1).lower()], "bas": m.start(), "son": m.end(),
                        "ham": m.group(0), "yuzde": False, "kat": True})
    bulunan.sort(key=lambda b: b["bas"])
    return bulunan


def _olgu_degerleri(satir: str) -> tuple[list[float], list[tuple[float, float]]]:
    """Olgu satırındaki tüm sayılar + (alt, üst) aralıkları."""
    s = re.sub(r"\((?:Wikipedia summary|Wikipedia|NASA Exoplanet Archive|derived[^)]*)\)", "", satir)
    sayilar = [b["deger"] for b in _metin_sayilari(s)]
    araliklar = []
    for m in re.finditer(r"(\d[\d,]*\.?\d*)\s*(?:–|—|-| to )\s*~?(\d[\d,]*\.?\d*)"
                         r"(?:[\s-]*(hundred|thousand|million|billion|trillion))?", s):
        a, b = _f(m.group(1)), _f(m.group(2))
        if a is None or b is None:
            continue
        if m.group(3):
            carp = _BUYUK[m.group(3).lower()]
            a, b = a * carp, b * carp
        if a < b:
            araliklar.append((a, b))
    return sayilar, araliklar


def _uyar(n: float, f: float, kip: str) -> bool:
    if f == 0:
        return n == 0
    n, f = abs(n), abs(f)
    if kip == "ust":       # over / more than / at least N
        return n * 0.97 <= f <= n * 1.6
    if kip == "alt":       # under / less than / up to N
        return n * 0.6 <= f <= n * 1.03
    if kip == "yaklasik":  # nearly / about / roughly N
        return abs(n - f) / f <= 0.12
    if abs(n - f) / f <= 0.05:
        return True
    for basamak in (1, 2, 3):   # yuvarlama: 15.56 → "16", 196.4 → "200" (1 basamak) kabul
        us = int(math.floor(math.log10(f))) - (basamak - 1)
        if abs(round(f, -us) - n) <= 10 ** us * 1e-6:
            return basamak >= 2 or abs(n - f) / f <= 0.12
    return False


_TUR_IPUCU = [
    ("yogunluk", r"dens(e|er|ity)"),
    ("isinim", r"starlight|sunlight|radiation|stellar (flux|energy|light)|insolation|light (it|from its star)"),
    ("isik_suresi", r"light (takes|needs|would (take|need))|light-?(minutes|hours|seconds)\b"),
    ("hacim", r"fit inside|could (hold|fit|swallow|contain)|swallow|volume"),
    ("uzaklik", r"(light[- ]?years?|parsecs?|miles|kilometers|km)\s+(away|from (earth|us|the sun))|\baway\b|distance from earth|far from earth"),
    ("yorunge_suresi", r"orbits? (its star |the sun |saturn |jupiter )?(every|in|once)|year (there )?(lasts|is|takes)|"
                       r"(to|per) (complete an |one )?orbit|orbital period|circles its star|a year on|"
                       r"\b(orbits?|circles?|loops?)\b[^.?!]{0,32}?\bevery\b"),
    ("donus", r"\bspins?\b|rotat|day (there )?(lasts|is|takes)|a day on"),
    ("sicaklik", r"degrees?|kelvin|celsius|fahrenheit|°|\bhot(ter)?\b|\bcold(er)?\b|temperature|scorch|freez"),
    ("parlaklik", r"bright|lumin|shines?|outshine|glow"),
    ("kutle", r"\bmass(es|ive)?\b|heav(y|ier)|weigh|\btons?\b"),
    ("yas", r"years? old|\bage\b|years ago|formed"),
    ("hiz", r"per (second|hour)|mph|km/s|km/h|speed|\bfast(er)?\b|velocity"),
    ("boyut", r"wid(e|er|th)|radius|diameter|across|\btall(er)?\b|\bhigh(er)?\b|larg(e|er)|bigg(er|est)|"
              r"\bsize\b|\blong(er)?\b|spans?|stretch|miles|kilomet|light[- ]?years? (wide|across)"),
]
_TUR_RX = [(t, re.compile(r, re.I)) for t, r in _TUR_IPUCU]
_KIP_RX = [
    ("ust", re.compile(r"\b(over|more than|at least|exceeds?|above|upwards of|beyond)\s*(a |an )?$", re.I)),
    ("alt", re.compile(r"\b(under|less than|fewer than|below|up to|at most|within)\s*(a |an )?$", re.I)),
    ("yaklasik", re.compile(r"\b(nearly|almost|about|roughly|around|approximately|some|close to|~|≈)\s*(a |an )?$", re.I)),
]
_GEZEGEN_AU_D = {g.lower(): a for g, a in _GEZEGEN_AU}
_RX_YORUNGE = re.compile(
    r"\b(past|beyond|out to|swallow\w*|engulf\w*|reach\w*|extend\w*|stretch\w*|fill\w*)\b[^.?!]{0,40}?"
    r"(?:orbit of (mercury|venus|earth|mars|jupiter|saturn|uranus|neptune)|"
    r"(mercury|venus|earth|mars|jupiter|saturn|uranus|neptune)(?:'s|’s)? orbit)", re.I)
_RX_ISINIM_YON = re.compile(
    r"\b(less|more|fewer|weaker|stronger|dimmer)\b[^.?!]{0,30}?\b(starlight|sunlight|radiation|light|energy|heat)\b"
    r"|\b(starlight|sunlight|radiation|light|energy|heat)\b[^.?!]{0,25}?\b(less|more|weaker|stronger)\b", re.I)
_RX_BOYUT_YON = re.compile(
    r"\b(barely|slightly|just|a (?:little|bit|touch)|only a little)\s+(larger|bigger|wider)\s+than\s+"
    r"(earth|our (?:home )?planet|our world)", re.I)


def _tur_bul(metin: str, bas: int, son: int) -> str | None:
    """Sayının çevresindeki (aynı cümle, ±45 karakter) en yakın tür ipucu."""
    sol = max(metin.rfind(".", 0, bas), metin.rfind("?", 0, bas), metin.rfind("!", 0, bas)) + 1
    sag_ad = [i for i in (metin.find(".", son), metin.find("?", son), metin.find("!", son)) if i >= 0]
    sag = min(sag_ad) if sag_ad else len(metin)
    a, b = max(sol, bas - 45), min(sag, son + 45)
    pencere = metin[a:b]
    en_iyi, en_uzak = None, 10 ** 6
    for tur, rx in _TUR_RX:
        for m in rx.finditer(pencere):
            ms, me = a + m.start(), a + m.end()
            uzak = 0 if (ms < son and me > bas) else min(abs(ms - son), abs(bas - me))
            # sayıdan SONRA gelen ipucu ("40 times denser") öncekine göre biraz öncelikli
            if ms >= son:
                uzak -= 2
            if uzak < en_uzak:
                en_iyi, en_uzak = tur, uzak
    return en_iyi


def sayi_kapisi(metin: str, olgular: list[str], ozet: str = "", adlar=(), turler: list[str] | None = None) -> list[str]:
    """Metindeki sayısal iddiaları olgu bloğuyla karşılaştırır. [] = geçti.

    # 19 Ara: Gemini'ye "yalnız bu sayıları kullan" demek yetmez (TITLE GATE dersi:
    # model kuralı %83 yok saydı). Bu kapı Python'da, 0 API çağrısıyla denetler.
    Kurallar:
      - Sayının çevresinden TÜR çıkar (yoğunluk / uzaklık / yörünge süresi / ışınım …).
        Tür belli ve blokta o türden olgu varsa sayı O TÜRÜN değerlerinden biri olmalı
        ("40 kat yoğun" → kütle 39,1'e değil yoğunluk 5,2'ye bakılır).
      - Tür belli değilse sayı bloktaki/özetteki herhangi bir sayıyla eşleşmeli.
      - Yuvarlama toleransı: %5 ya da 2 anlamlı basamağa yuvarlama; "nearly/over/under" kipleri.
      - Yön iddiaları: "less/more starlight", "barely larger than Earth", "past X's orbit".
    adlar: öznenin adı/takma adları — içlerindeki rakamlar (TOI-849, Apollo 11) sayı sayılmaz.
    """
    ihlal: list[str] = []
    if not metin:
        return ihlal
    temiz = metin
    for ad in sorted({a for a in adlar if a}, key=len, reverse=True):
        temiz = re.sub(re.escape(ad), lambda m: " " * len(m.group(0)), temiz, flags=re.I)
    # katalog adı: Büyük harfle başlayan sözcük + rakam ("Voyager 1", "M87", "Kepler-22b")
    def _ad_maskele(m):
        onceki = m.group(1)
        if onceki.lower() in _AD_ONCESI_SERBEST:
            return m.group(0)
        return " " * len(m.group(0))
    temiz = re.sub(r"\b([A-Z][A-Za-z]*)[ -]?\d[\dA-Za-z.+\-−]*", _ad_maskele, temiz)

    if turler is None:
        turler = [_satir_turu(s) for s in olgular]
    tur_deger: dict[str, list[float]] = {}
    tur_aralik: dict[str, list[tuple[float, float]]] = {}
    hepsi_deger, hepsi_aralik = [], []
    for satir, tur in zip(olgular, turler):
        d, a = _olgu_degerleri(satir)
        tur_deger.setdefault(tur, []).extend(d)
        tur_aralik.setdefault(tur, []).extend(a)
        hepsi_deger += d; hepsi_aralik += a
    d, a = _olgu_degerleri(ozet or "")
    hepsi_deger += d; hepsi_aralik += a

    def destekli(n: float, kip: str, degerler, araliklar) -> bool:
        if any(_uyar(n, f, kip) for f in degerler):
            return True
        return any(lo * 0.97 <= n <= hi * 1.03 for lo, hi in araliklar)

    for b in _metin_sayilari(temiz):
        n = b["deger"]
        if n == 1 and not b.get("kat"):
            continue
        oncesi = temiz[max(0, b["bas"] - 22):b["bas"]]
        kip = next((k for k, rx in _KIP_RX if rx.search(oncesi)), "tam")
        tur = _tur_bul(temiz, b["bas"], b["son"])
        adaylar = [n]
        if b.get("yuzde"):
            adaylar.append(n / 100.0)      # "%60" ↔ olgudaki 0.60
        if tur and tur_deger.get(tur):
            if not any(destekli(x, kip, tur_deger[tur], tur_aralik.get(tur, [])) for x in adaylar):
                ihlal.append(f"'{b['ham'].strip()}' ({tur}) olgu bloğunda yok — bloktaki {tur}: "
                             + ", ".join(_bicim(v) for v in tur_deger[tur][:4]))
            continue
        if b.get("kat") and not tur:
            continue                        # "half the sky", "twice as nice" — türsüz kat sözcüğü iddia değil
        if not any(destekli(x, kip, hepsi_deger, hepsi_aralik) for x in adaylar):
            ihlal.append(f"'{b['ham'].strip()}' olgu bloğunda yok")

    # yön / yörünge iddiaları
    isinim = tur_deger.get("isinim", [])
    if isinim:
        oran = isinim[0]
        for m in _RX_ISINIM_YON.finditer(temiz):
            yon = (m.group(1) or m.group(4) or "").lower()
            if yon in ("less", "fewer", "weaker", "dimmer") and oran >= 1:
                ihlal.append(f"'{m.group(0)}': yön yanlış — olgu: Dünya'nın {_bicim(oran)} katı ışınım (DAHA FAZLA)")
            if yon in ("more", "stronger") and oran < 1:
                ihlal.append(f"'{m.group(0)}': yön yanlış — olgu: Dünya'nın {_bicim(oran)} katı ışınım (DAHA AZ)")
    m = _RX_BOYUT_YON.search(temiz)
    if m:
        dunya = [float(x) for s, t in zip(olgular, turler) if t == "boyut"
                 for x in re.findall(r"([\d.]+) Earth radii", s)]
        if dunya and min(dunya) > 1.3:
            ihlal.append(f"'{m.group(0)}': olgu {_bicim(min(dunya))} Dünya yarıçapı — 'biraz büyük' değil")
    for m in _RX_YORUNGE.finditer(temiz):
        gezegen = (m.group(2) or m.group(3)).lower()
        au = [x for s, t in zip(olgular, turler) if t == "yaricap_au"
              for x in (_f(y) for y in re.findall(r"([\d.]+)(?=[–\s]*AU| AU)", s.split(";")[0])) if x]
        au += [hi for s, t in zip(olgular, turler) if t == "yaricap_au" for _, hi in _olgu_degerleri(s.split(";")[0])[1]]
        if not au:
            ihlal.append(f"'{m.group(0)}': yörünge kıyası olgu bloğunda yok")
        elif _GEZEGEN_AU_D[gezegen] > max(au):
            ihlal.append(f"'{m.group(0)}': yanlış — yarıçap en çok {_bicim(max(au))} AU, "
                         f"{gezegen.title()} yörüngesi {_GEZEGEN_AU_D[gezegen]} AU")
    return ihlal


_ETIKET_TUR = [
    (r"^radius in AU", "yaricap_au"), (r"^volume", "hacim"), (r"^light would need", "isik_suresi"),
    (r"^(mean |equatorial )?(radius|diameter)|^dimensions|^width|^length|^depth|^height|^size", "boyut"),
    (r"^(launch )?mass", "kutle"), (r"^density", "yogunluk"), (r"^surface gravity", "cekim"),
    (r"^(escape velocity|average orbital speed|rotational velocity)", "hiz"),
    (r"^rotation period", "donus"), (r"^orbital period", "yorunge_suresi"),
    (r"^(orbital distance|closest approach|farthest point)", "yorunge_uzakligi"),
    (r"^(mean |surface |equilibrium )?temperature", "sicaklik"), (r"^luminosity", "parlaklik"),
    (r"^starlight received", "isinim"), (r"^distance from Earth", "uzaklik"), (r"^age", "yas"),
    (r"^(known moons|number of stars|known planets)", "sayi"), (r"^discovered:", "kesif"),
    (r"^(launched|landed|last perihelion|next perihelion)", "tarih"),
    (r"^(mission duration|observation arc)", "sure"), (r"^surface pressure", "basinc"),
    (r"^axial tilt", "egim"), (r"^orbital eccentricity", "dismerkezlik"), (r"^redshift", "kirmizi_kayma"),
    (r"^apparent magnitude", "kadir"),
    (r"^[a-z ]*(radius|diameter|circumference)", "boyut"), (r"^[a-z ]*\bmass\b", "kutle"),
    (r"^[a-z ]*density", "yogunluk"), (r"^[a-z ]*temperature", "sicaklik"),
    (r"^[a-z ]*luminosity", "parlaklik"), (r"^[a-z ]*distance", "uzaklik"),
    (r"^[a-z ]*(velocity|speed)", "hiz"), (r"^[a-z ]*rotation", "donus"), (r"^[a-z ]*gravity", "cekim"),
    (r"^[a-z ]*\bage\b", "yas"),
]
_ETIKET_TUR_RX = [(re.compile(r, re.I), t) for r, t in _ETIKET_TUR]


def _satir_turu(satir: str) -> str:
    """Düz olgu satırından türü geri çıkarır (haberler.json yalnız metin taşısa da kapı çalışsın)."""
    for rx, t in _ETIKET_TUR_RX:
        if rx.search(satir or ""):
            return t
    return "diger"

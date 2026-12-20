"""
gorsel_qc.py — Görsel-Konu Eşleşme Kontrolü (Gemini Vision).

Pexels/Wikimedia'dan indirilen bir görselin konuyla GERÇEKTEN ilgili olup
olmadığını Gemini Vision'a sorar. Alakasızsa False döner → montajci başka
klip dener.

Kullanım (modül olarak):
    from gorsel_qc import gorsel_konuyla_eslesir_mi
    if gorsel_konuyla_eslesir_mi(image_path, "ocean sunfish", "Heaviest bony fish"):
        # kullan
"""
import os, sys, base64
from pathlib import Path

PANEL_KOK = Path(__file__).parent

# Vision çağrı kotası — quota dostu, her run max N call
GUNLUK_VISION_LIMITI = int(os.environ.get("VISION_DAILY_LIMIT", "60"))
SAYAÇ_DOSYA = PANEL_KOK / ".vision_sayac.json"


def _sayac_oku() -> dict:
    import json
    from datetime import date
    bugun = date.today().isoformat()
    if SAYAÇ_DOSYA.exists():
        try:
            d = json.loads(SAYAÇ_DOSYA.read_text())
            if d.get("tarih") == bugun: return d
        except Exception:
            pass
    return {"tarih": bugun, "kullanildi": 0}


def _sayac_artir():
    import json
    d = _sayac_oku()
    d["kullanildi"] = d.get("kullanildi", 0) + 1
    SAYAÇ_DOSYA.write_text(json.dumps(d))


def kota_var_mi() -> bool:
    return _sayac_oku().get("kullanildi", 0) < GUNLUK_VISION_LIMITI


def gorsel_konuyla_eslesir_mi(image_path: Path | str, keyword: str,
                              baslik: str = "", esik_skor: int = 6) -> bool:
    """Gemini Vision ile görsel-konu eşleşmesi sorar (0-10 skor).
    True = eşleşir, False = alakasız.

    Kota dolduğunda True döner (kötü filtreleme yerine geç ver)."""
    if not kota_var_mi():
        print(f"  [vision] kota doldu — kontrol atlandı, görsel kabul edildi")
        return True

    if not Path(image_path).exists():
        return False

    try:
        from google import genai
        from google.genai import types as gtypes
    except ImportError:
        return True  # SDK yoksa kontrolsüz geç

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        envf = PANEL_KOK / ".env"
        if envf.exists():
            for line in envf.read_text().splitlines():
                if line.startswith("GEMINI_API_KEY="):
                    api_key = line.split("=", 1)[1].strip()
                    break
    if not api_key:
        return True

    image_bytes = Path(image_path).read_bytes()
    mime = "image/jpeg" if str(image_path).lower().endswith((".jpg", ".jpeg")) else "image/png"

    soru = (
        f"This image will be used in a YouTube Shorts video about: '{baslik or keyword}'.\n"
        f"The keyword we searched was: '{keyword}'.\n\n"
        f"Rate how well the image MATCHES the actual subject on a 0-10 scale where:\n"
        f"  0-3 = WRONG subject (different species, unrelated scene)\n"
        f"  4-5 = Vaguely related but not the actual subject\n"
        f"  6-7 = Related (similar category, e.g. 'fish' for 'sunfish')\n"
        f"  8-10 = Direct match (shows the actual subject)\n\n"
        f"Output ONLY a single integer 0-10. No explanation."
    )

    try:
        # 23 Ağu: tek denemelik ham istemci yerine bridge'in retry + anahtar
        # rotasyonlu yolu (ilk 429'da kapı sessizce kapanıyordu — bkz vision_ortak.py)
        from vision_ortak import vision_uret
        resp = vision_uret(
            contents=[gtypes.Content(role="user", parts=[
                gtypes.Part.from_bytes(data=image_bytes, mime_type=mime),
                gtypes.Part.from_text(text=soru),
            ])],
            config=gtypes.GenerateContentConfig(
                temperature=0.1, max_output_tokens=10,
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        _sayac_artir()
        skor_metin = (resp.text or "").strip()
        # İlk integer'ı çıkar
        import re
        m = re.search(r"\d+", skor_metin)
        if not m:
            return True  # parse edilemezse kabul
        skor = int(m.group())
        eslesir = skor >= esik_skor
        print(f"  [vision] '{keyword[:30]}' eşleşme skoru: {skor}/10 → {'✓ kabul' if eslesir else '✗ red'}")
        return eslesir
    except Exception as h:
        print(f"  [vision] hata: {str(h)[:140]} — kontrolsüz kabul")
        return True


# ---------------------------------------------------------------------------
# 19 Ara 2026 — TOPLU PUANLAMA (tek Gemini çağrısı, N görsel)
# ---------------------------------------------------------------------------
# NEDEN: eski akış klip başına 1 vision çağrısı yapıyordu (video başına 3).
# Tempo için klip sayısı 5-8'e çıkınca bu 5-8 çağrı olurdu; ücretsiz kota zaten
# günün 3-4. videosunda bitiyor (ölçüm 29 Kas–19 Ara: CB koşularının %46'sında
# "tüm anahtar kotası doldu", vision 'kontrolsüz kabul' 31 klip/19 koşu).
# Artık videonun TÜM adayları (Pexels küçük resimleri + NASA/ESA video kareleri +
# NASA/Wikimedia fotoğrafları) tek istekte puanlanır: video başına vision çağrısı
# 3 → 1. Ayrıca skor bool'a ezilmeden döner; 0-3 (yanlış özne) ile 4-5 (genel
# uzay) ayrımı seçimde kullanılır.
TOPLU_AZAMI_GORSEL = 40


def _api_anahtari_var_mi() -> bool:
    if os.environ.get("GEMINI_API_KEY"):
        return True
    envf = PANEL_KOK / ".env"
    try:
        if envf.exists():
            for line in envf.read_text().splitlines():
                if line.startswith("GEMINI_API_KEY=") and line.split("=", 1)[1].strip():
                    return True
    except Exception:
        pass
    return False


def toplu_puan_ayristir(metin: str, adet: int) -> list:
    """Model çıktısından `adet` uzunlukta skor listesi (0-10 ya da None) — SIRAYA
    DAYALI eski biçimler: [7,2,9] · {"scores":[..]} · [{"frame":1,"score":7},..] ·
    "1: 7\n2: 2". Saf Python — ağsız sınanabilir.

    19 Ara (denetim): sıra kayması koruması. Eski sürüm gelen diziyi `adet`e kırpıp
    sonuna None ekliyordu: 8 kare için 7 skor gelince (3. atlanmış) 3., 5., 7. kareler
    YANLIŞ ONAY, 4. ve 6. haksız red alıyordu (denetim ölçümü, d05_vision.py). Artık:
      • çıktıdaki dizilerden TAM `adet` elemanlı olan seçilir (açıklamadaki '[3]' değil)
      • nesne listesinde frame/id alanı varsa skor O KAREYE yazılır (sıra önemsiz)
      • eleman sayısı tutmuyorsa sonuç TÜMÜYLE geçersizdir → hepsi None
        (hangi karenin atlandığı bilinemez; çağıran denetimsiz kipe düşer)."""
    import json, re
    bos = [None] * adet

    def _skor(x):
        try:
            return max(0, min(10, int(round(float(x)))))
        except (TypeError, ValueError):
            return None

    diziler = []
    for m in re.finditer(r"\[[^\[\]]*\]", metin or "", re.S):
        try:
            ham = json.loads(m.group(0))
        except Exception:
            continue
        if isinstance(ham, list) and ham:
            diziler.append(ham)
    for ham in diziler:
        if all(isinstance(x, dict) for x in ham):
            kimlikli = {}
            for x in ham:
                kid = x.get("frame", x.get("id", x.get("kare")))
                try:
                    kid = int(str(kid).strip().lstrip("Ff#"))
                except (TypeError, ValueError):
                    kid = None
                if kid is not None:
                    if kid in kimlikli:
                        return bos                    # aynı kare iki kez: güvenilmez
                    kimlikli[kid] = _skor(x.get("score", x.get("skor")))
            if kimlikli:
                if set(kimlikli) - set(range(1, adet + 1)):
                    return bos                        # var olmayan kare numarası
                return [kimlikli.get(i) for i in range(1, adet + 1)]
    tam = [d for d in diziler if len(d) == adet and not any(isinstance(x, dict) for x in d)]
    if tam:
        return [_skor(x) for x in tam[0]]
    if diziler:
        return bos                                    # dizi var ama eleman sayısı tutmuyor
    ciftler = re.findall(r"(?m)^\s*(\d{1,2})\s*[:.)\-]\s*(\d{1,2})\b", metin or "")
    if ciftler:
        tablo = {}
        for a, b in ciftler:
            if int(a) in tablo or not 1 <= int(a) <= adet:
                return bos
            tablo[int(a)] = _skor(b)
        return [tablo.get(i) for i in range(1, adet + 1)]
    return bos


# 19 Ara (denetim / yönetici kararı): KİMLİKLİ TOPLU PUANLAMA.
# Her kare, sırayla SAYILAMAYAN rastgele bir kodla etiketlenir ("Frame K7"); model
# {"K7": 7, "M2": 2, …} döndürür ve skor koda göre eşlenir. Böylece model bir kareyi
# atlar, başa özet skoru koyar ya da sırayı karıştırırsa skorlar yine doğru kareye
# gider; atlanan kare yalnız kendisi 'ölçülemedi' olur. Bilinmeyen kod / aynı koda iki
# farklı skor / yarıdan az eşleşme → yanıt TÜMÜYLE geçersiz (hepsi None).
_KOD_HARF = "ABCDEFGHJKLMNPQRSTUVWXYZ"          # I ve O yok (1/0 ile karışmasın)


def kare_kodlari(adet: int, tohum: int | None = None) -> list:
    """`adet` benzersiz 2 karakterli kod (harf+rakam). Sıra rastgele: 'A1,A2,A3…'
    gibi sayılabilir bir dizi DEĞİL (model etikete bakmak zorunda kalsın)."""
    import random
    tum = [h + r for h in _KOD_HARF for r in "23456789"]
    random.Random(tohum).shuffle(tum)
    return tum[:adet]


def kimlikli_puan_ayristir(metin: str, kodlar: list) -> tuple:
    """(skor listesi, durum). durum: 'tam' | 'eksik:<n>' | 'gecersiz:<neden>'.
    Yalnız "KOD": sayı çiftlerine bakar (kesik JSON'da da çalışır)."""
    import re
    n = len(kodlar)
    bos = [None] * n
    ciftler = re.findall(r"[\"']?\b([A-Z][0-9])\b[\"']?\s*[:=]\s*(-?\d+(?:\.\d+)?)",
                         metin or "")
    if not ciftler:
        return bos, "gecersiz:kod yok"
    gecerli = set(kodlar)
    tablo: dict = {}
    for kod, deger in ciftler:
        if kod not in gecerli:
            return bos, f"gecersiz:bilinmeyen kod {kod}"
        sk = max(0, min(10, int(round(float(deger)))))
        if kod in tablo and tablo[kod] != sk:
            return bos, f"gecersiz:{kod} iki farklı skor"
        tablo[kod] = sk
    if len(tablo) * 2 < n:
        return bos, f"gecersiz:yalnız {len(tablo)}/{n} kod"
    skorlar = [tablo.get(k) for k in kodlar]
    return skorlar, ("tam" if len(tablo) == n else f"eksik:{n - len(tablo)}")


def toplu_puanla(ogeler: list, konu: str) -> list:
    """ogeler: [{"yol": Path, "hedef": "bu çekim ne göstermeli"}...]
    Dönüş: her öge için 0-10 skor; ölçülemeyen None. TEK Gemini çağrısı.
    Hata/kota/anahtar yok → hepsi None (çağıran 'denetimsiz' kipine düşer;
    koşu ölmez). 19 Ara (denetim): skorlar kare KODUYLA eşlenir (sıra kaymasına
    karşı), bkz. kimlikli_puan_ayristir."""
    n = len(ogeler)
    if n == 0:
        return []
    bos = [None] * n
    if not kota_var_mi():
        print("  [vision] günlük sayaç doldu — toplu denetim atlandı")
        return bos
    if not _api_anahtari_var_mi():
        print("  [vision] GEMINI_API_KEY yok — toplu denetim atlandı")
        return bos
    try:
        from google.genai import types as gtypes
    except ImportError:
        return bos

    gecerli = []     # (asıl indeks, bayt, mime, hedef)
    for i, o in enumerate(ogeler[:TOPLU_AZAMI_GORSEL]):
        try:
            yol = Path(o["yol"])
            veri = yol.read_bytes()
            if len(veri) < 300:
                continue
            mime = ("image/png" if yol.suffix.lower() == ".png" else "image/jpeg")
            gecerli.append((i, veri, mime, str(o.get("hedef") or konu)[:120]))
        except Exception:
            continue
    if not gecerli:
        return bos

    k = len(gecerli)
    kodlar = kare_kodlari(k)
    ornek = ", ".join(f'"{c}": {v}' for c, v in zip(kodlar[:3], (7, 2, 9)))
    giris = (
        f"You are checking candidate frames for a YouTube Shorts video about: '{konu[:200]}'.\n"
        f"Below are {k} frames. Each frame is introduced by a line 'Frame <ID>' where <ID> "
        f"is a two-character code (for example {kodlar[0]}), followed by its TARGET = what "
        f"that shot should show, followed by the image itself.\n"
        f"Some frames are a two-panel strip (start and end of the SAME clip, side by side): "
        f"rate the strip by its WORSE panel.\n\n"
        f"Rate EACH frame 0-10 for how well it matches its TARGET:\n"
        f"  0-3 = WRONG: unrelated scene; people, presenters, interviews, audiences; "
        f"offices, labs, hardware, rockets or launch pads (unless the target names them); "
        f"on-screen text, logos, title cards, charts, diagrams, maps; household objects; "
        f"or a DIFFERENT well-known object than the target (e.g. Earth or Earth's Moon "
        f"when the target is another planet, moon or exoplanet)\n"
        f"  4-5 = space-related and looks fine, but generic — not the target\n"
        f"  6-7 = same category as the target (e.g. a gas giant for 'Jupiter'); plausible\n"
        f"  8-10 = shows the target itself\n\n"
        f"Output ONLY one JSON object that maps EVERY frame ID to its integer score, "
        f"using the IDs exactly as given, {k} entries, e.g. {{{ornek}}}. "
        f"Never invent, skip or renumber IDs. No other text."
    )
    parcalar = [gtypes.Part.from_text(text=giris)]
    for kod, (_i, veri, mime, hedef) in zip(kodlar, gecerli):
        parcalar.append(gtypes.Part.from_text(text=f"Frame {kod} — TARGET: {hedef}"))
        parcalar.append(gtypes.Part.from_bytes(data=veri, mime_type=mime))
    try:
        from vision_ortak import vision_uret
        resp = vision_uret(
            contents=[gtypes.Content(role="user", parts=parcalar)],
            config=gtypes.GenerateContentConfig(
                temperature=0.1, max_output_tokens=max(128, 48 + 12 * k),
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        _sayac_artir()
        _ham = (resp.text or "").strip()
        skorlar, durum = kimlikli_puan_ayristir(_ham, kodlar)
        if durum.startswith("gecersiz:kod yok"):
            # model kodsuz, düz dizi döndürdü: yalnız eleman sayısı TAM tutuyorsa kabul
            skorlar = toplu_puan_ayristir(_ham, k)
            durum = ("sirali" if any(x is not None for x in skorlar)
                     else "gecersiz:kod yok, dizi de tutmuyor")
        if durum.startswith("gecersiz"):
            print(f"  [vision] UYARI: toplu yanıt GEÇERSİZ ({durum}) — hiçbir skor "
                  f"kullanılmadı, denetimsiz kip (çıktı: {_ham[:80]!r})")
            return bos
        if durum.startswith("eksik"):
            _yok = [c for c, s_ in zip(kodlar, skorlar) if s_ is None]
            print(f"  [vision] UYARI: {k} kareden {len(_yok)} tanesi yanıtta yok "
                  f"({', '.join(_yok[:6])}) — yalnız onlar 'ölçülemedi' sayıldı")
        elif durum == "sirali":
            print(f"  [vision] not: yanıt kodsuz ama tam {k} elemanlı dizi — sırayla eşlendi")
    except Exception as h:
        print(f"  [vision] toplu denetim hatası: {str(h)[:140]} — denetimsiz devam")
        return bos
    for (i, _v, _m, _h), sk in zip(gecerli, skorlar):
        bos[i] = sk
    olculen = [s for s in bos if s is not None]
    if olculen:
        print(f"  [vision] toplu denetim: {len(olculen)}/{n} görsel puanlandı, "
              f"ort {sum(olculen)/len(olculen):.1f}/10 (tek çağrı, kimlikli eşleme)")
    return bos


def main():
    """CLI test: python gorsel_qc.py image.jpg 'sunfish'"""
    if len(sys.argv) < 3:
        print("Kullanım: python gorsel_qc.py <image_path> <keyword> [baslik]")
        return 1
    r = gorsel_konuyla_eslesir_mi(
        sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "",
    )
    print(f"Eşleşir mi: {r}")
    return 0 if r else 1


if __name__ == "__main__":
    sys.exit(main())

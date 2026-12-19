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
    """Model çıktısından `adet` uzunlukta skor listesi (0-10 ya da None).
    Saf Python — ağsız sınanabilir. Kabul edilen biçimler: [7,2,9] ·
    {"scores":[..]} · "1: 7\n2: 2" · düz "7 2 9"."""
    import json, re
    skorlar: list = []
    m = re.search(r"\[[^\[\]]*\]", metin or "", re.S)
    if m:
        try:
            ham = json.loads(m.group(0))
            for x in ham:
                if isinstance(x, dict):
                    x = x.get("score", x.get("skor"))
                try:
                    skorlar.append(max(0, min(10, int(round(float(x))))))
                except (TypeError, ValueError):
                    skorlar.append(None)
        except Exception:
            skorlar = []
    if not skorlar:
        ciftler = re.findall(r"(?m)^\s*(\d{1,2})\s*[:.)\-]\s*(\d{1,2})\b", metin or "")
        if ciftler:
            tablo = {int(a): int(b) for a, b in ciftler}
            skorlar = [(max(0, min(10, tablo[i])) if i in tablo else None)
                       for i in range(1, adet + 1)]
    if not skorlar:
        return [None] * adet
    skorlar = skorlar[:adet]
    return skorlar + [None] * (adet - len(skorlar))


def toplu_puanla(ogeler: list, konu: str) -> list:
    """ogeler: [{"yol": Path, "hedef": "bu çekim ne göstermeli"}...]
    Dönüş: her öge için 0-10 skor; ölçülemeyen None. TEK Gemini çağrısı.
    Hata/kota/anahtar yok → hepsi None (çağıran 'denetimsiz' kipine düşer;
    koşu ölmez)."""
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
    giris = (
        f"You are checking candidate frames for a YouTube Shorts video about: '{konu[:200]}'.\n"
        f"Below are {k} numbered frames. Each has a TARGET = what that shot should show.\n"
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
        f"Output ONLY a JSON array of exactly {k} integers, in frame order. "
        f"Example for 3 frames: [7,2,9]. No other text."
    )
    parcalar = [gtypes.Part.from_text(text=giris)]
    for sira, (_i, veri, mime, hedef) in enumerate(gecerli, 1):
        parcalar.append(gtypes.Part.from_text(text=f"Frame {sira} — TARGET: {hedef}"))
        parcalar.append(gtypes.Part.from_bytes(data=veri, mime_type=mime))
    try:
        from vision_ortak import vision_uret
        resp = vision_uret(
            contents=[gtypes.Content(role="user", parts=parcalar)],
            config=gtypes.GenerateContentConfig(
                temperature=0.1, max_output_tokens=max(96, 24 + 8 * k),
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        _sayac_artir()
        _ham = (resp.text or "").strip()
        skorlar = toplu_puan_ayristir(_ham, k)
        _gelen = len([x for x in skorlar if x is not None])
        if 0 < _gelen < k:
            print(f"  [vision] UYARI: {k} kare için {_gelen} skor geldi — eksikler "
                  f"'ölçülemedi' sayıldı (çıktı: {_ham[:80]!r})")
    except Exception as h:
        print(f"  [vision] toplu denetim hatası: {str(h)[:140]} — denetimsiz devam")
        return bos
    for (i, _v, _m, _h), sk in zip(gecerli, skorlar):
        bos[i] = sk
    olculen = [s for s in bos if s is not None]
    if olculen:
        print(f"  [vision] toplu denetim: {len(olculen)}/{n} görsel puanlandı, "
              f"ort {sum(olculen)/len(olculen):.1f}/10 (tek çağrı)")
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

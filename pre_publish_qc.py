"""
pre_publish_qc.py — Yayın Öncesi Kalite Kontrolü (Faz 7).

Video upload edilmeden ÖNCE çağrılır:
  1) ffmpeg ile final mp4'ün 1. saniyesinden frame al
  2) Gemini Vision'a sor: "Bu hook çekici mi? Konu net mi?" (skor 0-10)
  3) Skor <5 ise UYARI flag — workflow private upload + denetim mail tetikler
     19 Ara: karar artık yukleyici.hook_karari'nda — eşik altı video YÜKLENMEZ
     (günde en çok 2 ret; 3.sünde eski davranış: private yükleme). Bu modül yalnız
     puan verir; ölçemezse (None, sebep) döner ve çağıran hiçbir şeyi override etmez.

Kullanım (modül):
    from pre_publish_qc import hook_qc
    skor, sebep = hook_qc(mp4_yolu, baslik, "main subject keyword")
"""
import os, sys, subprocess, tempfile
from pathlib import Path

PANEL_KOK = Path(__file__).parent


def skor_ayikla(cevap: str) -> tuple[int | None, str]:
    r"""Model yanıtından (puan 0-10, gerekçe). Okunamazsa (None, 'parse fail: …').

    # 19 Ara (denetim): eski ayrıştırma `re.search(r"(\d+)…")` yanıttaki İLK rakamı
    # alıyordu. Ölçüm (gerçek hook_qc, stub yanıt): 'The 1st frame shows a vivid red star.
    # 8|Striking' → 1 · '1st second frame: 9|excellent' → 1 · 'Rating 0-10: 7|good' → 0 ·
    # '12|x' → 12 · '4.5|ok' → 4. İstem '1st second' ve '0-10' dediği için modelin bunları
    # yinelemesi olası; yanlış okunan düşük puan artık videoyu ÇÖPE atıyor (yukleyici ret).
    # Yeni kural: puan, biçim işareti olan '|' çizgisinin hemen solundaki tam sayıdır
    # ('8|…', '**8**|…', '8/10|…'); çizgi yoksa yalnız yanıt doğrudan tam sayıyla başlıyorsa
    # ('7', '7 - clear', '7/10 clear') kabul edilir. 0-10 dışı ya da ondalık → ölçülemedi
    # (None) → çağıran HİÇBİR ŞEYİ override etmez (video reddedilmez)."""
    import re
    c = (cevap or "").strip()
    if not c:
        return None, "parse fail: boş yanıt"
    m = re.search(r"(?<![\d.,/])(\d{1,2})\s*[*`'\"]*\s*(?:/\s*10\b)?\s*[*`'\"]*\s*\|\s*(.*)", c)
    if not m:
        # çizgisiz yanıt: tam sayı + (satır sonu | ':' '-' '–' '—' ayırıcı | '/10'); nokta/virgül
        # ya da düz sözcük izliyorsa ('2. The…', '1 of the…') puan SAYILMAZ
        m = re.match(r"[\s*`'\"]*(\d{1,2})[*`'\"]*(?:\s*/\s*10\b\s*[:;–—\-]?|\s*(?:[:;–—]|-(?!\s*\d))|\s*$)\s*(.*)", c)
    if not m:
        return None, f"parse fail: {c[:80]}"
    skor = int(m.group(1))
    if not (0 <= skor <= 10):
        return None, f"parse fail (0-10 dışı): {c[:80]}"
    return skor, (m.group(2).strip().splitlines() or ["—"])[0].strip() or "—"


def hook_qc(mp4_yolu: Path, baslik: str = "", konu_keyword: str = "") -> tuple[int, str]:
    """Returns (skor 0-10, sebep). Skor <5 yayında flag açar."""
    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return None, "ffmpeg yok, QC atlandı"

    tmp_png = Path(tempfile.mktemp(suffix=".png"))
    try:
        r = subprocess.run(
            [ffmpeg, "-y", "-ss", "1", "-i", str(mp4_yolu),
             "-vframes", "1", "-q:v", "2", str(tmp_png)],
            capture_output=True, timeout=20,
        )
        if r.returncode != 0 or not tmp_png.exists():
            return None, "frame alınamadı"

        api_key = os.environ.get("GEMINI_API_KEY", "")
        if not api_key:
            envf = PANEL_KOK / ".env"
            if envf.exists():
                for line in envf.read_text().splitlines():
                    if line.startswith("GEMINI_API_KEY="):
                        api_key = line.split("=", 1)[1].strip()
                        break
        if not api_key:
            return None, "no api key, QC atlandı"

        from google import genai
        from google.genai import types as gtypes
        image_bytes = tmp_png.read_bytes()

        soru = (
            f"This is the FIRST FRAME (1st second) of a YouTube Shorts video.\n"
            f"Video title: '{baslik}'\n"
            f"Subject keyword: '{konu_keyword}'\n\n"
            f"Rate the HOOK quality 0-10 considering:\n"
            f"  - Is the subject clearly visible and on-topic?\n"
            f"  - Would a viewer scrolling Shorts STOP at this frame?\n"
            f"  - Is the visual interesting/striking (color, action, novelty)?\n\n"
            f"  0-3 = bad hook (boring/wrong subject/blurry)\n"
            f"  4-5 = mediocre (recognizable but not striking)\n"
            f"  6-7 = good (clear subject + visual interest)\n"
            f"  8-10 = excellent (instant grab)\n\n"
            f"Output a single integer 0-10 then a 1-line reason.\n"
            f"Format: '7|Clear octopus shot but dim lighting'\n"
            # 19 Ara (denetim): yanıtın başına açıklama/başlık eklenmesin (ayrıştırma '|' arar)
            f"Reply with ONLY that one line: <integer>|<reason>. No preamble, no other numbers before it."
        )
        # 23 Ağu: bridge retry + anahtar rotasyonu (bkz vision_ortak.py)
        from vision_ortak import vision_uret
        resp = vision_uret(
            contents=[gtypes.Content(role="user", parts=[
                gtypes.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                gtypes.Part.from_text(text=soru),
            ])],
            config=gtypes.GenerateContentConfig(
                temperature=0.2, max_output_tokens=80,
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        cevap = (resp.text or "").strip()
        return skor_ayikla(cevap)   # 19 Ara (denetim): ilk rakam değil, '|' solundaki puan
    except Exception as h:
        # 18 Tem FIX: eskiden 10 donuyordu -> Gemini kota/503 hatasinda
        # kalite kapisi "mukemmel" sanip zayif hook'lu videoyu hic filtrelemeden
        # public'e geciriyordu (TC+Mindgaps retention cokuslerinin bir parcasi).
        # None = "olculemedi", cagiran taraf override YAPMAZ (mevcut ayar korunur).
        return None, f"hata: {str(h)[:120]}"
    finally:
        tmp_png.unlink(missing_ok=True)


def main():
    if len(sys.argv) < 2:
        print("Kullanım: python pre_publish_qc.py <mp4_path> [baslik] [keyword]")
        return 1
    skor, sebep = hook_qc(
        Path(sys.argv[1]),
        sys.argv[2] if len(sys.argv) > 2 else "",
        sys.argv[3] if len(sys.argv) > 3 else "",
    )
    print(f"Skor: {skor}/10")
    print(f"Sebep: {sebep}")
    # 19 Ara: skor None (ölçülemedi) iken `None >= 5` TypeError atıyordu.
    if skor is None:
        return 2
    return 0 if skor >= 5 else 1


if __name__ == "__main__":
    sys.exit(main())

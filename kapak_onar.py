#!/usr/bin/env python3
"""
kapak_onar.py — Yanlış/uygunsuz kapak görselini videonun KENDİ karesiyle değiştirir.

19 Ara 2026 — NEDEN VAR:
  post_upload her public videoya, başlığın ilk 2 kelimesiyle Pexels'te arayıp çıkan
  İLK fotoğrafı denetimsiz kapak yapıyordu (thumbnail_ab.thumbnail_a_uret). Ölçüm:
  28 canlı kapaktan en az 8'i konuyla ilgisiz; "TOI-849b is a naked planetary core"
  videosunun (E9_hSrUR8ZQ) kapağı bir yetişkin ürünü fotoğrafıydı ("naked" araması).
  O yol kapatıldı; bu araç yayındaki bozuk kapakları onarmak için.

NASIL:
  YouTube her video için otomatik kare üretir ve özgün en-boy oranıyla şu adreste
  tutar:  https://i.ytimg.com/vi/<id>/oar1.jpg · oar2.jpg · oar3.jpg  (Shorts: 1080x1920)
  Bu kare videonun kendisidir; Pexels yok, yazı bindirme yok. Seçilen kare
  thumbnails.set ile kapak yapılır (çağrı başına 50 kota birimi).

KULLANIM:
  python kapak_onar.py <video_id>[:kare] [<video_id>[:kare] ...] [--kuru]
    kare = 1 | 2 | 3 | auto   (auto = en ayrıntılı, karanlık olmayan kare)
    --kuru = YouTube'a YAZMA; yalnız hangi karenin seçileceğini göster
  Örnek:  python kapak_onar.py E9_hSrUR8ZQ:3

  19 Ara (denetim) — TARAMA KİPİ (kimlik listesini elle çıkarmamak için):
  python kapak_onar.py --son N [--atla K] [--kuru]
    yuklemeler.json'daki HERKESE AÇIK ve Pexels kapağı kapatılmadan ÖNCE yüklenmiş
    (zaman < KAPAK_KAPANIS_UTC) videoların en yeni N tanesi; --atla K = en yeni K'yı geç
    (sayfa sayfa ilerlemek için: --son 20, sonra --son 20 --atla 20 …).
    Yazarken koşu başına en çok YAZMA_TAVANI video (kota: video başına 50 birim).
  '--' sonrası her argüman kimlik sayılır ('--' ile başlayan kimlikler için):
    python kapak_onar.py --kuru -- --abcDEF12345
"""
import io
import json
import re
import sys
import urllib.request
from pathlib import Path

PANEL_KOK = Path(__file__).parent
KARE_URL = "https://i.ytimg.com/vi/{vid}/oar{n}.jpg"
ASGARI_GENISLIK = 480      # bundan küçük kare = yer tutucu görsel, kapak yapılmaz
ASGARI_PARLAKLIK = 18.0    # 0-255 ortalama; altı neredeyse siyah kare
AZAMI_BAYT = 2 * 1024 * 1024   # YouTube kapak sınırı 2 MB
# 19 Ara (denetim): tarama kipi sabitleri.
# Pexels kapağını kapatan commit (81c9446) origin/main'e 2026-12-19 12:45 UTC'de girdi;
# ondan önce yüklenen her herkese açık video o yoldan kapak almış olabilir.
KAPAK_KAPANIS_UTC = "2026-12-19T12:45:00"
YAZMA_TAVANI = 20              # 20 × 50 = 1.000 birim (günlük 10.000'lik paylaşımlı kota)
KIMLIK_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def son_videolar(n: int, atla: int = 0, yol: Path | None = None) -> list[dict]:
    """yuklemeler.json → herkese açık + KAPAK_KAPANIS_UTC'den önce yüklenmiş kayıtlar,
    en yeniden eskiye; ilk `atla` geçilir, sonraki `n` döner. Dosya yok/bozuk → []."""
    try:
        ham = json.loads((yol or PANEL_KOK / "yuklemeler.json").read_text(encoding="utf-8"))
    except Exception as h:
        print(f"✗ yuklemeler.json okunamadı: {str(h)[:90]}")
        return []
    uygun = [k for k in ham if isinstance(k, dict) and KIMLIK_RE.match(str(k.get("video_id") or ""))
             and k.get("gizlilik") == "public" and str(k.get("zaman") or "")[:19] < KAPAK_KAPANIS_UTC]
    uygun.sort(key=lambda k: str(k.get("zaman") or ""), reverse=True)
    return uygun[max(0, atla):max(0, atla) + max(0, n)]


def argumanlari_coz(argv: list[str]) -> dict:
    """→ {"kuru", "son", "atla", "kimlikler": [(vid, kare)], "hatalar": [..]}.
    # 19 Ara (denetim): eski süzgeç '--' ile başlayan HER argümanı atıyordu; '--' ile
    # başlayan gerçek kimlik ('--abcDEF12345') sessizce düşüp kullanım metni basılıyordu.
    # Artık: bilinen seçenekler dışında, kimlik kalıbına (11 karakter) uyan her argüman
    # kimliktir; '--' ayırıcısından sonra gelenlerin hepsi kimliktir."""
    c = {"kuru": False, "son": 0, "atla": 0, "kimlikler": [], "hatalar": []}
    def _kimlik(a: str) -> None:
        vid, _, kare = a.partition(":")
        vid, kare = vid.strip(), (kare.strip() or "auto")
        if not KIMLIK_RE.match(vid):
            c["hatalar"].append(f"{a}: geçersiz video kimliği (11 karakter, A-Z a-z 0-9 _ -)")
        elif kare not in ("1", "2", "3", "auto"):
            c["hatalar"].append(f"{a}: kare 1|2|3|auto olmalı")
        else:
            c["kimlikler"].append((vid, kare))
    i, yalniz_kimlik = 0, False
    while i < len(argv):
        a = argv[i]; i += 1
        if yalniz_kimlik:
            _kimlik(a)
        elif a == "--":
            yalniz_kimlik = True
        elif a == "--kuru":
            c["kuru"] = True
        elif a in ("--son", "--atla") or a.startswith(("--son=", "--atla=")):
            ad, _, deger = a.partition("=")
            if not deger and i < len(argv):
                deger = argv[i]; i += 1
            if not deger.isdigit():
                c["hatalar"].append(f"{ad}: sayı bekleniyor")
            else:
                c[ad[2:]] = int(deger)
        else:
            _kimlik(a)
    return c


def kare_indir(vid: str, n: int) -> bytes | None:
    """Otomatik kareyi indir. Bulunamazsa/bozuksa None."""
    try:
        istek = urllib.request.Request(KARE_URL.format(vid=vid, n=n),
                                       headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(istek, timeout=20) as r:
            veri = r.read()
        if not veri.startswith(b"\xff\xd8"):      # JPEG imzası
            return None
        return veri
    except Exception as h:
        print(f"    kare {n} indirilemedi: {str(h)[:90]}")
        return None


def kare_olc(veri: bytes) -> dict | None:
    """Genişlik, yükseklik, ortalama parlaklık, ayrıntı (standart sapma)."""
    try:
        from PIL import Image, ImageStat
        img = Image.open(io.BytesIO(veri)).convert("L")
        st = ImageStat.Stat(img)
        return {"w": img.width, "h": img.height,
                "parlaklik": st.mean[0], "ayrinti": st.stddev[0]}
    except Exception as h:
        print(f"    kare ölçülemedi: {str(h)[:90]}")
        return None


def kare_sec(vid: str, istek: str) -> tuple[int, bytes] | None:
    """istek: '1'|'2'|'3'|'auto'. Uygun kareyi (no, bayt) döndür; yoksa None."""
    adaylar = [int(istek)] if istek in ("1", "2", "3") else [1, 2, 3]
    en_iyi = None
    for n in adaylar:
        veri = kare_indir(vid, n)
        if not veri:
            continue
        olcu = kare_olc(veri)
        if not olcu:
            continue
        uygun = (olcu["w"] >= ASGARI_GENISLIK and olcu["parlaklik"] >= ASGARI_PARLAKLIK
                 and len(veri) <= AZAMI_BAYT)
        print(f"    kare {n}: {olcu['w']}x{olcu['h']} parlaklık={olcu['parlaklik']:.0f} "
              f"ayrıntı={olcu['ayrinti']:.0f} {len(veri)//1024} KB {'✓' if uygun else '✗ uygun değil'}")
        if uygun and (en_iyi is None or olcu["ayrinti"] > en_iyi[2]):
            en_iyi = (n, veri, olcu["ayrinti"])
    return (en_iyi[0], en_iyi[1]) if en_iyi else None


def _youtube():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    SCOPES = ["https://www.googleapis.com/auth/youtube"]
    creds = Credentials.from_authorized_user_file(str(PANEL_KOK / "token.json"), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def kapak_yaz(yt, vid: str, veri: bytes) -> bool:
    from googleapiclient.http import MediaIoBaseUpload
    yt.thumbnails().set(
        videoId=vid,
        media_body=MediaIoBaseUpload(io.BytesIO(veri), mimetype="image/jpeg"),
    ).execute()
    return True


def main() -> int:
    c = argumanlari_coz(sys.argv[1:])
    kuru = c["kuru"]
    for h in c["hatalar"]:
        print(f"✗ {h}")
    if c["hatalar"]:
        return 2
    isler = list(c["kimlikler"])
    if c["son"]:
        if not kuru and c["son"] > YAZMA_TAVANI:
            print(f"✗ --son {c['son']}: yazarken koşu başına en çok {YAZMA_TAVANI} video "
                  f"(kota). --son {YAZMA_TAVANI} [--atla K] ile parça parça ilerleyin.")
            return 2
        taranan = son_videolar(c["son"], c["atla"])
        print(f"Tarama: yuklemeler.json'dan {len(taranan)} herkese açık video "
              f"({KAPAK_KAPANIS_UTC} UTC öncesi; atla={c['atla']})")
        for k in taranan:
            print(f"  - {k['video_id']}  {str(k.get('zaman') or '')[:16]}  {str(k.get('title') or '')[:70]}")
            if k["video_id"] not in [v for v, _ in isler]:
                isler.append((k["video_id"], "auto"))
    if not isler:
        print(__doc__)
        return 1
    yt = None
    hata = 0
    for vid, kare in isler:
        print(f"▶ {vid} (kare isteği: {kare})")
        secim = kare_sec(vid, kare)
        if not secim:
            print(f"  ✗ uygun kare yok — kapak DEĞİŞTİRİLMEDİ"); hata += 1; continue
        n, veri = secim
        if kuru:
            print(f"  (kuru) kare {n} seçilirdi — YouTube'a yazılmadı"); continue
        try:
            if yt is None:
                yt = _youtube()
            kapak_yaz(yt, vid, veri)
            print(f"  ✓ kapak = videonun kendi karesi (oar{n}) — https://youtu.be/{vid}")
        except Exception as h:
            print(f"  ✗ YouTube yazımı başarısız: {str(h)[:200]}"); hata += 1
    return 1 if hata else 0


if __name__ == "__main__":
    sys.exit(main())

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
"""
import io
import sys
import urllib.request
from pathlib import Path

PANEL_KOK = Path(__file__).parent
KARE_URL = "https://i.ytimg.com/vi/{vid}/oar{n}.jpg"
ASGARI_GENISLIK = 480      # bundan küçük kare = yer tutucu görsel, kapak yapılmaz
ASGARI_PARLAKLIK = 18.0    # 0-255 ortalama; altı neredeyse siyah kare
AZAMI_BAYT = 2 * 1024 * 1024   # YouTube kapak sınırı 2 MB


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
    argumanlar = [a for a in sys.argv[1:] if not a.startswith("--")]
    kuru = "--kuru" in sys.argv
    if not argumanlar:
        print(__doc__)
        return 1
    yt = None
    hata = 0
    for arg in argumanlar:
        vid, _, kare = arg.partition(":")
        vid, kare = vid.strip(), (kare.strip() or "auto")
        if kare not in ("1", "2", "3", "auto"):
            print(f"✗ {arg}: kare 1|2|3|auto olmalı"); hata += 1; continue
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

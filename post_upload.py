"""
post_upload.py — Yayın sonrası enrichment pipeline.

yukleyici.py'nin başarıyla bıraktığı .basarili_yayin JSON'unu okur ve
sırasıyla:
    1) (KAPALI — 19 Ara) Thumbnail üret + YouTube'a set
    2) Pinterest'e pin oluştur (varsa PINTEREST_TOKEN; görsel = videonun KENDİ karesi)
    3) Multilang caption yükle (ES)

19 Ara 2026 — KAPAK ADIMI KALDIRILDI (geri EKLEME):
  Bu betik her public videoya thumbnail_ab.uret_iki ile kapak yazıyordu; kapak,
  başlığın ilk 2 kelimesiyle Pexels'te aranıp çıkan İLK fotoğraftı — alaka/uygunluk
  denetimi yoktu. Ölçüm: 14/14 public koşuda "✓ Thumbnail A aktif"; indirilen 28 canlı
  kapağın en az 8'i konuyla ilgisiz, biri (E9_hSrUR8ZQ, "TOI-849b is a naked planetary
  core") yetişkin ürünü fotoğrafı. Shorts akışında kapak videonun kendi karesidir.
  Çağrı zinciri (grep, 19 Ara):
    main.yml "4b" → post_upload.main → thumbnail_uret_ve_yukle → thumbnail_ab.uret_iki
      → thumbnail.pexels_landscape_indir + thumbnail_ab.thumbnail_yt_set → thumbnails().set
    main.yml "8b" → thumbnail_ab.karsilastir → thumbnail_ab.thumbnail_yt_set
  Bu dosyada: thumbnail_uret_ve_yukle işlevi ve çağrısı SİLİNDİ. Ayrıca alt katmanlar
  da kilitli (thumbnail_ab.PEXELS_KAPAK_YAZIMI_ACIK=False, thumbnail.PEXELS_KAPAK_KAPALI
  =True) ve main.yml "8b" adımı kaldırıldı.

Hepsi continue-on-error mantığıyla — biri fail ederse diğerleri akar.

Kullanım:
    python post_upload.py  # .basarili_yayin'i okur, hepsini çağırır
"""
import json, os, sys, subprocess
from pathlib import Path

PANEL_KOK = Path(__file__).parent
BASARILI = PANEL_KOK / ".basarili_yayin"


def _veri_oku() -> dict:
    if not BASARILI.exists():
        print("[post_upload] .basarili_yayin yok — yayın olmamış veya zaten işlenmiş")
        sys.exit(0)
    return json.loads(BASARILI.read_text())


def kendi_karesi(veri: dict, hedef_png: Path, saniye: float = 1.0) -> Path | None:
    """Videonun KENDİ karesini (hook karesi, 1. saniye) PNG olarak çıkarır.
    19 Ara: Pinterest pini için tek görsel kaynağı budur (Pexels yolu kapalı).
    Yerel MP4 yoksa / ffmpeg yoksa / kare çıkmazsa None — çağıran pini ATLAR."""
    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        klasor = PANEL_KOK / "shorts_ciktilari"
        mp4 = klasor / str(veri.get("kaynak_dosya") or "")
        if not (veri.get("kaynak_dosya") and mp4.exists()):
            adaylar = sorted(klasor.glob("shorts_*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not adaylar:
                return None
            mp4 = adaylar[0]
        r = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostdin", "-y", "-ss", str(saniye), "-i", str(mp4),
             "-vframes", "1", str(hedef_png)],
            capture_output=True, timeout=30,
        )
        if r.returncode != 0 or not hedef_png.exists() or hedef_png.stat().st_size < 1000:
            return None
        return hedef_png
    except Exception as h:
        print(f"  kendi karesi alınamadı: {str(h)[:100]}")
        return None


def pinterest_pin_olustur(veri: dict, thumb_yolu: Path | None) -> bool:
    """Pinterest'e pin oluştur."""
    try:
        import pinterest_pin
        from pinterest_pin import pin_olustur
    except ImportError as h:
        print(f"  pinterest_pin modül yok: {h}"); return False
    # 19 Ara: belirteç yoksa hiç uğraşma (ölçüm: PINTEREST_TOKEN tanımlı değil, adım her
    # koşuda başarısızdı). Görsel yoksa da pin ATILMAZ — pinterest_pin görselsiz çağrıda
    # Pexels'e düşüyordu (başlığın ilk kelimesiyle arama); o kaynak artık kapalı.
    try:
        if not pinterest_pin._token():
            print("  Pinterest atlandı: PINTEREST_TOKEN yok"); return False
    except Exception:
        pass
    if thumb_yolu is None:
        print("  Pinterest atlandı: videonun kendi karesi alınamadı (Pexels görseli kullanılmaz)")
        return False
    sonuc = pin_olustur(
        veri["video_id"], veri["title"],
        veri.get("aciklama", "") or veri["title"],
        thumb_yolu,
    )
    return sonuc is not None


def multilang_caption(veri: dict) -> bool:
    """Senaryodan TR/ES/PT altyazı yükle. Senaryo dosyası ses_ciktilari/'da."""
    # Senaryo dosyasını bul (seslendirici çıktısı)
    ses_klasor = PANEL_KOK / "ses_ciktilari"
    if not ses_klasor.exists():
        print("  ses_ciktilari klasörü yok"); return False
    # 19 Ara: "*.txt" → "senaryo_*.txt". Klasörde artık hook_<damga>.txt de olabiliyor
    # (montaj/senaryo paketleri); en yeni .txt o olursa altyazı diye hook yazısı yüklenirdi.
    txt_dosyalar = sorted(ses_klasor.glob("senaryo_*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not txt_dosyalar:
        print("  Senaryo .txt bulunamadı"); return False
    senaryo_yolu = txt_dosyalar[0]

    try:
        r = subprocess.run(
            ["python3", str(PANEL_KOK / "multilang_caption.py"),
             veri["video_id"], str(senaryo_yolu),
             # 7 Ağu KOTA FIX: 3 dil = 1200 birim/video. upload(1600)×4 + captions(1200)×4
             # = 11.200 > 10.000 günlük limit → günün son videosunda kota bitiyor ve
             # kapak/altyazı/yorum sessizce düşüyordu (3 gecede kanıtlandı). Tek dile
             # indirildi: 400 birim/video, günlük toplam ~8.000 (güvenli bölge).
             "--diller", "es"],
            timeout=120, capture_output=True, text=True,
        )
        print(r.stdout[-500:])
        if r.stderr: print(r.stderr[-300:])
        return r.returncode == 0
    except Exception as h:
        print(f"  multilang fail: {h}"); return False


def main() -> int:
    veri = _veri_oku()
    print(f"[post_upload] Video: {veri['video_id']} | {veri['title'][:50]}")

    sonuclar = {}

    # 1) Thumbnail — KALDIRILDI (19 Ara, dosya başındaki nota bak). Kapak yazılmaz.
    print("\n[1/3] Thumbnail: KAPALI (19 Ara) — kapak videonun kendi karesi olarak kalır")

    # 2) Pinterest pin — görsel yalnız videonun kendi karesi
    print("\n[2/3] Pinterest pin...")
    thumb_yolu = PANEL_KOK / f"_thumb_{veri['video_id']}.png"
    kare = None
    try:
        import pinterest_pin as _pp
        if _pp._token():
            kare = kendi_karesi(veri, thumb_yolu)
    except Exception:
        kare = None
    sonuclar["pinterest"] = pinterest_pin_olustur(veri, kare)

    # 3) Multilang caption
    print("\n[3/3] Multilang caption upload (es)...")
    sonuclar["multilang"] = multilang_caption(veri)

    # Temizle
    thumb_yolu.unlink(missing_ok=True)

    print(f"\n[post_upload] Özet:")
    for k, v in sonuclar.items():
        icon = "✓" if v else "✗"
        print(f"  {icon} {k}")

    # Hiç biri başarılı olmadıysa fail (workflow continue-on-error'lı zaten)
    return 0 if any(sonuclar.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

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
    # 19 Ara (denetim): pin_olustur ağ hatasında (ConnectionError/Timeout) istisna atıyor,
    # post_upload.main çöküyor ve [3/3] altyazı adımı HİÇ çalışmıyordu (ölçüldü: belirteç
    # tanımlı + ağ hatası). Pinterest yan iştir: hata yutulur, False dönülür.
    try:
        sonuc = pin_olustur(
            veri["video_id"], veri["title"],
            veri.get("aciklama", "") or veri["title"],
            thumb_yolu,
        )
    except Exception as h:
        print(f"  Pinterest pin atılamadı: {str(h)[:120]}"); return False
    return sonuc is not None


def pinterest_belirteci_gecerli(ag: bool = True) -> bool:
    """Pinterest belirteci VAR ve GEÇERLİ mi? (tek GET /v5/user_account, 10 sn)
    ag=False → yalnız yerel denetim (belirteç + pano kimliği var mı; istek gitmez).
    # 19 Ara (denetim / yönetici kararı): belirteci geçersiz yan kanal için dışarıya hiçbir
    # şey gitmesin (görselin pin gövdesinde base64 olarak POST edilmesi dahil).
    # Eskiden yalnız belirtecin VARLIĞINA bakılıyordu; süresi dolmuş belirteçle her
    # koşuda kare çıkarılıp görsel Pinterest'e POST ediliyor, 401 dönüyordu.
    # Yok / geçersiz / doğrulanamadı (ağ hatası) → False (adım hiç çalışmaz)."""
    try:
        import pinterest_pin as _pp
        belirtec = _pp._token()
        if not belirtec:
            return False
        # 19 Ara (denetim): pano kimliği yoksa pin_olustur zaten pin atmıyor (yalnız pano
        # listeliyor); o hâlde kare çıkarma + doğrulama isteği de boşa → adım hiç çalışmaz.
        if not (os.environ.get("PINTEREST_BOARD_ID") or getattr(_pp, "DEFAULT_BOARD", "")):
            print("  Pinterest pano kimliği (PINTEREST_BOARD_ID) yok — adım atlandı")
            return False
        if not ag:
            return True
        import requests
        r = requests.get(f"{_pp.API_BASE}/user_account",
                         headers={"Authorization": f"Bearer {belirtec}"}, timeout=10)
        if 200 <= int(r.status_code) < 300:
            return True
        print(f"  Pinterest belirteci geçersiz (HTTP {r.status_code}) — adım atlandı")
        return False
    except Exception as h:
        print(f"  Pinterest belirteci doğrulanamadı ({str(h)[:80]}) — adım atlandı")
        return False


# ---------------------------------------------------------------------------
# 19 Ara (denetim): CÜMLE CÜMLE ZAMANLI ES ALTYAZI
# multilang_caption.srt_uret tüm senaryoyu TEK cue olarak 00:00-00:30 arasına koyuyordu
# (ölçüm: gerçek senaryoyla cue sayısı 1, ~430 karakterlik tek blok; videolar 35-36 sn →
# son 5-6 sn altyazısız). Artık zamanlar seslendirici'nin altyazi_<damga>.ass'ından alınır
# (olaylar cümle sonu noktalamasına göre cümlelere toplanır), çeviri cümle cümle yapılır
# (tek istek, satır başına bir cümle; satır sayısı tutmazsa cümle başına istek).
# YouTube birim maliyeti aynı (tek captions.insert = 400). Herhangi bir adım tutmazsa
# ESKİ yol (multilang_caption.py alt süreci) aynen çalışır — fail-soft.
# ---------------------------------------------------------------------------
def _ass_zaman(t: str) -> float:
    s, _, cs = t.strip().partition(".")
    h, m, sn = (int(x) for x in s.split(":"))
    return h * 3600 + m * 60 + sn + (int((cs + "00")[:2]) / 100 if cs else 0)


def _srt_zaman(sn: float) -> str:
    ms = max(0, int(round(sn * 1000)))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def ass_cumleleri(ass_yolu: Path) -> list[tuple[float, float, str]]:
    """ASS Dialogue olaylarını cümle sonu noktalamasına göre cümlelere toplar →
    [(başlangıç, bitiş, metin)]. Okunamazsa []."""
    import re
    try:
        olaylar = []
        for satir in ass_yolu.read_text(encoding="utf-8").splitlines():
            if not satir.startswith("Dialogue:"):
                continue
            parca = satir.split(",", 9)
            if len(parca) < 10:
                continue
            metin = re.sub(r"\{[^}]*\}", "", parca[9]).replace("\\N", " ").replace("\\n", " ")
            metin = re.sub(r"\s+", " ", metin).strip()
            if metin:
                olaylar.append((_ass_zaman(parca[1]), _ass_zaman(parca[2]), metin))
        olaylar.sort(key=lambda o: o[0])
        cumleler, bas, son, kelimeler = [], None, None, []
        for b, e, m in olaylar:
            bas = b if bas is None else bas
            son, kelimeler = e, kelimeler + [m]
            if re.search(r"[.!?][\"')\]]*$", m):
                cumleler.append((bas, son, " ".join(kelimeler)))
                bas, son, kelimeler = None, None, []
        if kelimeler:
            cumleler.append((bas, son, " ".join(kelimeler)))
        return cumleler
    except Exception as h:
        print(f"  ASS okunamadı: {str(h)[:80]}")
        return []


def _kelime_hizala(ass_yolu: Path, cumleler: list) -> list[tuple[float, float, str]]:
    """ASS olaylarını (kelime/öbek) senaryo cümlelerine kümülatif kelime payıyla dağıtır.
    Kelime sayıları tutmasa da (rakam yazımı vb.) oransal eşleme sırayı korur. [] = olmadı."""
    import re
    olaylar = []
    for satir in ass_yolu.read_text(encoding="utf-8").splitlines():
        if not satir.startswith("Dialogue:"):
            continue
        parca = satir.split(",", 9)
        if len(parca) < 10:
            continue
        metin = re.sub(r"\{[^}]*\}", "", parca[9]).replace("\\N", " ").replace("\\n", " ")
        metin = re.sub(r"\s+", " ", metin).strip()
        if metin:
            olaylar.append((_ass_zaman(parca[1]), _ass_zaman(parca[2]), len(metin.split())))
    olaylar.sort(key=lambda o: o[0])
    if not olaylar:
        return []
    ass_top = sum(o[2] for o in olaylar)
    sen_kel = [max(1, len(c.split())) for c in cumleler]
    sen_top = sum(sen_kel)
    # her olayın ASS içindeki kümülatif orta noktası → senaryo kelime ekseni
    sonuc, i, birikim, sinir = [], 0, 0, 0
    sinirlar, t = [], 0
    for k in sen_kel:
        t += k
        sinirlar.append(t / sen_top)
    gruplar = [[] for _ in cumleler]
    for b, e, n in olaylar:
        orta = (birikim + n / 2) / ass_top
        birikim += n
        while sinir < len(sinirlar) - 1 and orta > sinirlar[sinir]:
            sinir += 1
        gruplar[sinir].append((b, e))
    for c, g in zip(cumleler, gruplar):
        if not g:
            return []          # bir cümleye hiç olay düşmediyse güvenme
        sonuc.append((g[0][0], g[-1][1], c))
    return sonuc


def zamanli_srt(senaryo: str, ass_yolu: Path, cevir) -> str | None:
    """Cümle cümle zamanlı SRT (hedef dilde). cevir(metin) -> str. Kurulamazsa None.
    Metin olarak senaryonun kendi cümleleri kullanılır (ASS'teki vurgu BÜYÜK harfleri
    çeviriye girmesin); cümle sayısı ASS ile tutmazsa ASS metni (küçük harfe çekilmiş)."""
    import re
    zamanlar = ass_cumleleri(ass_yolu)
    if not zamanlar:
        return None
    cum = [c.strip() for c in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", senaryo or "").strip()) if c.strip()]
    # 20 Ara (son doğrulama): seslendirici artık ASS kelimelerinden .,!? ayıklıyor →
    # noktalamaya dayanan ass_cumleleri tek blok (0–41 sn) veriyordu. Senaryoda birden
    # çok cümle varken ASS tek blok çıktıysa zamanları KELİME SIRASINA göre böl:
    # her cümle, senaryodaki kümülatif kelime payına düşen ASS olaylarının zamanını alır.
    if len(zamanlar) < len(cum) and len(cum) > 1:
        try:
            hizali = _kelime_hizala(ass_yolu, cum)
            if hizali:
                zamanlar = hizali
        except Exception as h:
            print(f"  kelime hizalama atlandı: {str(h)[:80]}")
    if len(cum) == len(zamanlar):
        kaynak = cum
    else:
        kaynak = [m[:1] + m[1:].lower() for _, _, m in zamanlar]
    toplu = cevir("\n".join(kaynak)) or ""
    if not toplu.strip():
        return None          # çeviri servisi yanıt vermedi → cümle başına deneme de boşa
    ceviri = [s.strip() for s in toplu.split("\n") if s.strip()]
    if len(ceviri) != len(kaynak):
        import time
        ceviri = []
        for c in kaynak:      # servis sınırı saniyede 5 istek
            ceviri.append((cevir(c) or "").strip())
            time.sleep(0.25)
    if not ceviri or any(not c for c in ceviri):
        return None
    cikti = []
    for i, ((b, e, _), metin) in enumerate(zip(zamanlar, ceviri), 1):
        cikti.append(f"{i}\n{_srt_zaman(b)} --> {_srt_zaman(max(e, b + 0.5))}\n{metin}\n")
    return "\n".join(cikti)


def zamanli_altyazi_yukle(veri: dict, senaryo_yolu: Path, dil: str = "es") -> bool | None:
    """True = yüklendi · False = yükleme denendi, başarısız · None = kurulamadı (eski yol dener)."""
    try:
        damga = senaryo_yolu.stem.removeprefix("senaryo_")
        ass = senaryo_yolu.parent / f"altyazi_{damga}.ass"
        if not ass.exists():
            print(f"  {ass.name} yok — eski (tek blok) yol")
            return None
        import multilang_caption as ml
        srt = zamanli_srt(senaryo_yolu.read_text(encoding="utf-8"), ass, lambda m: ml.metin_cevir(m, dil))
        if not srt:
            print("  zamanlı altyazı kurulamadı — eski (tek blok) yol")
            return None
        hedef = PANEL_KOK / f"_altyazi_{dil}_{veri['video_id']}.srt"
        hedef.write_text(srt, encoding="utf-8")
        try:
            print(f"  zamanlı altyazı: {srt.count(' --> ')} cümle ({ass.name})")
            return bool(ml.caption_yukle(ml.yt_istemci(), veri["video_id"], dil,
                                         ml.DESTEK_DILLER.get(dil, dil), hedef))
        finally:
            hedef.unlink(missing_ok=True)
    except Exception as h:
        print(f"  zamanlı altyazı hatası ({str(h)[:100]}) — eski (tek blok) yol")
        return None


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

    # 19 Ara (denetim): önce cümle cümle zamanlı yol; kurulamazsa (None) eski tek blok yol.
    # False = yükleme denendi ve başarısız → eski yol aynı birimi yeniden yakmasın.
    _zamanli = zamanli_altyazi_yukle(veri, senaryo_yolu, "es")
    if _zamanli is not None:
        return _zamanli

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
    # 19 Ara (denetim): belirteç geçerli değilse Pinterest adımı HİÇ çalışmaz (pin isteği
    # gitmez, görsel dışarı gönderilmez). Sıra: yerel denetim (belirteç + pano var mı) →
    # videonun kendi karesi (yerel ffmpeg) → kare varsa belirteç doğrulaması (tek GET) → pin.
    # Kare alınamazsa ağa hiç çıkılmaz.
    if pinterest_belirteci_gecerli(ag=False):
        try:
            kare = kendi_karesi(veri, thumb_yolu)
        except Exception:
            kare = None
        if kare is None:
            print("  Pinterest atlandı: videonun kendi karesi alınamadı (Pexels görseli kullanılmaz)")
            sonuclar["pinterest"] = False
        elif pinterest_belirteci_gecerli():
            sonuclar["pinterest"] = pinterest_pin_olustur(veri, kare)
        else:
            sonuclar["pinterest"] = False
    else:
        print("  Pinterest atlandı: belirteç yok ya da geçerli değil")
        sonuclar["pinterest"] = False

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

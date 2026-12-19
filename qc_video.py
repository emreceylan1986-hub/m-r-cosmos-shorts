#!/usr/bin/env python3
"""
qc_video.py — Yayınlanan video'yu indir, kalite kontrol et, sorun varsa issue aç.

Kontroller:
  1. Süre: 20-60 saniye arasında mı? (ideal 28-42; eşikler aşağıda, 19 Ara)
  2. Video=Ses süresi: 0.5sn fark içinde mi? (donma kontrolü)
  3. Son 2 saniye: ses var mı? (yarım kesilme kontrolü)
  4. YouTube video durumu: public mu private mı?
  5. Açıklama + tag tam mı?

19 Ara — BU BETİK HİÇ ÇALIŞMAMIŞTI: video_sure() `ffprobe` çağırıyordu, koşucuda
ffprobe yok (iş akışı yalnız tesseract kuruyor). 29 Kas-19 Ara arası yüklenen 81/81
CosmoBytes koşusunda `FileNotFoundError: 'ffprobe'` ile çöktü; workflow `|| echo "QC
sorunu var, issue açıldı"` yazıp geçti (issue de açılmadı). Süre/ses/donukluk hiç
ölçülmedi: fotoğraf kliplerinin ~11 sn tam donuk çıkması ve sesin -26 LUFS olması bu
yüzden haftalarca görülmedi. Düzeltme: bütün ölçümler montajcının kullandığı
imageio_ffmpeg ikilisiyle yapılır (ffprobe gerekmez; `ffmpeg` çağrıları da aynı
ikiliye bağlandı — koşucuda PATH'te ffmpeg de yok). Süre eşikleri de eskiydi
(50-65 sn "ideal"; gerçek videolar 26,5-40,8 sn, hedef 30-35) → güncellendi.
Eklenen ölçümler (hepsi UYARI, issue açmaz — eşikler canlıda ölçülene kadar):
bütünleşik ses yüksekliği (LUFS) ve altyazısız bantta donuk görüntü (freezedetect).

Çağrılış:
    python qc_video.py --video-id ABCdef12345
    python qc_video.py --son  # son 5 video toplu kontrol
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

PANEL_KOK = Path(__file__).parent
YUKLEMELER = PANEL_KOK / "yuklemeler.json"
# 29 Eki: QC videoyu YouTube'dan indirmeye calisiyordu; yt-dlp bot
# duvarina takildigi icin 110 kosunun HEPSINDE atlandi (hic calismadi).
# Video zaten runner'da duruyor — once ONU kullan.
CIKTI_KLASOR = PANEL_KOK / "shorts_ciktilari"
QC_LOG = PANEL_KOK / "qc_video.log"

# Eşikler
# 19 Ara: eski değerler MIN 25 / İDEAL 50-65 / MAX 70 idi (başka kanalın 60 sn
# şablonundan). Bu kanalın hedefi ~30-35 sn (kanal ölçümü: 45 sn üstü izlenmeyi
# yarıya düşürüyor), seslendirici'nin süre kapısı tavanı 58 sn.
MIN_SURE = 20          # altı SORUN (kesik/eksik video)
IDEAL_MIN = 28         # altı uyarı
IDEAL_MAX = 42         # üstü uyarı
MAX_SURE = 60          # üstü SORUN (seslendirici tavanı 58 sn + pay)
MAX_VIDEO_SES_FARKI = 0.5
MIN_SON_2SN_SES_DB = -45  # daha düşük = daha sessiz; -50 altı = "sessiz"
LUFS_ALT = -20.0       # bütünleşik yükseklik bunun altındaysa "ses kısık" uyarısı
LUFS_UST = -9.0        # üstündeyse "ses fazla yüksek" uyarısı
DONUK_ESIK_SN = 3.0    # altyazısız bant bu kadar süre kıpırtısız kalırsa "donuk bölüm" uyarısı


def log(msg):
    print(msg, flush=True)
    try:
        with open(QC_LOG, "a") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def video_indir(video_id, hedef):
    """yt-dlp ile video'yu indir."""
    try:
        subprocess.run(
            ["yt-dlp", "--quiet", "--no-warnings",
             "-f", "best[height<=720]",
             "-o", str(hedef),
             f"https://youtu.be/{video_id}"],
            check=True, timeout=120
        )
        return True
    except Exception as e:
        # yt-dlp yoksa (FileNotFoundError) / indirme / timeout → QC çökmesin
        return False


def _ffmpeg() -> str:
    """ffmpeg ikilisi: önce imageio_ffmpeg (requirements.txt'te, montajcı da bunu
    kullanıyor), yoksa PATH'teki ffmpeg. İkisi de yoksa '' (çağıran ölçemedi sayar)."""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or ""


_ZAMAN_RE = re.compile(r"time=(\d+):(\d\d):(\d\d(?:\.\d+)?)")
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")


def _akis_suresi(yol, akis: str) -> float:
    """Tek akışın (v:0 / a:0) süresi, ffprobe'suz: akış yeniden kodlanmadan null
    çıkışa kopyalanır, ffmpeg'in son `time=` değeri akışın bitiş zamanıdır.
    Akış yoksa ya da ölçülemezse 0.0."""
    ff = _ffmpeg()
    if not ff:
        raise RuntimeError("ffmpeg ikilisi bulunamadı (imageio_ffmpeg kurulu değil)")
    r = subprocess.run(
        [ff, "-hide_banner", "-nostdin", "-i", str(yol), "-map", f"0:{akis}",
         "-c", "copy", "-f", "null", "-"],
        capture_output=True, text=True, timeout=120)
    zamanlar = _ZAMAN_RE.findall(r.stderr or "")
    if not zamanlar:
        return 0.0
    sa, dk, sn = zamanlar[-1]
    return int(sa) * 3600 + int(dk) * 60 + float(sn)


def video_sure(yol):
    """Video stream süresi."""
    return _akis_suresi(yol, "v:0")


def ses_sure(yol):
    """Audio stream süresi."""
    return _akis_suresi(yol, "a:0")


def son_2sn_ses_db(yol, video_sure_sn):
    """Son 2 saniyenin ortalama ses dB değeri."""
    basla = max(0, video_sure_sn - 2)
    try:
        cikti = subprocess.run([
            _ffmpeg(), "-hide_banner", "-nostdin", "-ss", str(basla), "-t", "2",
            "-i", str(yol), "-af", "volumedetect", "-vn", "-f", "null", "-"
        ], capture_output=True, text=True, timeout=30).stderr
        for line in cikti.split("\n"):
            if "mean_volume" in line:
                db_str = line.split(":")[1].strip().replace(" dB", "")
                return float(db_str)
    except Exception:
        pass
    return -100.0


def ses_lufs(yol):
    """Bütünleşik ses yüksekliği (EBU R128, LUFS). Ölçülemezse None."""
    try:
        cikti = subprocess.run([
            _ffmpeg(), "-hide_banner", "-nostdin", "-i", str(yol),
            "-map", "0:a:0", "-af", "ebur128=peak=none", "-f", "null", "-"
        ], capture_output=True, text=True, timeout=120).stderr
        ozet = cikti[cikti.rfind("Summary:"):] if "Summary:" in cikti else ""
        m = re.search(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", ozet)
        return float(m.group(1)) if m else None
    except Exception:
        return None


def donuk_bolumler(yol):
    """Görüntünün ÜST-ORTA BANDINDA (yüksekliğin %8-%50'si, tam genişlik) kıpırtısız
    kalan bölümler: [(başlangıç_sn, süre_sn), ...]. Altyazı her kelimede değiştiği için
    tam karede donuk arka plan görünmez; bu bant yalnız arka plan klibini görür.
    CosmoBytes altyazısı 19 Ara'dan beri blok merkezi y=1250/1920 (%65), 128 punto →
    üç satırda bile üst kenarı ~%53; bant %50'de biter (seslendirici.ALTYAZI_Y değişirse
    burayı da güncelle). Hook yazısı (üstte, yalnız ilk ~2,5 sn) eşik süresinden kısadır.
    (Kardeş kanalda ilk deneme sol kenar şeridiydi: kenarı karanlık gerçek kliplerde —
    ortada hareket varken — yanlış alarm verdi; ölçüldü, değiştirildi.) Ölçülemezse None."""
    try:
        cikti = subprocess.run([
            _ffmpeg(), "-hide_banner", "-nostdin", "-i", str(yol), "-map", "0:v:0",
            "-vf", f"crop=iw:ih*0.42:0:ih*0.08,freezedetect=n=-50dB:d={DONUK_ESIK_SN}",
            "-an", "-f", "null", "-"
        ], capture_output=True, text=True, timeout=240).stderr
        baslar = [float(x) for x in re.findall(r"freeze_start:\s*(-?\d+(?:\.\d+)?)", cikti)]
        sureler = [float(x) for x in re.findall(r"freeze_duration:\s*(\d+(?:\.\d+)?)", cikti)]
        out = list(zip(baslar, sureler))
        if len(baslar) > len(sureler):          # video donukken bitti: süre satırı gelmez
            out.append((baslar[-1], -1.0))
        return out
    except Exception:
        return None


def altyazi_tasma_kontrol(video_yol):
    """Video'dan 3 frame al, OCR ile metin tespit, ekran sınırı dışında mı kontrol et.

    Hızlı yaklaşım (OCR yok): Üretim aşamasında ASS dosyası kontrol ediliyor.
    Burada video frame'inde altyazı kutusu çok geniş mi diye basit piksel kontrolü.
    Tesseract OCR yoksa skip eder.
    """
    try:
        # Tesseract var mı kontrol
        subprocess.run(["which", "tesseract"], capture_output=True, check=True, timeout=5)
    except Exception:
        return None  # OCR yok, skip

    # Video orta frame'i al (altyazı en olası)
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            frame_yol = tmp.name
        subprocess.run([
            _ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
            "-ss", "10", "-i", str(video_yol), "-vframes", "1", frame_yol
        ], check=True, timeout=20)

        # Tesseract ile pozisyon + boyut
        cikti = subprocess.run([
            "tesseract", frame_yol, "stdout", "tsv", "-l", "eng"
        ], capture_output=True, text=True, timeout=30).stdout

        os.unlink(frame_yol)

        # TSV header: level, page, block, par, line, word, left, top, width, height, conf, text
        max_genislik = 0
        for satir in cikti.split("\n")[1:]:
            parcalar = satir.split("\t")
            if len(parcalar) < 12 or not parcalar[11].strip():
                continue
            try:
                left = int(parcalar[6])
                width = int(parcalar[8])
                sag = left + width
                if sag > max_genislik:
                    max_genislik = sag
            except Exception:
                continue

        # 1080 piksel sınır, 80 piksel margin → 1000+ piksel = TAŞMA
        if max_genislik > 1000:
            return f"altyazi_tasma ({max_genislik}px > 1000)"
        return None
    except Exception:
        return None


def kontrol_et(video_id, yerel=None):
    """Bir video için tüm kontrolleri yap, rapor dict döndür.
    `yerel`: runner'da duran MP4 (varsa indirme yapilmaz)."""
    rapor = {"video_id": video_id, "url": f"https://youtu.be/{video_id}",
             "sorunlar": [], "uyarilar": [], "ok": True}

    with tempfile.TemporaryDirectory() as tmp:
        video_yol = Path(tmp) / "video.mp4"

        log(f"\n=== QC: {video_id} ===")
        if yerel and Path(yerel).exists():
            video_yol = Path(yerel)
            log(f"  yerel dosya kullanildi: {video_yol.name}")
        elif not video_indir(video_id, video_yol):
            rapor["uyarilar"].append("INDIRILEMEDI (yt-dlp yok ya da video hala isleniyor) — QC atlandi")
            rapor["olculemedi"] = True     # 19 Ara: "temiz" sayılmasın (çıkış kodu 3)
            log(f"  ⚠ Video indirilemedi → QC atlandi (hard-fail degil)")
            return rapor

        if not video_yol.exists() or video_yol.stat().st_size < 100_000:
            rapor["sorunlar"].append("VIDEO_BOYUT_KUCUK")
            rapor["ok"] = False
            return rapor

        # 19 Ara: ölçüm aracı çökerse (ikili yok, zaman aşımı) QC "sorun" DEĞİL
        # "ölçülemedi" der — eskiden burada atılan istisna bütün betiği düşürüyordu.
        try:
            v_sure = video_sure(video_yol)
            a_sure = ses_sure(video_yol)
        except Exception as h:
            rapor["uyarilar"].append(f"OLCULEMEDI ({str(h)[:90]})")
            rapor["olculemedi"] = True
            log(f"  ⚠ ölçülemedi: {str(h)[:120]}")
            return rapor
        if v_sure <= 0:
            rapor["sorunlar"].append("VIDEO_AKISI_OKUNAMADI")
            rapor["ok"] = False
            return rapor
        if a_sure <= 0:
            rapor["sorunlar"].append("SES_YOK (ses akışı yok ya da okunamadı)")
            rapor["ok"] = False
            rapor["video_sure"] = round(v_sure, 2)
            log(f"  ❌ ses akışı yok (video {v_sure:.1f}sn)")
            return rapor
        fark = abs(v_sure - a_sure)
        son_db = son_2sn_ses_db(video_yol, v_sure)

        rapor["video_sure"] = round(v_sure, 2)
        rapor["ses_sure"] = round(a_sure, 2)
        rapor["video_ses_fark"] = round(fark, 2)
        rapor["son_2sn_db"] = round(son_db, 2)

        log(f"  Video: {v_sure:.1f}sn, Ses: {a_sure:.1f}sn, Fark: {fark:.2f}sn, Son 2sn ses: {son_db:.1f}dB")

        # Kural 1: Süre
        if v_sure < MIN_SURE:
            rapor["sorunlar"].append(f"COK_KISA ({v_sure:.0f}sn < {MIN_SURE})")
            rapor["ok"] = False
        elif v_sure < IDEAL_MIN:
            rapor["uyarilar"].append(f"hedef_alti ({v_sure:.0f}sn < {IDEAL_MIN})")
        elif v_sure > MAX_SURE:
            rapor["sorunlar"].append(f"COK_UZUN ({v_sure:.0f}sn > {MAX_SURE})")
            rapor["ok"] = False
        elif v_sure > IDEAL_MAX:
            rapor["uyarilar"].append(f"hedef_ustu ({v_sure:.0f}sn > {IDEAL_MAX})")

        # Kural 2: Video=Ses
        if fark > MAX_VIDEO_SES_FARKI:
            if v_sure > a_sure + MAX_VIDEO_SES_FARKI:
                rapor["sorunlar"].append(f"DONUK_KUYRUK (video {v_sure-a_sure:.1f}sn fazla)")
                rapor["ok"] = False
            else:
                rapor["sorunlar"].append(f"SES_FAZLA (ses {a_sure-v_sure:.1f}sn fazla)")

        # Kural 3: Son 2sn sessizlik (=yarım kesilme veya kuyruk)
        if son_db < MIN_SON_2SN_SES_DB:
            rapor["uyarilar"].append(f"son_2sn_sessiz ({son_db:.0f}dB) — CTA kesilmiş olabilir")

        # Kural 4: Altyazı taşma (OCR varsa)
        # 19 Ara: SORUN → UYARI. Bu kural canlıda hiç çalışmadı (betik ondan önce
        # çöküyordu); OCR görüntüdeki HERHANGİ bir yazının sağ kenarına bakıyor ve
        # altyazı fontu/konumu 19 Ara'da değişti. Yanlış alarm oranı ölçülene kadar
        # issue açtırmaz, yalnız rapora yazar.
        tasma = altyazi_tasma_kontrol(video_yol)
        if tasma:
            rapor["uyarilar"].append(tasma + " — OCR, doğrulanmadı")

        # Kural 5 (19 Ara): ses yüksekliği. Teşhis: "ses kısık". Uyarı düzeyinde.
        lufs = ses_lufs(video_yol)
        if lufs is not None:
            rapor["lufs"] = round(lufs, 1)
            log(f"  Ses yüksekliği: {lufs:.1f} LUFS")
            if lufs < LUFS_ALT:
                rapor["uyarilar"].append(f"ses_kisik ({lufs:.1f} LUFS < {LUFS_ALT:.0f})")
            elif lufs > LUFS_UST:
                rapor["uyarilar"].append(f"ses_cok_yuksek ({lufs:.1f} LUFS > {LUFS_UST:.0f})")

        # Kural 6 (19 Ara): donuk arka plan. Teşhis: "foto kliplerde zoom hiç
        # çalışmıyor (donuk)". Üst-orta bant ≥3 sn kıpırtısızsa uyarı.
        donuk = donuk_bolumler(video_yol)
        if donuk:
            rapor["donuk"] = [(round(b, 1), round(su, 1)) for b, su in donuk]
            ozet = ", ".join(f"{b:.0f}.sn'den {'sona kadar' if su < 0 else f'{su:.0f} sn'}"
                             for b, su in donuk[:4])
            rapor["uyarilar"].append(f"donuk_bolum ({len(donuk)} adet: {ozet})")

        durum = "✓ OK" if rapor["ok"] else "❌ SORUN"
        log(f"  {durum} | Sorun: {len(rapor['sorunlar'])}, Uyarı: {len(rapor['uyarilar'])}")
        if rapor["sorunlar"]:
            for s in rapor["sorunlar"]: log(f"    ❌ {s}")
        if rapor["uyarilar"]:
            for u in rapor["uyarilar"]: log(f"    ⚠️  {u}")

    return rapor


def son_n_video(n=5):
    if not YUKLEMELER.exists():
        return []
    try:
        d = json.loads(YUKLEMELER.read_text())
        cift = []
        for v in d[-n:]:
            vid = v.get("video_id")
            if not vid:
                continue
            kaynak = v.get("kaynak_dosya") or ""
            yerel = CIKTI_KLASOR / kaynak if kaynak else None
            cift.append((vid, str(yerel) if yerel and yerel.exists() else None))
        return cift
    except Exception:
        return []


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--video-id", help="Tek bir video kontrol et")
    p.add_argument("--son", type=int, nargs="?", const=5, help="Son N video kontrol")
    p.add_argument("--issue", action="store_true", help="Sorun varsa GitHub issue aç")
    args = p.parse_args()

    if args.video_id:
        ids = [(args.video_id, None)]
    elif args.son:
        ids = son_n_video(args.son)
    else:
        # Default: son 1 video
        ids = son_n_video(1)

    if not ids:
        print("Kontrol edilecek video yok")
        sys.exit(0)

    raporlar = []
    for vid, yerel in ids:
        try:
            raporlar.append(kontrol_et(vid, yerel))
        except Exception as h:   # 19 Ara: tek videonun hatası betiği düşürmesin
            log(f"  ⚠ QC çöktü ({vid}): {str(h)[:160]}")
            raporlar.append({"video_id": vid, "url": f"https://youtu.be/{vid}", "ok": True,
                             "sorunlar": [], "uyarilar": [f"QC_COKTU ({str(h)[:90]})"],
                             "olculemedi": True})

    log("\n=== ÖZET ===")
    sorunlu = [r for r in raporlar if not r["ok"]]
    uyarili = [r for r in raporlar if r["uyarilar"]]
    log(f"Kontrol edilen: {len(raporlar)}")
    log(f"Sorunlu: {len(sorunlu)}")
    log(f"Uyarılı: {len(uyarili)}")

    # Issue aç
    if args.issue and sorunlu:
        body_lines = ["## 🚨 QC Sorunlu Videolar\n"]
        for r in sorunlu:
            body_lines.append(f"### {r['url']}")
            body_lines.append(f"- Video: {r.get('video_sure','?')}sn, Ses: {r.get('ses_sure','?')}sn, "
                              f"Yükseklik: {r.get('lufs','?')} LUFS")
            body_lines.append(f"- Sorunlar: {', '.join(r['sorunlar'])}")
            if r["uyarilar"]: body_lines.append(f"- Uyarılar: {', '.join(r['uyarilar'])}")
            body_lines.append("")
        body = "\n".join(body_lines)
        # Body'i dosyaya yaz, gh issue create kullansın
        body_dosya = PANEL_KOK / ".qc_issue_body.tmp"
        body_dosya.write_text(body)
        subprocess.run([
            "gh", "issue", "create",
            "--title", f"🚨 QC: {len(sorunlu)} video sorunlu",
            "--body-file", str(body_dosya)
        ], check=False)
        body_dosya.unlink(missing_ok=True)

    # Çıkış kodu: 0 = temiz, 1 = sorunlu video var, 3 = ÖLÇÜLEMEDİ (araç hatası).
    # 19 Ara: ölçülemeyen koşu "0 sorun" diye temiz görünmesin; workflow 3'ü ayrı yazar.
    if sorunlu:
        sys.exit(1)
    sys.exit(3 if any(r.get("olculemedi") for r in raporlar) else 0)


if __name__ == "__main__":
    main()

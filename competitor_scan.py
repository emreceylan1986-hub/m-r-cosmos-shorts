"""
competitor_scan.py — Rakip kanal trend tarayıcısı.

YouTube Data API ile hayvan/doğa nişindeki top kanalların son 7 günlük
yayınlarını çeker, izlenme + başlık paterni analizi yapar.

Çıktı: competitor_signals.json — haberci.py'nin Gemini fallback'ine ek seed.

# 19 Ara 2026: sinyal NİŞ + SHORTS ile sınırlandı.
#   Ölçüm (teşhis): liste Veritasium / Kurzgesagt / "Sea Lab" (@AnswersWithJoe) gibi uzay
#   dışı kanalları içeriyordu ve süre süzgeci yoktu → "10K+ view SPACE shorts … PROVEN VIRAL
#   RIGHT NOW" başlığı altında Gemini'ye 20-40 dakikalık, uzayla ilgisiz videolar gidiyordu.
#   Artık: (1) yalnız uzay kanalları, (2) süre ≤ 60 sn, (3) başlık/etiket uzay sözcüğü taşımalı.
#   Çıktıya "nis_filtreli": true yazılır; haberci bu bayrak yoksa sinyali prompt'a KOYMAZ.
#   (Yukarıdaki "hayvan/doğa nişi" ifadesi kopyalandığı kanaldan kalma, tarihsel.)

Kullanım:
    python competitor_scan.py
"""
import json, re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections import Counter

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build

PANEL_KOK = Path(__file__).parent
TOKEN = PANEL_KOK / "token.json"
SCOPES = ["https://www.googleapis.com/auth/youtube"]
CIKTI = PANEL_KOK / "competitor_signals.json"

# Animal/nature niche kanalları — manuel seçilmiş, yüksek izlenmeli
# 19 Ara: Veritasium, Kurzgesagt ve "Sea Lab" (@AnswersWithJoe — ad/handle uyuşmuyordu) ÇIKARILDI:
# genel bilim kanalları, yayınlarının çoğu uzay dışı ve uzun biçim. @astrokobi EKLENDİ
# (uzay Shorts kanalı; teşhiste vidIQ ile doğrulandı: son 44 Shorts'ta 3,13M / 1,62M / 1,05M).
RAKIP_KANALLAR = [
    {"name": "NASA", "handle": "@NASA"},
    {"name": "PBS Space Time", "handle": "@pbsspacetime"},
    {"name": "SciShow Space", "handle": "@scishowspace"},
    {"name": "Astrum", "handle": "@AstrumSpace"},
    {"name": "Cool Worlds", "handle": "@CoolWorldsLab"},
    {"name": "AstroKobi", "handle": "@astrokobi"},
]

KISA_AZAMI_SN = 60   # Shorts ölçütü (dikey/yatay API'den okunamıyor; süre en güvenli vekil)
NIS_SOZCUK = re.compile(
    r"\b(space|nasa|galax\w*|planet\w*|exoplanet\w*|star|stars|stellar|sun|solar|moon|lunar|mars|martian|"
    r"jupiter|saturn|venus|mercury|uranus|neptune|pluto|asteroid\w*|comet\w*|meteor\w*|black hole\w*|"
    r"nebula\w*|supernova\w*|universe|cosmos|cosmic|astronom\w*|astrophys\w*|telescope\w*|webb|jwst|hubble|"
    r"orbit\w*|rocket\w*|spacecraft|astronaut\w*|iss|milky way|quasar\w*|pulsar\w*|neutron star\w*|"
    r"light[- ]?years?|big bang|dark (matter|energy)|voyager|apollo|artemis|rover|eclipse\w*|aurora\w*)\b", re.I)


def sure_saniye(iso: str) -> int | None:
    """ISO 8601 süre ('PT1M5S', 'PT58S', 'PT1H2M') → saniye. Çözülemezse None."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not m or not any(m.groups()):
        return None
    g, sa, dk, sn = (int(x) if x else 0 for x in m.groups())
    return g * 86400 + sa * 3600 + dk * 60 + sn


def nis_ve_kisa_mi(video: dict) -> str | None:
    """None = sinyale girer. Aksi halde elenme nedeni ('uzun' | 'nis_disi' | 'sure_yok')."""
    sure = video.get("sure_sn")
    if sure is None:
        return "sure_yok"
    if sure > KISA_AZAMI_SN:
        return "uzun"
    metin = video.get("title", "") + " " + " ".join(video.get("tags") or [])
    if not NIS_SOZCUK.search(metin):
        return "nis_disi"
    return None

STOPWORDS = set("a an the of in on at to for from with by and or but it is are was were be has have had do does did this that these those i you we they he she his her their our its as not no yes if then so than which what who when where why how can will would could should may might must about into over under between among up down out off across after before above below behind through during without within against own".split())


def yt_istemci():
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds.expired and creds.refresh_token: creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def kanal_id_ve_uploads(yt, handle: str) -> tuple[str, str] | None:
    """Handle → (channel_id, uploads_playlist_id). 1 unit quota."""
    try:
        r = yt.channels().list(part="id,contentDetails", forHandle=handle).execute()
        if not r.get("items"):
            return None
        ch = r["items"][0]
        return (ch["id"], ch["contentDetails"]["relatedPlaylists"]["uploads"])
    except Exception:
        return None


def son_yayinlar(yt, uploads_pl: str, gun: int = 7) -> list[dict]:
    """uploads playlist'inden son N günlük yayınlar. 1 unit/sayfa (search 100 unit'in 1/100'ü).
    Tarih filtresi client tarafında yapılır."""
    after_dt = datetime.now(timezone.utc) - timedelta(days=gun)
    out = []
    try:
        # uploads zaten tarih-azalan sıralı, max 1 sayfa (50 video) yeter — son 7 günde 50'den fazla yayın olmaz
        r = yt.playlistItems().list(
            part="snippet,contentDetails",
            playlistId=uploads_pl,
            maxResults=20,
        ).execute()
        for it in r.get("items", []):
            pub = it["contentDetails"].get("videoPublishedAt") or it["snippet"]["publishedAt"]
            try:
                pub_dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
            except ValueError:
                continue
            if pub_dt < after_dt:
                continue
            out.append({
                "id": it["contentDetails"]["videoId"],
                "title": it["snippet"]["title"],
                "published": pub[:10],
            })
    except Exception as h:
        print(f"  playlistItems hata: {h}")
    return out


def main():
    # KOTA KORUMA: 24h cache (her run gereksiz, günde 1 yeter)
    if CIKTI.exists():
        yas_saat = (datetime.now(timezone.utc).timestamp() - CIKTI.stat().st_mtime) / 3600
        if yas_saat < 24:
            print(f"[competitor] cikti {yas_saat:.1f}h yaşında — 24h cache geçerli, skip.")
            return

    yt = yt_istemci()
    print(f"[competitor] {len(RAKIP_KANALLAR)} kanal taranıyor...")

    tum_video_ids = []
    kanal_yayinlari = {}
    for k in RAKIP_KANALLAR:
        info = kanal_id_ve_uploads(yt, k["handle"])
        if not info:
            print(f"  {k['name']} ID bulunamadı"); continue
        cid, uploads = info
        vids = son_yayinlar(yt, uploads, gun=7)
        kanal_yayinlari[k["name"]] = vids
        tum_video_ids.extend(v["id"] for v in vids)
        print(f"  {k['name']}: {len(vids)} yayın (7g)")

    # Stats batch
    stats = {}
    for i in range(0, len(tum_video_ids), 50):
        # 19 Ara: contentDetails eklendi (süre) — aynı çağrı, ek kota yok (videos.list = 1 birim)
        r = yt.videos().list(part="statistics,snippet,contentDetails",
                             id=",".join(tum_video_ids[i:i+50])).execute()
        for it in r.get("items", []):
            stats[it["id"]] = {
                "views": int(it["statistics"].get("viewCount", 0)),
                "title": it["snippet"]["title"],
                "tags": it["snippet"].get("tags") or [],
                "sure_sn": sure_saniye((it.get("contentDetails") or {}).get("duration", "")),
            }

    # 19 Ara: NİŞ + SHORTS süzgeci — yalnız ≤60 sn ve uzay sözcüğü taşıyan videolar
    elenen = Counter()
    gecen = []
    for v in stats.values():
        neden = nis_ve_kisa_mi(v)
        if neden:
            elenen[neden] += 1
        else:
            gecen.append(v)
    print(f"[competitor] süzgeç: {len(gecen)} kısa+niş video kaldı · elenen {dict(elenen)}")

    # En çok izlenen 30
    sirali = sorted(gecen, key=lambda v: -v["views"])
    top30 = sirali[:30]

    # Başlık kelime analizi
    kelime_sayaci = Counter()
    for v in top30:
        for w in re.findall(r"[A-Za-z]{3,}", v["title"].lower()):
            if w not in STOPWORDS:
                kelime_sayaci[w] += 1

    rapor = {
        "uretim": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kanal_sayisi": len([k for k, v in kanal_yayinlari.items() if v]),
        "toplam_yayin_7g": len(tum_video_ids),
        # 19 Ara: haberci bu bayrak olmadan sinyali kullanmaz (eski, süzgeçsiz dosya güvenli tarafta kalır)
        "nis_filtreli": True,
        "suzgec": {"azami_sure_sn": KISA_AZAMI_SN, "gecen": len(gecen), "elenen": dict(elenen)},
        "rakip_top_30_izlenme": [{"title": v["title"][:80], "views": v["views"], "sure_sn": v["sure_sn"]}
                                 for v in top30],
        "rakiplerden_top_kelimeler": kelime_sayaci.most_common(20),
        # Gemini fallback prompt'a sokulacak — taze + 'sıcak' başlık ipucu
        "ipucu_konular": [v["title"][:120] for v in top30[:10]],
    }

    CIKTI.write_text(json.dumps(rapor, ensure_ascii=False, indent=2))
    print(f"\n[competitor] Yazıldı: {CIKTI}")
    print(f"  Top 5 rakip yayın:")
    for v in top30[:5]:
        print(f"    {v['views']:>8} izl | {v['title'][:60]}")


if __name__ == "__main__":
    # 19 Ara: FAIL-SOFT — token yok / kota bitti / API hatası koşuyu ASLA düşürmesin.
    # (Workflow'da zaten "|| true" var; elle çalıştırmada da iz bırakıp 0 ile çıksın.)
    try:
        main()
    except Exception as _hata:
        print(f"[competitor] tarama atlandı ({type(_hata).__name__}: {str(_hata)[:120]})")

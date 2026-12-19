"""
hafta_rapor.py — Haftalık kanal performans raporu (Pazar gece).

Çıktı: hafta_rapor.md (markdown, repo'ya commit edilir, GitHub Issue açılır).

Metrikler:
  - Abone delta (geçen haftaya göre)
  - Toplam view (son 7 gün)
  - Top 3 video + alt 3 video
  - Pattern analizi (hangi başlık kalıbı ne kadar tuttu)
  - 0/<50 view video sayısı
  (19 Ara: hepsi yalnız HERKESE AÇIK Shorts üzerinden; gizli ve ≥3 dk videolar ayrı satırda)

Kullanım:
  python3 hafta_rapor.py                # rapor üret + repo'ya yaz
  python3 hafta_rapor.py --print-only   # sadece stdout
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

PANEL_KOK = Path(__file__).parent
TOKEN = PANEL_KOK / "token.json"
RAPOR = PANEL_KOK / "hafta_rapor.md"
GECMIS = PANEL_KOK / "hafta_rapor_gecmis.json"

SCOPES = ["https://www.googleapis.com/auth/youtube"]


def yt_istemci():
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


UZUN_VIDEO_SN = 180   # ≥3 dk = Shorts değil (YouTube Shorts üst sınırı 3 dk)
_SURE_RE = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def _sure_sn(iso: str) -> int:
    """ISO-8601 süre ('PT35S', 'PT10M35S', 'PT1H2M') → saniye. Okunamazsa 0."""
    m = _SURE_RE.match(iso or "")
    if not m:
        return 0
    g, sa, dk, sn = (int(x or 0) for x in m.groups())
    return g * 86400 + sa * 3600 + dk * 60 + sn


def ozet_hesapla(items: list, now: datetime) -> dict:
    """
    19 Ara — HAFTALIK SAYIM YALNIZ HERKESE AÇIK SHORTS ÜZERİNDEN.
    Eski sürüm son 30 yüklemeyi gizlilik ve süre süzmeden sayıyordu. Ölçüm (CosmoBytes,
    14 Ara raporu): "Alt 3"ün ÜÇÜ DE private videoydu (3sNdi2SK1CU, dGAo-R5CiAM,
    8X89Gc7gHik — yuklemeler.json'da gizlilik=private; 0 izlenme, çünkü kimseye
    gösterilmediler) ve "<50 izlenme 22/29" sayısına da bu gizli videolar giriyordu.
    Yani rapor kanalın en kötü videoları diye hiç yayınlanmamış videoları gösteriyordu.
    Artık: privacyStatus != public olanlar ve ≥180 sn olanlar Top/Alt/ortalama/"<50"
    sayımına girmez; ayrı listelenir. `items` = videos().list öğeleri (stub'lanabilir).
    """
    vlist, gizli, uzun = [], [], []
    for it in items or []:
        try:
            pub = datetime.fromisoformat(it["snippet"]["publishedAt"].replace("Z", "+00:00"))
            st = it.get("statistics", {})
            v = {
                "id": it["id"],
                "title": it["snippet"]["title"],
                "views": int(st.get("viewCount", 0)),
                "likes": int(st.get("likeCount", 0)),
                "comments": int(st.get("commentCount", 0)),
                "age_h": (now - pub).total_seconds() / 3600,
                "sure_sn": _sure_sn((it.get("contentDetails") or {}).get("duration", "")),
                "gizlilik": (it.get("status") or {}).get("privacyStatus", "public"),
            }
        except Exception:
            continue
        if v["gizlilik"] != "public":
            gizli.append(v)
        elif v["sure_sn"] >= UZUN_VIDEO_SN:
            uzun.append(v)
        else:
            vlist.append(v)
    son7 = [v for v in vlist if v["age_h"] < 168]
    izl = sorted(v["views"] for v in son7)
    toplam = sum(izl)
    return {
        "son7": son7,
        "top": sorted(son7, key=lambda x: -x["views"])[:3],
        "bot": sorted(son7, key=lambda x: x["views"])[:3],
        "toplam_view": toplam,
        "ort_view": toplam // max(1, len(son7)),
        "medyan_view": izl[len(izl) // 2] if izl else 0,
        "alt50": sum(1 for x in izl if x < 50),
        "gizli7": [v for v in gizli if v["age_h"] < 168],
        "uzun7": [v for v in uzun if v["age_h"] < 168],
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--print-only", action="store_true")
    args = p.parse_args()

    yt = yt_istemci()
    now = datetime.now(timezone.utc)

    # Kanal istatistik
    ch = yt.channels().list(part="snippet,statistics,contentDetails", mine=True).execute()["items"][0]
    st = ch["statistics"]
    kanal_adi = ch["snippet"]["title"]
    abone = int(st.get("subscriberCount", 0))
    toplam_view = int(st.get("viewCount", 0))
    toplam_video = int(st.get("videoCount", 0))

    # Geçen hafta karşılaştırma
    gecmis = []
    if GECMIS.exists():
        try:
            gecmis = json.loads(GECMIS.read_text())
        except Exception:
            gecmis = []
    onceki = gecmis[-1] if gecmis else None
    abone_delta = abone - onceki["abone"] if onceki else 0
    view_delta = toplam_view - onceki["toplam_view"] if onceki else 0

    # Son 50 yükleme (haftalık pencere: son 7 gün; günde 4 video = ~28)
    # 19 Ara: maxResults 30→50 (aynı kota: 1 birim). 30 ile 7 günlük pencere (28 video)
    # + gizli/uzun videolar sığmıyordu.
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    pi = yt.playlistItems().list(part="contentDetails", playlistId=uploads, maxResults=50).execute()
    ids = [it["contentDetails"]["videoId"] for it in pi["items"]]
    ham = []
    for i in range(0, len(ids), 50):
        r = yt.videos().list(part="snippet,statistics,status,contentDetails",
                             id=",".join(ids[i:i+50])).execute()
        ham.extend(r.get("items", []))
    o = ozet_hesapla(ham, now)
    son7, s7_top, s7_bot = o["son7"], o["top"], o["bot"]
    s7_toplam_view, s7_ort_view, s7_sifir = o["toplam_view"], o["ort_view"], o["alt50"]

    md = [f"# 📊 {kanal_adi} — Haftalık Rapor",
          f"_{now.isoformat(timespec='minutes')}_\n",
          "## Özet",
          f"- **Abone:** {abone:,} ({abone_delta:+d} bu hafta)",
          f"- **Toplam view:** {toplam_view:,} ({view_delta:+,} bu hafta)",
          f"- **Toplam video:** {toplam_video}",
          f"- **Son 7 gün (yalnız HERKESE AÇIK Shorts):** {len(son7)} video, "
          f"{s7_toplam_view:,} izl, ort {s7_ort_view}/video, medyan {o['medyan_view']}",
          f"- **<50 izl video sayısı:** {s7_sifir}/{len(son7)}",
          f"- **Gizli kalan (son 7 gün):** {len(o['gizli7'])} video — sayımlara KATILMADI"
          + (": " + ", ".join(f"`{v['id']}`" for v in o["gizli7"][:12]) if o["gizli7"] else ""),
          f"- **Uzun video (≥3 dk, son 7 gün):** {len(o['uzun7'])} — sayımlara KATILMADI"
          + (": " + ", ".join(f"{v['title'][:40]} ({v['views']} izl)" for v in o["uzun7"][:5])
             if o["uzun7"] else ""),
          "- _Not: izlenme = YouTube'un herkese açık sayacı (Shorts'ta ilk kareden sayılır); "
          "ilk saniyeleri geçen 'nitelikli izlenme' bundan düşüktür._",
          "",
          "## 🚀 Top 3 (son 7 gün, herkese açık Shorts)"]
    for v in s7_top:
        md.append(f"- **{v['views']:,}v** · {v['likes']}👍 · {v['comments']}💬 — {v['title']}")
    md.append("\n## 🪦 Alt 3 (son 7 gün, herkese açık Shorts)")
    for v in s7_bot:
        md.append(f"- **{v['views']:,}v** · {v['likes']}👍 · {v['comments']}💬 — {v['title']}")
    md.append("")
    md.append("## Karar verileri")
    md.append(f"- Faz 1 hedef: 500+ abone + günde 1000+ ort view → şu an: **{abone} abone / {s7_ort_view} ort**")
    md.append(f"- Aşıldı mı: {'✅ AŞILDI — Faz 2' if abone >= 500 and s7_ort_view >= 1000 else '❌ Henüz aşılmadı'}")

    rapor = "\n".join(md)
    print(rapor)

    if not args.print_only:
        RAPOR.write_text(rapor, encoding="utf-8")
        gecmis.append({
            "tarih": now.isoformat(timespec="minutes"),
            "abone": abone, "toplam_view": toplam_view, "toplam_video": toplam_video,
            "son7_view": s7_toplam_view, "son7_ort": s7_ort_view,
            # 19 Ara: son7_* artık yalnız herkese açık Shorts; önceki satırlarla
            # birebir kıyaslanmaz (onlarda gizli + uzun videolar da vardı).
            "son7_public_shorts": len(son7), "son7_medyan": o["medyan_view"],
            "son7_gizli": len(o["gizli7"]), "son7_uzun": len(o["uzun7"]),
            "sayim": "public-shorts",
        })
        GECMIS.write_text(json.dumps(gecmis, ensure_ascii=False, indent=2))
        print(f"\n[hafta_rapor] {RAPOR.name} ve {GECMIS.name} güncellendi.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

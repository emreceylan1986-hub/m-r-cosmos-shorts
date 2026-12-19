"""
retention_learner.py — Retention Drop-off Öğrenici (Faz 4).

YouTube Analytics API'den top 10 viralin retention curve'ünü çek:
    dimensions=elapsedVideoTimeRatio
    metrics=audienceWatchRatio,relativeRetentionPerformance

100 data point (0.01..1.0) verir → en büyük drop-off noktası bul → bu saniyeye
seslendirici.py prompt'una feedback yaz.

Çıktı: retention_feedback.json — seslendirici prompt'una otomatik yedirilir.

Kullanım:
    python retention_learner.py

# 19 Ara 2026:
#   · SÜRE VARSAYIMI DÜZELTİLDİ. Her video 30 sn sayılıyordu; "ilk_5sn_watch" alanı da aslında
#     eğrinin 5. NOKTASIYDI (videonun %5'i ≈ 1,5 sn), 5. saniyesi değil. Artık gerçek süre
#     videos.list(contentDetails) ile okunur (20 video = 1 kota birimi); okunamazsa 30 sn'ye düşer
#     ve kayıtta "sure_kaynagi": "varsayim" yazar.
#   · GİRİŞ TUTMA ölçüleri eklendi: 3. ve 5. saniyede izleyicinin kaçı duruyor + kanal medyanı.
#     Shorts'ta kaydırıp geçme kararı ilk saniyelerde verilir; drop-off saniyesinden daha
#     doğrudan bir "kanca çalışıyor mu" ölçüsüdür.
#   · DİKKAT (teşhis): retention_feedback.json'ı OKUYAN KOD YOK ("seslendirici prompt'una
#     otomatik yedirilir" cümlesi gerçekleşmemiş) ve state_push.sh commit etmiyor. Senaryo ve
#     yayın paketlerine istek yazıldı. Bu dosya canlı Analytics API ile SINANAMADI (yalnız stub).
"""
import json, sys
from datetime import datetime, timezone
from pathlib import Path

PANEL_KOK = Path(__file__).parent
TOKEN_AN = PANEL_KOK / "token_analytics.json"
TOKEN_BASIT = PANEL_KOK / "token.json"
CIKTI = PANEL_KOK / "retention_feedback.json"

# Shorts süresi tahmini (saniye) — 30s baz, ratio*30 ≈ saniye
SHORT_DURATION_SN = 30


def istemciler():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    SCOPES = [
        "https://www.googleapis.com/auth/youtube",
        "https://www.googleapis.com/auth/yt-analytics.readonly",
    ]
    yol = TOKEN_AN if TOKEN_AN.exists() else TOKEN_BASIT
    if not yol.exists():
        return None, None
    creds = Credentials.from_authorized_user_file(str(yol), SCOPES)
    try:
        if creds.expired and creds.refresh_token: creds.refresh(Request())
    except Exception as h:
        print(f"[retention] refresh fail: {h}"); return None, None
    try:
        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        yta = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)
        return yt, yta
    except Exception:
        return None, None


def kanal_id(yt) -> str:
    return yt.channels().list(part="id", mine=True).execute()["items"][0]["id"]


def video_retention(yta, ch_id: str, video_id: str) -> list[tuple[float, float]]:
    """Bir video için (ratio, audienceWatchRatio) listesi döner."""
    try:
        r = yta.reports().query(
            ids=f"channel=={ch_id}",
            startDate="2026-01-01",
            endDate=datetime.now(timezone.utc).date().isoformat(),
            metrics="audienceWatchRatio,relativeRetentionPerformance",
            dimensions="elapsedVideoTimeRatio",
            filters=f"video=={video_id};audienceType==ORGANIC",
        ).execute()
        return [(row[0], row[1]) for row in r.get("rows", [])]
    except Exception as h:
        print(f"  retention {video_id[:8]}: {h}"); return []


def sure_saniye(iso: str) -> int | None:
    """ISO 8601 süre ('PT34S', 'PT1M2S') → saniye."""
    import re
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not m or not any(m.groups()):
        return None
    g, sa, dk, sn = (int(x) if x else 0 for x in m.groups())
    return g * 86400 + sa * 3600 + dk * 60 + sn


def video_sureleri(yt, ids: list[str]) -> dict[str, int]:
    """19 Ara: gerçek video süreleri (sn). Hata → {} (çağıran 30 sn varsayımına düşer)."""
    sureler: dict[str, int] = {}
    try:
        for i in range(0, len(ids), 50):
            r = yt.videos().list(part="contentDetails", id=",".join(ids[i:i + 50])).execute()
            for it in r.get("items", []):
                sn = sure_saniye((it.get("contentDetails") or {}).get("duration", ""))
                if sn:
                    sureler[it["id"]] = sn
    except Exception as h:
        print(f"[retention] süre okunamadı ({type(h).__name__}) → {SHORT_DURATION_SN} sn varsayımı")
    return sureler


def saniyede_tutma(curve: list[tuple[float, float]], saniye: float, sure_sn: float) -> float | None:
    """Eğride verilen SANİYEYE en yakın noktadaki audienceWatchRatio (video o saniyeden kısaysa None)."""
    if not curve or not sure_sn or saniye > sure_sn:
        return None
    hedef = saniye / sure_sn
    return round(min(curve, key=lambda n: abs(n[0] - hedef))[1], 3)


def drop_noktalari(curve: list[tuple[float, float]], sure_sn: float = SHORT_DURATION_SN) -> list[dict]:
    """En büyük 3 drop noktasını bul (consecutive watchratio diff)."""
    if len(curve) < 2: return []
    drops = []
    for i in range(1, len(curve)):
        delta = curve[i-1][1] - curve[i][1]
        drops.append({"ratio_baslangic": round(curve[i-1][0], 2),
                      "ratio_son": round(curve[i][0], 2),
                      "watch_baslangic": round(curve[i-1][1], 3),
                      "watch_son": round(curve[i][1], 3),
                      "drop": round(delta, 3),
                      "saniye_yaklasik": round(curve[i][0] * (sure_sn or SHORT_DURATION_SN), 1)})
    drops.sort(key=lambda d: -d["drop"])
    return drops[:3]


def main() -> int:
    yt, yta = istemciler()
    if yt is None or yta is None:
        print("[retention] Analytics token yok — atlanır"); return 0

    yj = json.loads((PANEL_KOK / "yuklemeler.json").read_text())
    # Sadece public + en yeni 20 → quota'yı koru
    yj.sort(key=lambda v: v.get("zaman", ""), reverse=True)
    aday_ids = [v["video_id"] for v in yj if v.get("gizlilik", "public") == "public"][:20]

    ch_id = kanal_id(yt)
    print(f"[retention] {len(aday_ids)} video taranıyor...")

    rapor = {
        "uretim": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "video_analizi": {},
        "ortalama_drop_noktalari": {},
    }

    sureler = video_sureleri(yt, aday_ids)          # 19 Ara: gerçek süre
    tum_drop_saniyeler = []
    tutma3, tutma5 = [], []
    for vid in aday_ids:
        curve = video_retention(yta, ch_id, vid)
        if not curve: continue
        sure = sureler.get(vid) or SHORT_DURATION_SN
        drops = drop_noktalari(curve, sure)
        t3, t5 = saniyede_tutma(curve, 3, sure), saniyede_tutma(curve, 5, sure)
        rapor["video_analizi"][vid] = {
            "veri_nokta": len(curve),
            "sure_sn": sure,
            "sure_kaynagi": "api" if vid in sureler else "varsayim",
            # 19 Ara: aşağıdaki iki alan eski adlarıyla duruyor ama artık GERÇEK saniyeye göre
            # (eskiden eğrinin 5. noktası = videonun %5'iydi).
            "ilk_5sn_watch": t5 if t5 is not None else 0,
            "son_5sn_watch": (saniyede_tutma(curve, max(sure - 5, 0), sure) or 0),
            "ilk_3sn_tutma": t3,
            "ilk_5sn_tutma": t5,
            "top_3_drop": drops,
        }
        if t3 is not None: tutma3.append(t3)
        if t5 is not None: tutma5.append(t5)
        for d in drops:
            tum_drop_saniyeler.append(d["saniye_yaklasik"])

    def _medyan(x):
        x = sorted(x)
        return None if not x else (x[len(x) // 2] if len(x) % 2 else round((x[len(x) // 2 - 1] + x[len(x) // 2]) / 2, 3))
    rapor["giris_tutma"] = {"ilk_3sn_medyan": _medyan(tutma3), "ilk_5sn_medyan": _medyan(tutma5),
                            "video": len(tutma3)}
    if tutma3:
        print(f"  Giriş tutma medyanı: 3. sn {rapor['giris_tutma']['ilk_3sn_medyan']} · "
              f"5. sn {rapor['giris_tutma']['ilk_5sn_medyan']} ({len(tutma3)} video)")

    # Pattern: en sık drop saniyesi
    if tum_drop_saniyeler:
        from collections import Counter
        # 2'şer saniye aralıklara bucketle
        bucket = Counter(int(s // 2) * 2 for s in tum_drop_saniyeler)
        rapor["ortalama_drop_noktalari"] = {
            "en_sik_kayb_saniyeleri": bucket.most_common(5),
            "toplam_video": len(rapor["video_analizi"]),
        }
        print(f"\n  En sık drop noktası (sn): {bucket.most_common(3)}")

    # Seslendirici prompt'una geri feedback metni
    feedback_metin = (
        "REGISTERED RETENTION DROP-OFF FEEDBACK (own channel data):\n"
        f"Top drop seconds: {sorted(bucket.most_common(5), key=lambda x: -x[1]) if tum_drop_saniyeler else 'no data yet'}\n"
        "→ Place a strong curiosity boost (number, comparison, surprise) AT and JUST BEFORE these seconds.\n"
        # 19 Ara: giriş tutma — kanca için doğrudan ölçü
        + (f"Viewers still watching at second 3: {rapor['giris_tutma']['ilk_3sn_medyan']} "
           f"(median of {rapor['giris_tutma']['video']} videos; 1.0 = everyone).\n"
           if rapor["giris_tutma"]["ilk_3sn_medyan"] is not None else "")
    )
    rapor["seslendirici_feedback"] = feedback_metin

    CIKTI.write_text(json.dumps(rapor, ensure_ascii=False, indent=2))
    print(f"\n[retention] Yazıldı: {CIKTI}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

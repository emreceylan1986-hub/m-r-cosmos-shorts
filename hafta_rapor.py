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
import statistics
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


def _medyan(sayilar) -> float | int:
    """# 19 Ara (denetim): eski `izl[len(izl)//2]` çift sayıda ÜST ortayı alıyordu
    ([10,20,30,40] → 30). statistics.median → 25. Boş liste → 0."""
    s = list(sayilar)
    if not s:
        return 0
    m = statistics.median(s)
    return int(m) if float(m).is_integer() else round(m, 1)


OLGUN_SAAT = 72        # kırılım tablosuna giren video en az 3 günlük olmalı
ASGARI_N = 3           # n < 3 → "yetersiz" (medyan yine yazılır ama karar verisi değildir)
YUKLEMELER = PANEL_KOK / "yuklemeler.json"
HOOK_RET = PANEL_KOK / "hook_ret.json"


def kayitlari_oku(yol: Path | None = None) -> dict:
    """yuklemeler.json → {video_id: kayıt}. Yok/bozuk → {} (rapor kırılımsız çıkar)."""
    try:
        ham = json.loads((yol or YUKLEMELER).read_text(encoding="utf-8"))
        return {k["video_id"]: k for k in ham if isinstance(k, dict) and k.get("video_id")}
    except Exception:
        return {}


def _hook_bandi(k: dict) -> str:
    if "hook_skor" not in k:
        return "(eski kayıt — alan yok)"
    h = k.get("hook_skor")
    if h is None:
        return "ölçülemedi"
    try:
        h = int(h)
    except Exception:
        return "ölçülemedi"
    return "7+" if h >= 7 else ("5-6" if h >= 5 else "<5")


# (tablo başlığı, kayıttan etiket çıkaran işlev). Alan kayıtta HİÇ yoksa "eski kayıt":
# 19 Ara paketinden ÖNCE yüklenen videolar — yeni hattın etkisi bu satırla kıyaslanır.
KIRILIMLAR = [
    ("Başlık kalıbı (baslik_kalibi)", lambda k: k.get("baslik_kalibi") or ("(kalıpsız)" if "baslik_kalibi" in k else "(eski kayıt — alan yok)")),
    ("Anlatı iskeleti (iskelet)", lambda k: k.get("iskelet") or ("(kayıtsız)" if "iskelet" in k else "(eski kayıt — alan yok)")),
    ("Metadata yolu", lambda k: k.get("metadata_yolu") or ("(kayıtsız)" if "metadata_yolu" in k else "(eski kayıt — alan yok)")),
    ("Hook QC puanı", _hook_bandi),
    ("Hat sürümü", lambda k: "yeni hat (19 Ara+ kayıt)" if "metadata_yolu" in k else "eski hat"),
]


def kirilim_hesapla(public_shorts: list, kayitlar: dict) -> dict:
    """
    # 19 Ara (denetim / yönetici kararı): başlık kalıbı ve anlatı iskeletine göre
    # n + MEDYAN izlenme. Yalnız herkese açık Shorts (ozet_hesapla'nın 'vlist'i: gizli ve
    # ≥3 dk videolar zaten ayrılmış) ve en az OLGUN_SAAT saatlik videolar (taze videonun
    # izlenmesi henüz oturmamıştır). Video ↔ kayıt eşlemesi video_id ile; yuklemeler.json'da
    # kaydı olmayan video "(kayıt yok)" satırına düşer. Dönüş:
    #   {"olgun": n, "tablolar": [(başlık, [(etiket, n, medyan, yeterli_mi), …]), …]}
    """
    olgun = [v for v in public_shorts if v.get("age_h", 0) >= OLGUN_SAAT]
    tablolar = []
    for baslik, etiketle in KIRILIMLAR:
        grup = {}
        for v in olgun:
            k = kayitlar.get(v["id"])
            try:
                et = str(etiketle(k)) if k is not None else "(kayıt yok)"
            except Exception:
                et = "(okunamadı)"
            grup.setdefault(et, []).append(v["views"])
        satirlar = sorted(((et, len(iz), _medyan(iz), len(iz) >= ASGARI_N) for et, iz in grup.items()),
                          key=lambda s: (-s[1], s[0]))
        tablolar.append((baslik, satirlar))
    return {"olgun": len(olgun), "tablolar": tablolar}


def kirilim_md(kir: dict) -> list:
    """kirilim_hesapla çıktısı → markdown satırları."""
    md = [f"## 🧪 Kırılım — herkese açık Shorts, en az {OLGUN_SAAT // 24} günlük ({kir['olgun']} video)",
          f"_n < {ASGARI_N} olan satır karar verisi değildir. Medyan = YouTube herkese açık izlenme sayacı._"]
    if not kir["olgun"]:
        md.append("- Olgun video yok (hepsi 3 günden yeni) — tablo sonraki raporda dolacak.")
        return md
    for baslik, satirlar in kir["tablolar"]:
        md += ["", f"**{baslik}**", "", "| değer | n | medyan izlenme | not |", "|---|---:|---:|---|"]
        for et, n, med, yeterli in satirlar:
            md.append(f"| {et} | {n} | {med:,} | {'' if yeterli else 'yetersiz (n<' + str(ASGARI_N) + ')'} |")
    return md


def hook_ret_sayisi(now: datetime, yol: Path | None = None) -> int | None:
    """Son 7 günde hook QC'nin reddettiği (hiç yüklenmeyen) video sayısı. Dosya yok → None."""
    try:
        ham = json.loads((yol or HOOK_RET).read_text(encoding="utf-8"))
        liste = ham.get("retler", []) if isinstance(ham, dict) else ham
        n = 0
        for k in liste or []:
            try:
                t = datetime.fromisoformat(str(k.get("t", "")).replace("Z", "+00:00"))
                if t.tzinfo is None:
                    t = t.replace(tzinfo=timezone.utc)
                if (now - t).total_seconds() < 7 * 86400:
                    n += 1
            except Exception:
                continue
        return n
    except Exception:
        return None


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
        "medyan_view": _medyan(izl),   # 19 Ara (denetim): statistics.median (üst orta değil)
        "public_shorts": vlist,        # 19 Ara (denetim): kırılım tablosu için (tüm pencere)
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
    # 19 Ara (denetim): kırılım tablosu için ikinci sayfa (toplam ≤100 video ≈ 25 gün).
    # Kota: +1 birim (playlistItems) +1 birim (videos.list). Alınamazsa ilk 50 ile devam.
    try:
        if pi.get("nextPageToken"):
            pi2 = yt.playlistItems().list(part="contentDetails", playlistId=uploads, maxResults=50,
                                          pageToken=pi["nextPageToken"]).execute()
            ids += [it["contentDetails"]["videoId"] for it in pi2.get("items", [])]
    except Exception as _h:
        print(f"[hafta_rapor] ikinci sayfa alınamadı ({str(_h)[:80]}) — ilk 50 video ile devam")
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
    # 19 Ara (denetim): kalıp / iskelet / metadata yolu / hook puanı kırılımı. Rapor yalnız
    # Özet/Top/Alt basıyordu; "hangi başlık kalıbı / hangi iskelet tuttu" ölçülemiyordu.
    # Fail-soft: kırılım kurulamazsa raporun geri kalanı aynen çıkar.
    try:
        _ret7 = hook_ret_sayisi(now)
        if _ret7 is not None:
            md.insert(md.index("## 🚀 Top 3 (son 7 gün, herkese açık Shorts)") - 1,
                      f"- **Hook QC reddi (son 7 gün, hiç yüklenmeyen):** {_ret7}")
        md += kirilim_md(kirilim_hesapla(o.get("public_shorts", []), kayitlari_oku()))
        md.append("")
    except Exception as _h:
        md.append(f"_Kırılım tablosu kurulamadı: {str(_h)[:100]}_")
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

"""
pinned_comment.py — Creator Comment Bomba (Faz 4 turbo).

Yeni yayın sonrası kanalımız adına TOP-LEVEL yorum atar — "creator's badge"
alır → UI'da üst sıralarda görünür → zincir reaksiyon başlatır.

Yorum şablonu video konusuna uyarlanır (19 Ara: Gemini YOK, uzay şablonu + nesne adı):
    "Which part about Betelgeuse surprised you most? 👇"

NOT: YouTube API ile pinleme yok — pin sadece UI'dan yapılır. AMA creator
comment zaten "Pinned by creator" alanına manuel pin yapılana kadar bile
yüksek görünürlük alır + algoritma engagement signal sayar.

Kullanım (modül olarak):
    from pinned_comment import creator_comment_at
    creator_comment_at(yt, video_id, baslik)
"""
import sys
from pathlib import Path

PANEL_KOK = Path(__file__).parent

# Hazır soru havuzu — Gemini fail olursa düşülecek fallback
# 19 Ara (denetim bulgu 8/31, yönetici kararı): bu havuz kardeş kanaldan (doğa/hayvan) kopyaydı:
# uzay kanalında "Comment your favorite animal fact" ve "Nature is wild" yorumları atılıyordu.
# Uzaya uygun şablonlara geçildi ve Gemini çağrısı KALDIRILDI (0 çağrı: ücretsiz kota senaryo
# için korunur). Seçim deterministik (video_id'den): art arda aynı kalıp tekrarlanmaz.
SORULAR_ESKI_KARDES_KANAL = [   # (hafıza için duruyor — KULLANILMAZ)
    "Which fact shocked you most? Drop a 🤯 below!",
    "Comment your favorite animal fact 👇",
]
SORULAR = [   # {ozne}: videonun nesnesi; yoksa ÖZNESİZ şablonlar kullanılır
    "Would you rather see {ozne} up close or from a safe distance? 👇",
    "What should we cover after {ozne}? Name a planet, star or galaxy 👇",
    "Which part about {ozne} surprised you most? 👇",
    "If you could send one probe to {ozne}, what would it measure? 🔭",
    "Did you know about {ozne} before this video? 👇",
    "Which object in the night sky should be next? 🌌",
    "What's the strangest thing you know about space? 👇",
    "Planet, star or galaxy: which should we explore next? 🔭",
]
OZNESIZ = [s for s in SORULAR if "{ozne}" not in s]


def gemini_soru_uret(baslik: str, senaryo: str = "") -> str | None:
    """19 Ara (denetim): Gemini çağrısı kaldırıldı (0 çağrı). Geriye uyum için duruyor."""
    return None


def _ozne_bul(baslik: str) -> str:
    """Başlıktan nesne adı (konu_motoru ile; bulunamazsa ''). Ağ/çağrı yok."""
    try:
        import konu_motoru as km
        havuz = km.havuzu_yukle()
        oz = km.basliktan_ozneler(baslik or "", havuz)
        if oz:
            k = next((h for h in havuz if h.get("anahtar") == oz[0]), None)
            if k and k.get("ad"):
                return k["ad"]
    except Exception:
        pass
    return ""


def soru_sec(baslik: str = "", video_id: str = "", ozne: str = "") -> str:
    """Deterministik soru: aynı video için hep aynı, ardışık videolarda farklı kalıp."""
    import hashlib
    ozne = (ozne or _ozne_bul(baslik)).strip()
    havuz = [s for s in SORULAR if "{ozne}" in s] if ozne and len(ozne) <= 40 else OZNESIZ
    sira = int(hashlib.sha1((video_id or baslik or "x").encode("utf-8")).hexdigest(), 16) % len(havuz)
    return havuz[sira].format(ozne=ozne)


def creator_comment_at(yt, video_id: str, baslik: str = "", senaryo: str = "", ozne: str = "") -> str | None:
    """Creator olarak top-level comment at. Comment ID döner. (19 Ara: 0 Gemini çağrısı.)"""
    soru = soru_sec(baslik, video_id, ozne)
    try:
        r = yt.commentThreads().insert(
            part="snippet",
            body={"snippet": {
                "videoId": video_id,
                "topLevelComment": {
                    "snippet": {"textOriginal": soru}
                }
            }}
        ).execute()
        cid = r.get("id")
        print(f"  ✓ Creator yorum atıldı: '{soru[:60]}' (id={cid[:30]}...)")
        return cid
    except Exception as h:
        msg = str(h)[:200]
        print(f"  ✗ Creator yorum fail: {msg}")
        return None


def main() -> int:
    """Standalone test: .basarili_yayin'den video_id okuyup yorum at."""
    import json
    f = PANEL_KOK / ".basarili_yayin"
    if not f.exists():
        print("Test için .basarili_yayin yok"); return 1
    d = json.loads(f.read_text())

    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    SCOPES = ["https://www.googleapis.com/auth/youtube.force-ssl",
              "https://www.googleapis.com/auth/youtube"]
    creds = Credentials.from_authorized_user_file(str(PANEL_KOK / "token.json"), SCOPES)
    if creds.expired and creds.refresh_token: creds.refresh(Request())
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)

    cid = creator_comment_at(yt, d["video_id"], d.get("title", ""))
    return 0 if cid else 1


if __name__ == "__main__":
    sys.exit(main())

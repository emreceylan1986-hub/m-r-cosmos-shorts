"""
bridge.py — Gemini Yazılım Denetleme Köprüsü

Bir kod parçasını Gemini 2.5 Flash'a gönderir, JSON formatında
analiz ve karar (ONAY / RED) alır.

Bağımlılık:
    pip install google-genai

Kullanım:
    from bridge import kod_analiz_et
    sonuc = kod_analiz_et(open("script.py").read())
    if sonuc["karar"] == "ONAY":
        ...
"""

import json
import os
import re
import sys
from pathlib import Path

from google import genai
from google.genai import types


def _json_temizle_ve_parse(ham: str) -> dict:
    """
    Gemini bazen JSON spec'ine aykırı escape'ler döndürüyor (örn: \\[ ).
    Üç aşamalı kurtarma:
      1) doğrudan parse
      2) geçersiz escape'leri (\\X → \\\\X) düzeltip parse
      3) regex ile temel alanları çıkar (BELIRSIZ kararı ile fallback)
    """
    try:
        return json.loads(ham)
    except json.JSONDecodeError:
        pass

    onarilmis = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', ham)
    try:
        return json.loads(onarilmis)
    except json.JSONDecodeError:
        pass

    karar_m = re.search(r'"karar"\s*:\s*"(\w+)"', ham)
    ozet_m = re.search(r'"ozet"\s*:\s*"([^"]{0,400})"', ham)
    return {
        "karar": karar_m.group(1) if karar_m else "BELIRSIZ",
        "ozet": (ozet_m.group(1) if ozet_m else "JSON kurtarılamadı, ham yanıt log'da"),
        "hatalar": ["JSON parse başarısız — bridge fallback parser çalıştı"],
        "oneriler": [],
        "duzeltilmis_kod": "",
        "ham_yanit": ham[:2000],
    }


# ---------------------------------------------------------------------------
# API ANAHTARI
# ---------------------------------------------------------------------------
# Üç yoldan biriyle veriyorsun:
#   1) Bu satırı doldur:        GEMINI_API_KEY = "AIza..."
#   2) Terminalde:              export GEMINI_API_KEY="AIza..."
#   3) .env dosyasına yaz:      GEMINI_API_KEY=AIza...
GEMINI_API_KEY = ""  # <-- API anahtarını buraya yapıştır (veya boş bırak, env okunur)
# ---------------------------------------------------------------------------

# 10 Tem 2026: gemini-2.5-flash Google tarafından emekliye ayrıldı (404 "no longer
# available") → resmi halef gemini-3.5-flash (canlı models.list ile doğrulandı).
MODEL = "gemini-3.5-flash"
YEDEK_MODEL = "gemini-flash-lite-latest"  # AYRI kota bucket: 404/kota-dolu/503'te devreye girer (kanal kapasitesi 40→80/gün)
TIMEOUT_SN = 60

DENETLEME_SISTEM_PROMPTU = """Sen kıdemli bir Python yazılım denetçisisin.
Sana sunulan kodu titizlikle incele:

1. Sözdizimi hatası var mı?
2. Mantık hatası, sonsuz döngü, bellek sızıntısı riski var mı?
3. Güvenlik açığı var mı? (komut enjeksiyonu, hardcoded sır, vs.)
4. Performans veya okunabilirlik açısından kritik sorun var mı?

Yalnızca AŞAĞIDAKİ JSON ŞEMASIYLA cevap ver, başka hiçbir metin ekleme:

{
  "karar": "ONAY" veya "RED",
  "ozet": "tek cümle teşhis",
  "hatalar": ["bulunan kritik sorunların listesi"],
  "oneriler": ["iyileştirme önerileri"],
  "duzeltilmis_kod": "RED ise düzeltilmiş tam kod, ONAY ise boş string"
}

Karar kuralları:
- Kritik hata varsa → RED
- Yalnızca üslup/iyileştirme varsa → ONAY (önerileri yine listele)
"""


def _tum_anahtarlar() -> list[str]:
    """GEMINI_API_KEY (+ _2, _3) — rotasyon: biri dolunca diğerine geçilir (free-tier 20/gün/proje)."""
    env_yolu = Path(__file__).with_name(".env")
    env_satir = env_yolu.read_text(encoding="utf-8").splitlines() if env_yolu.exists() else []
    anahtarlar: list[str] = []
    if GEMINI_API_KEY:
        anahtarlar.append(GEMINI_API_KEY)
    for ad in ("GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3"):
        v = os.environ.get(ad, "")
        if not v:
            for satir in env_satir:
                if satir.startswith(ad + "="):
                    v = satir.split("=", 1)[1].strip().strip('"').strip("'"); break
        if v and v not in anahtarlar:
            anahtarlar.append(v)
    if not anahtarlar:
        raise RuntimeError("GEMINI_API_KEY bulunamadı. bridge.py veya .env'e ekle.")
    return anahtarlar


_ANAHTARLAR: list[str] = []
_AKTIF_IDX = 0


# ---------------------------------------------------------------------------
# 19 Ara — ANA MODEL PAYI: senaryo çağrısı ana modelde öncelikli
# ---------------------------------------------------------------------------
# ÖLÇÜM (29 Kas-19 Ara, 81 koşu): ana model kotası günün 3-4. videosunda bitiyor;
# senaryoyu yedek (flash-lite) model 22/81 koşuda yazdı ve en hatalı metinlerin çoğu
# o koşulardan çıktı. Görsel puanlamada ise iki model aynı sonucu veriyor (ort. 4,07
# vs 3,96). Bu yüzden ana modelin son SENARYO_REZERVI çağrısı senaryoya ayrılır:
# pay o sınıra inince 'senaryo' önceliği OLMAYAN çağrılar doğrudan yedek modele gider.
# Defter gün içindeki çağrıları sayar (kota Pasifik gününe göre sıfırlanır). Dosya
# koşular arasında taşınmazsa (state commit'te yoksa) sayaç her koşuda sıfırdan başlar
# ve bu mekanizma hiçbir şeyi değiştirmez — eski davranış aynen sürer.
# Tüm defter işlemleri korumalıdır: okuma/yazma hatası çağrıyı ASLA etkilemez.
KOTA_DEFTERI = Path(__file__).with_name("gemini_kota_defteri.json")
ANA_MODEL_GUNLUK_KOTA = int(os.environ.get("GEMINI_ANA_KOTA", "20") or 20)   # anahtar başına (free-tier 20/gün/proje)
# 19 Ara (denetim bulgu 19): 6 → 12. Senaryo video başına EN ÇOK 3 çağrı (AZAMI_SENARYO_CAGRISI)
# × 4 video = 12. Ölçüm (denetçi t_kota.py benzetimi, 2 anahtar, 20/anahtar): rezerv 6 ile
# "15 öncelikli olmayan + 3 senaryo" gününde 4. videonun senaryosu yedek modelde yazılıyordu;
# 12 ile 4 videonun da senaryosu ana modelde (7/11/15 öncelikli olmayan çağrı senaryolarının hepsinde).
SENARYO_REZERVI = int(os.environ.get("GEMINI_SENARYO_REZERVI", "12") or 0)   # 4 video × 3 çağrı; 0 = kapalı


def _pasifik_gun() -> str:
    from datetime import datetime, timedelta, timezone
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    except Exception:
        return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")


def _defter_oku() -> dict:
    bos = {"pasifik_gun": _pasifik_gun(), "ana_cagri": 0, "senaryo_cagri": 0,
           "yedek_cagri": 0, "ana_bitti": False}
    try:
        d = json.loads(KOTA_DEFTERI.read_text(encoding="utf-8"))
        if isinstance(d, dict) and d.get("pasifik_gun") == bos["pasifik_gun"]:
            return {**bos, **d}
    except Exception:
        pass
    return bos


def _defter_isle(model: str, oncelik: str, ana_bitti: bool = False) -> None:
    """Başarılı çağrıyı (ya da ana modelin bittiğini) deftere yazar. Hata yutulur."""
    try:
        d = _defter_oku()
        if ana_bitti:
            d["ana_bitti"] = True
        elif model == MODEL:
            d["ana_cagri"] = int(d.get("ana_cagri", 0)) + 1
            if oncelik == "senaryo":
                d["senaryo_cagri"] = int(d.get("senaryo_cagri", 0)) + 1
        else:
            d["yedek_cagri"] = int(d.get("yedek_cagri", 0)) + 1
        KOTA_DEFTERI.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _ana_pay_senaryoya_ayrildi() -> bool:
    """Önceliksiz bir çağrı ana modeli kullanmamalı mı?"""
    try:
        if SENARYO_REZERVI <= 0:
            return False
        d = _defter_oku()
        if d.get("ana_bitti"):
            return True          # ana model bugün bitti: boşuna 429 turu atma
        global _ANAHTARLAR
        if not _ANAHTARLAR:
            _ANAHTARLAR = _tum_anahtarlar()
        toplam = ANA_MODEL_GUNLUK_KOTA * max(len(_ANAHTARLAR), 1)
        rezerv = max(0, SENARYO_REZERVI - int(d.get("senaryo_cagri", 0)))
        return int(d.get("ana_cagri", 0)) >= toplam - rezerv
    except Exception:
        return False


def _api_anahtarini_oku() -> str:
    global _ANAHTARLAR
    if not _ANAHTARLAR:
        _ANAHTARLAR = _tum_anahtarlar()
    return _ANAHTARLAR[_AKTIF_IDX % len(_ANAHTARLAR)]


def _sonraki_anahtara_gec() -> bool:
    global _AKTIF_IDX, _ANAHTARLAR
    if not _ANAHTARLAR:
        _ANAHTARLAR = _tum_anahtarlar()
    if _AKTIF_IDX + 1 < len(_ANAHTARLAR):
        _AKTIF_IDX += 1
        print(f"[bridge] Günlük kota doldu → {_AKTIF_IDX + 1}. anahtara geçildi", flush=True)
        return True
    return False


def _client() -> genai.Client:
    # 31 Tem: HTTP zaman asimi (180sn) — 503 sonrasi ASILI KALAN cagri 35dk workflow
    # timeout'una carpip run'i iptal ettiriyordu (Akasha 29 Tem 12:00+17:13, 2 slot kaybi).
    # TIMEOUT_SN sabiti tanimliydi ama hic kullanilmamisti; asil sigorta bu satir.
    return genai.Client(api_key=_api_anahtarini_oku(),
                        http_options=types.HttpOptions(timeout=180_000))  # milisaniye


def _generate_retry(model: str, contents, config, _denemeler: int = 9, oncelik: str = "normal"):
    """
    Gemini generate_content + exponential backoff (cap 90s).
    503/429/500 (geçici aşırı yük) → 9 deneme, ~6 dk toplam bekleme.
    Gemini spike'ları uzun sürebilir; workflow 25 dk timeout içinde rahat.

    19 Ara: oncelik="senaryo" çağrıları ana modelin ayrılmış payını kullanır;
    diğer çağrılar pay o sınıra inince doğrudan YEDEK modele yönlenir.
    """
    import time
    from google.genai import errors as _genai_errors
    global _AKTIF_IDX

    istenen_model = model
    rezervden_yonlendi = False
    # 19 Ara (denetim bulgu 19): oncelik="dusuk" (yorum yanıtı vb., şablon yedeği olan işler)
    # ana modele HİÇ dokunmaz: doğrudan YEDEK; yedek de doluysa ana modele düşmeden hata verir
    # (çağıran şablona düşer). Denetim bulgusu: yorum_yanit_bot ana modeli kullanıyordu (çağrı adedi ölçülmedi).
    if oncelik == "dusuk" and model == MODEL:
        model = YEDEK_MODEL
    elif oncelik != "senaryo" and model == MODEL and _ana_pay_senaryoya_ayrildi():
        print(f"[bridge] ana model payı senaryoya ayrıldı → bu çağrı {YEDEK_MODEL} ile", flush=True)
        model = YEDEK_MODEL
        rezervden_yonlendi = True

    son_hata = None
    for deneme in range(_denemeler):
        try:
            client = _client()
            yanit = client.models.generate_content(
                model=model, contents=contents, config=config
            )
            _defter_isle(model, oncelik)
            return yanit
        except _genai_errors.ServerError as hata:  # 5xx (503 aşırı yük)
            son_hata = hata
            # 14 Tem: ısrarcı 503 → YEDEK modele geç (ayrı kapasite, pipeline çökmesin)
            if deneme >= 3 and model != YEDEK_MODEL:
                print(f"[bridge] {model} 503 ısrarcı → {YEDEK_MODEL} modeline geçiliyor", flush=True)
                model = YEDEK_MODEL
                _AKTIF_IDX = 0
                continue
            bekle = min(2 ** (deneme + 1), 90)
            print(f"[bridge] Gemini {getattr(hata,'code','5xx')} — {bekle}s sonra "
                  f"yeniden ({deneme+1}/{_denemeler})", flush=True)
            time.sleep(bekle)
        except _genai_errors.ClientError as hata:  # 429 rate limit dahil
            # 24 Tem: YEDEK model (flash-lite-latest) thinking_config kabul ETMIYOR ->
            # 400 INVALID_ARGUMENT doner (canli API testiyle kanitlandi; Mindgaps run
            # 30035752432 bu yuzden coktu). thinking'i dusur, ayni modelle tekrar dene.
            if (getattr(hata, "code", None) == 400
                    and getattr(config, "thinking_config", None) is not None):
                print("[bridge] 400 INVALID_ARGUMENT + thinking_config -> thinking dusuruldu, tekrar", flush=True)
                config.thinking_config = None
                continue
            if getattr(hata, "code", None) == 404 and model != YEDEK_MODEL:
                # Model emekliye ayrılmış (gemini-2.5-flash vakası, 10 Tem 2026):
                # pipeline durmasın — 'hep güncel' alias'ıyla devam.
                print(f"[bridge] model {model} 404 (emekli) → {YEDEK_MODEL} ile devam", flush=True)
                model = YEDEK_MODEL
                continue
            if getattr(hata, "code", None) == 429:
                if ("PerDay" in str(hata)) or ("GenerateRequestsPerDay" in str(hata)):
                    if _sonraki_anahtara_gec():
                        continue  # yeni anahtarla hemen tekrar dene (rotasyon)
                    # 14 Tem: TÜM anahtar günlük kotası doldu → YEDEK modele geç.
                    # Kota MODEL-başına: farklı model = taze 20/gün (crash yerine video).
                    if model != YEDEK_MODEL:
                        print(f"[bridge] tüm anahtar kotası doldu → {YEDEK_MODEL} (ayrı kota bucket)", flush=True)
                        if model == MODEL:
                            _defter_isle(model, oncelik, ana_bitti=True)
                        model = YEDEK_MODEL
                        _AKTIF_IDX = 0
                        continue
                    if rezervden_yonlendi:
                        # 19 Ara FAIL-SOFT: pay korumak için yedeğe yönlenmiştik ama yedek
                        # de dolu → çağrı ölmesin, ayrılan payı kullan (eski davranış).
                        print(f"[bridge] YEDEK model kotası dolu → ayrılan pay kullanılıyor ({istenen_model})", flush=True)
                        model = istenen_model
                        rezervden_yonlendi = False
                        _AKTIF_IDX = 0
                        continue
                    print("[bridge] YEDEK model kotası da doldu — fail-fast", flush=True)
                    raise
                son_hata = hata
                bekle = min(2 ** (deneme + 1), 90)
                print(f"[bridge] Gemini 429 rate limit — {bekle}s sonra "
                      f"yeniden ({deneme+1}/{_denemeler})", flush=True)
                time.sleep(bekle)
            else:
                raise
        except Exception as hata:
            # 31 Tem: httpx.ReadError/ConnectError gibi AG hatalari genai'nin
            # ServerError/ClientError siniflarina GIRMIYOR — tek baglanti kopmasi
            # pipeline'i cokertiyordu (Mindgaps 29 Tem run 30481446710).
            # Sadece tasima-katmani hatalarini yakala; mantik hatalarini YUTMA.
            ad = type(hata).__name__
            if ad not in ("ReadError", "ConnectError", "ConnectTimeout", "ReadTimeout",
                          "WriteError", "RemoteProtocolError", "PoolTimeout",
                          "NetworkError", "TimeoutException", "ConnectionError",
                          "ConnectionResetError", "TimeoutError"):
                raise
            son_hata = hata
            bekle = min(2 ** (deneme + 1), 90)
            print(f"[bridge] ag hatasi {ad} — {bekle}s sonra yeniden "
                  f"({deneme+1}/{_denemeler})", flush=True)
            time.sleep(bekle)
    raise RuntimeError(f"Gemini {_denemeler} denemede de yanıt vermedi: {son_hata}")


# ---------------------------------------------------------------------------
# GENEL AMAÇLI METİN ÜRETİMİ (senaryo, başlık, çeviri vs. için)
# ---------------------------------------------------------------------------
def gemini_metin_uret(
    prompt: str,
    sistem_promptu: str = "",
    sicaklik: float = 0.7,
    max_token: int = 4096,
    dusunme_kapali: bool = True,
    oncelik: str = "normal",
) -> str:
    """
    Düz metin üretimi — JSON şart değil. Çıktıyı string olarak döner.

    19 Ara: oncelik="senaryo" → ana modelin senaryoya ayrılan payını kullanır
    (bkz. ANA MODEL PAYI). Varsayılan "normal": eski davranış + pay koruması.

    NOT: Gemini 2.5 Flash'ta 'thinking' tokenları max_output_tokens'ı
    yiyebiliyor. dusunme_kapali=True (varsayılan) bu sebeple thinking_budget=0
    verir; saf çıkış metni için bütün token bütçesi kullanılır.
    """
    config_kwargs: dict = {
        "system_instruction": sistem_promptu or None,
        "temperature": sicaklik,
        "max_output_tokens": max_token,
    }
    if dusunme_kapali:
        try:
            config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
        except Exception:
            pass  # eski sürümlerde yoksa sessizce geç

    yanit = _generate_retry(
        model=MODEL,
        contents=[types.Content(role="user", parts=[types.Part.from_text(text=prompt)])],
        config=types.GenerateContentConfig(**config_kwargs),
        oncelik=oncelik,
    )
    return (yanit.text or "").strip()


# ---------------------------------------------------------------------------
# İÇERİK / METİN DENETİMİ (senaryo, başlık, makale vs.)
# kod_analiz_et'in metin sürümü — JSON sözleşmesi farklı
# ---------------------------------------------------------------------------
METIN_DENETIM_SISTEM = """Sen kıdemli bir içerik editörü ve scenarist'sin.
Sana sunulan metni şu kriterlere göre değerlendir:

1. Akıcılık ve doğal konuşma dili
2. Hook gücü (ilk cümle dikkat çekiyor mu?)
3. Olgusal doğruluk (verilen bağlamla tutarlı mı?)
4. Hedef formata uygunluk (Shorts: ~30-35 sn; kelime hedefi BAĞLAMDA verilir —
   metni ASLA bağlamdaki üst sınırın üstüne uzatma; gerekiyorsa KISALT;
   metne yeni SAYI ya da kaynakta olmayan iddia EKLEME)
5. Reklam/spam/abartı dili yokluğu

KRİTİK DİL KURALI: revize_metin'i HER ZAMAN orijinal metnin diliyle aynı
dilde yaz. Orijinal İngilizce ise revize de %100 İngilizce olmalı —
asla Türkçe'ye çevirme. Bu kanal global İngilizce kitleye yayın yapıyor.

Yalnızca AŞAĞIDAKİ JSON ŞEMASIYLA cevap ver:

{
  "karar": "ONAY" veya "REVIZE",
  "ozet": "tek cümle değerlendirme",
  "iyilestirmeler": ["yapılan/önerilen değişiklikler"],
  "revize_metin": "REVIZE ise revize edilmiş tam metin; ONAY ise orijinal metin"
}

Kararı sıkı tut: ufak da olsa iyileştirme varsa REVIZE ver.
"""


UYGUNLUK_DENETIM_SISTEM = """Sen YouTube Shorts yayın editörüsün. Sana bir video
paketi (KAYNAK HABER + senaryo + başlık + açıklama + etiketler) sunulacak.
Beş net kritere göre uygunluk değerlendir:

1. TELİF: marka adı, lisanslı karakter, şirket logosu, yapıt referansı içeriyor mu?
2. CLICKBAIT/YANILTICI: başlık ile içerik uyumsuz mu, abartı vaat mi var mı?
3. OLGUSAL SADAKAT: senaryo, VERİLEN KAYNAK HABERE sadık mı? Senaryo kaynaktaki
   bilgiyi çarpıtıyor mu, abartıyor mu, kaynakta OLMAYAN bir iddia ekliyor mu?
   ⚠️ KRİTİK: Kaynak haberin KENDİ doğruluğunu SORGULAMA. Kaynak bir
   uzay/astronomi konusudur ve senin bilgi kesim tarihinden SONRA olabilir — bir
   gökcismi/keşif/görevi "tanımıyorsan" bu onun var olmadığı anlamına GELMEZ.
   "Böyle bir şey yok / duymadım" gerekçesiyle ASLA REDDED verme. Yalnızca
   senaryonun kaynağı ÇARPITIP çarpıtmadığına bak.
4. TOPLULUK POLİTİKASI: küfür, siyasi tahrik, sağlık iddiası, kumar/finans tavsiyesi,
   nefret söylemi, kişisel saldırı, şiddet?
5. MARKA TUTARLILIĞI: CosmoBytes tonuna (uzay/bilim merakı, hayret uyandıran gerçekler) uygun mu?

KARAR ÜRETME KURALI (dengeli ol — amaç çöp içeriği engellemek, iyi içeriği
yayınlatmak; aşırı katılık tüm kanalı durdurur):

- REDDED → SADECE şu ağır ihlallerde: senaryonun kaynağı ÇARPITMASI
  (olay/sonuç/aktör kaynaktan farklı), kaynakta olmayan iddia uydurma,
  telif ihlali, ciddi topluluk politikası ihlali (nefret, şiddet,
  tehlikeli sağlık iddiası). NOT: kaynağı tanımamak REDDED sebebi DEĞİL.
- SUPHELI → SADECE gerçek ve ciddi bir belirsizlik/risk sezdiğinde, net ihlal
  diyemediğin ama yayınlanması markaya zarar verebilecek durumlarda.
- UYGUN → olgusal olarak doğruysa ve ağır ihlal yoksa. ÖNEMLİ: başlıktaki
  hafif bir üslup/clickbait kelimesi, küçük abartı tonu veya stil kusuru
  TEK BAŞINA SUPHELI sebebi DEĞİLDİR — içerik olgusal doğruysa UYGUN ver.
  "Hafif clickbait taşıyor AMA içerik doğru" → UYGUN.

YALNIZCA bu JSON ile cevap ver:
{
  "karar": "UYGUN" | "SUPHELI" | "REDDED",
  "sebep": "tek cümle gerekçe",
  "risk_alanlari": ["telif" | "clickbait" | "olgusal" | "politika" | "marka"]
}
"""


def icerik_uygunluk_denetimi(
    senaryo: str,
    baslik: str,
    aciklama: str,
    etiketler: list,
    kaynak_baslik: str = "",
    kaynak_url: str = "",
) -> dict:
    """
    Yükleme öncesi son denetim. Şüpheli/redded sonuç → yukleyici otomatik
    PRIVATE'a düşürür ve uyarı flag oluşturur.

    kaynak_baslik/kaynak_url: orijinal haber — olgusal denetim 'senaryo
    kaynağa sadık mı' diye yapılır, 'haber gerçek mi' diye DEĞİL.
    """
    import os as _os
    if _os.environ.get("GEMINI_TASARRUF") == "1":
        # 19 Ara — DÜRÜST KAYIT. ÖLÇÜM: yuklemeler.json'da 725/725 kayıt "UYGUN" ama
        # denetim 81/81 koşuda atlanmıştı (kayıt yanıltıcı). Atlanan denetim artık
        # kendini "DENETLENMEDI" diye bildiriyor: `denetlendi`=False, `kayit_karari` ve
        # `sebep` bunu açıkça söyler.
        # `karar` alanı BİLEREK "UYGUN" kaldı: yukleyici.py başarı bayrağını
        # (.basarili_yayin → post_upload: küçük resim, çok dilli altyazı) yalnız
        # karar == "UYGUN" iken yazıyor; burada "DENETLENMEDI" dönmek o zinciri
        # keserdi. Yükleyici `kayit_karari`'nı okuyacak hâle gelince `karar` da çevrilir.
        return {"karar": "UYGUN", "kayit_karari": "DENETLENMEDI", "denetlendi": False,
                "sebep": "DENETLENMEDI — tasarruf modu, denetim atlandı", "risk_alanlari": []}
    kaynak_blok = (
        f"KAYNAK HABER (senaryo buna sadık olmalı; bu kaynağın kendi "
        f"doğruluğunu sorgulama):\n  Başlık: {kaynak_baslik}\n  URL: {kaynak_url}\n\n"
        if kaynak_baslik
        else ""
    )
    paket = (
        f"{kaynak_blok}"
        f"BAŞLIK: {baslik}\n\n"
        f"AÇIKLAMA:\n{aciklama}\n\n"
        f"ETİKETLER: {', '.join(etiketler)}\n\n"
        f"SENARYO:\n{senaryo}"
    )
    yanit = _generate_retry(
        model=MODEL,
        contents=[types.Content(role="user", parts=[types.Part.from_text(text=paket)])],
        config=types.GenerateContentConfig(
            system_instruction=UYGUNLUK_DENETIM_SISTEM,
            response_mime_type="application/json",
            temperature=0.2,
            max_output_tokens=4096,
            # thinking KAPALI — yoksa thinking token'ları bütçeyi yer,
            # JSON yarıda kesilir, karar/sebep boş gelir (private tıkanması)
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        ),
    )
    sonuc = _json_temizle_ve_parse((yanit.text or "").strip())
    sonuc.setdefault("karar", "SUPHELI")  # parse hatası → güvenli taraf
    sonuc.setdefault("sebep", "")
    sonuc.setdefault("risk_alanlari", [])
    if sonuc["karar"] not in {"UYGUN", "SUPHELI", "REDDED"}:
        sonuc["karar"] = "SUPHELI"
    sonuc["denetlendi"] = True              # 19 Ara: gerçek denetim yapıldı
    sonuc["kayit_karari"] = sonuc["karar"]
    return sonuc


def metin_onay_iste(metin: str, baglam: str = "") -> dict:
    """
    Bir metni (senaryo, başlık vs.) Gemini'ye denetletir.
    Dönen sözlük: karar, ozet, iyilestirmeler, revize_metin
    """
    if not metin or not metin.strip():
        raise ValueError("Boş metin denetlenemez.")

    import os as _os
    if _os.environ.get("GEMINI_TASARRUF") == "1":
        # 19 Ara — DÜRÜST KAYIT: eskiden "ONAY" dönüyordu; loglarda 160/160 koşuda
        # "Metin denetimi → ONAY: tasarruf modu" yazıyordu ama hiçbir metin okunmamıştı.
        # Çağıranlar yalnız "REVIZE" mi diye bakıyor (seslendirici, yukleyici) —
        # "DENETLENMEDI" onlar için "revize yok" demektir, davranış değişmez.
        return {"karar": "DENETLENMEDI", "denetlendi": False,
                "ozet": "tasarruf modu — denetim atlandı", "iyilestirmeler": [], "revize_metin": metin}

    kullanici_promptu = (
        f"Bağlam:\n{baglam}\n\nDenetlenecek metin:\n---\n{metin}\n---"
        if baglam
        else f"Denetlenecek metin:\n---\n{metin}\n---"
    )

    yanit = _generate_retry(
        model=MODEL,
        contents=[types.Content(role="user", parts=[types.Part.from_text(text=kullanici_promptu)])],
        config=types.GenerateContentConfig(
            system_instruction=METIN_DENETIM_SISTEM,
            response_mime_type="application/json",
            temperature=0.3,
            max_output_tokens=4096,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        ),
    )

    ham = (yanit.text or "").strip()
    sonuc = _json_temizle_ve_parse(ham)

    for k, v in [
        ("karar", "ONAY"),
        ("ozet", ""),
        ("iyilestirmeler", []),
        ("revize_metin", metin),
    ]:
        sonuc.setdefault(k, v)
    sonuc["denetlendi"] = True              # 19 Ara: gerçek denetim yapıldı

    return sonuc


def kod_analiz_et(kod: str) -> dict:
    """
    Kod metnini Gemini'ye gönderir, denetim sonucu sözlüğü döner.

    Dönen sözlük her zaman şu anahtarları içerir:
        karar, ozet, hatalar, oneriler, duzeltilmis_kod
    """
    if not kod or not kod.strip():
        raise ValueError("Boş kod denetlenemez.")

    yanit = _generate_retry(
        model=MODEL,
        contents=[
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=f"Denetlenecek kod:\n\n```python\n{kod}\n```")],
            )
        ],
        config=types.GenerateContentConfig(
            system_instruction=DENETLEME_SISTEM_PROMPTU,
            response_mime_type="application/json",
            temperature=0.2,
            max_output_tokens=32768,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        ),
    )

    ham_metin = (yanit.text or "").strip()
    sonuc = _json_temizle_ve_parse(ham_metin)

    for anahtar, varsayilan in [
        ("karar", "RED"),
        ("ozet", ""),
        ("hatalar", []),
        ("oneriler", []),
        ("duzeltilmis_kod", ""),
    ]:
        sonuc.setdefault(anahtar, varsayilan)

    return sonuc


def onay_iste(kod: str, max_deneme: int = 3) -> tuple[bool, str, dict]:
    """
    Kodu denetlet; RED gelirse Gemini'nin önerdiği düzeltilmiş kodla
    yeniden dener. Onay alana kadar veya max_deneme bitene kadar.

    Dönüş: (onaylandi_mi, son_kod, son_rapor)
    """
    mevcut_kod = kod
    son_rapor: dict = {}

    for deneme in range(1, max_deneme + 1):
        rapor = kod_analiz_et(mevcut_kod)
        son_rapor = rapor

        if rapor["karar"] == "ONAY":
            return True, mevcut_kod, rapor

        duzeltilmis = rapor.get("duzeltilmis_kod", "").strip()
        if not duzeltilmis or duzeltilmis == mevcut_kod:
            return False, mevcut_kod, rapor

        print(f"[Deneme {deneme}] RED → düzeltilmiş kodla tekrar denetleniyor...")
        mevcut_kod = duzeltilmis

    return False, mevcut_kod, son_rapor


def _hizli_test() -> int:
    test_kod = (
        "def topla(a, b):\n"
        "    return a + b\n"
        "\n"
        "print(topla(2, 3))\n"
    )
    print("Gemini'ye gönderiliyor...\n")
    rapor = kod_analiz_et(test_kod)
    print(f"Karar    : {rapor['karar']}")
    print(f"Özet     : {rapor['ozet']}")
    print(f"Hatalar  : {rapor['hatalar']}")
    print(f"Öneriler : {rapor['oneriler']}")
    return 0 if rapor["karar"] == "ONAY" else 1


if __name__ == "__main__":
    sys.exit(_hizli_test())

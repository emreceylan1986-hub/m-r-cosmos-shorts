#!/usr/bin/env bash
# State commit v2 — atomic + rebase-first + JSON-aware merge fallback.
# 1) Runner verisini /tmp'ye yedekle.
# 2) git fetch + rebase (local commit varsa korur).
# 3) JSON merge — runner + remote union (her run birleşik state).
# 4) Push 5 kez dene. Her push fail'inde fetch+reset+merge+retry.
#
# 19 Ara (denetim): TÜM durum dosyaları TEK commit'te.
#   NE: main.yml'deki ikinci "state-ek" commit'i buraya taşındı (kullanilan_klipler,
#       muzik_gecmisi, hook_ret, senaryo_durum, gemini_kota_defteri, viral_patterns,
#       retention_feedback); haber_gecmisi.json artık 'ozneler' ve bilinmeyen anahtarları
#       KORUYOR; `git add` dosyaları tek tek ve VARSA ekliyor; yedekler koşuya özel
#       dizinde (eski /tmp/_runner_*.json artığı yeni koşuya karışmasın).
#   NEDEN (ölçüm, yerel çıplak depo):
#     - haber_gecmisi {"islenen_url": …} diye yeniden yazılıyordu → 'ozneler' her koşuda
#       siliniyor, ek commit geri koyuyordu; ek push reddedilince TÜM 'ozneler' geçmişi
#       kalıcı gidiyordu (denet t08: A,B,C → []), eski kopyadan koşan koşuda önceki
#       koşunun öznesi kayboluyordu.
#     - 6 dosyadan biri repoda yokken `git add a b c …` 128 ile TÜMDEN başarısız olup
#       `|| true` ile yutuluyordu → "State değişmedi", yuklemeler.json push edilmiyordu.
#     - koşu başına iki commit + iki push yarışı.
#   Push yarışı (non-fast-forward) yeniden deneme mantığı AYNEN korunuyor (5 deneme:
#   fetch + reset + JSON birleştirme + yeniden commit).

set -u

git config user.name  "M-R Otonom Bot"
git config user.email "actions@github.com"

# Koşuya özel yedek dizini (fail-soft: mktemp olmazsa eski /tmp yolu)
YEDEK="$(mktemp -d "${RUNNER_TEMP:-/tmp}/state_yedek.XXXXXX" 2>/dev/null || true)"
if [ -z "$YEDEK" ] || [ ! -d "$YEDEK" ]; then
  YEDEK="/tmp/_state_yedek_$$"; mkdir -p "$YEDEK"
fi
export STATE_YEDEK="$YEDEK"

cp -f yuklemeler.json      "$YEDEK/yk.json"  2>/dev/null || echo "[]" > "$YEDEK/yk.json"
cp -f haber_gecmisi.json   "$YEDEK/hg.json"  2>/dev/null || echo '{"islenen_url":[]}' > "$YEDEK/hg.json"
cp -f haberler.json        "$YEDEK/h.json"   2>/dev/null || true
cp -f ypp_status.json      "$YEDEK/ypp.json"  2>/dev/null || true
cp -f kota_state.json      "$YEDEK/kota.json" 2>/dev/null || true
cp -f manuel_konular.json  "$YEDEK/mk.json"   2>/dev/null || true
cp -f comment_replies.json "$YEDEK/cr.json" 2>/dev/null || echo '{"replied": {}, "last_run": null}' > "$YEDEK/cr.json"

# 19 Ara (denetim): ek durum dosyaları.
#  - liste dosyaları (klip/müzik/hook-ret): her zaman yedeklenir, aşağıda kimliğe göre
#    uzak ∪ koşucu birleştirilir.
#  - "koşucu kazanır" dosyaları: yalnız bu koşuda DEĞİŞTİYSE (ya da repoda hiç yoksa)
#    yedeklenir; değişmemiş eski kopya origin'deki daha yeni sürümün üstüne yazılmasın.
mkdir -p "$YEDEK/ek"
for f in kullanilan_klipler.json muzik_gecmisi.json hook_ret.json; do
  if [ -f "$f" ]; then cp -f "$f" "$YEDEK/ek/$f"; fi
done
for f in senaryo_durum.json gemini_kota_defteri.json viral_patterns.json retention_feedback.json; do
  [ -f "$f" ] || continue
  if git ls-files --error-unmatch -- "$f" >/dev/null 2>&1 && git diff --quiet HEAD -- "$f" 2>/dev/null; then
    continue   # izleniyor ve bu koşuda değişmedi
  fi
  cp -f "$f" "$YEDEK/ek/$f"
done

# Commit'e girecek dosyalar — tek tek, VARSA eklenir (bkz. durum_ekle).
DURUM_DOSYALARI="yuklemeler.json haberler.json haber_gecmisi.json ypp_status.json kota_state.json comment_replies.json kullanilan_klipler.json muzik_gecmisi.json hook_ret.json senaryo_durum.json gemini_kota_defteri.json viral_patterns.json retention_feedback.json"

durum_ekle() {
  # 19 Ara (denetim): eski `git add a b c … || true` listedeki TEK eksik dosyada hepsini
  # düşürüyordu (pathspec hatası 128, yutuluyordu). Artık dosya başına, varsa.
  local f
  for f in $DURUM_DOSYALARI; do
    if [ -f "$f" ]; then
      git add -- "$f" 2>/dev/null || echo "  uyarı: $f eklenemedi (atlandı)"
    fi
  done
}

merge_jsonlar() {
  python3 << 'MERGE_PY'
import json, os, shutil
Y = os.environ.get("STATE_YEDEK", "/tmp")
def read(p, default):
    try: return json.load(open(p))
    except Exception: return default

runner_yk = read(f"{Y}/yk.json", [])
uzak_yk = read("yuklemeler.json", [])
goren = set(); birlesik = []
for k in uzak_yk + runner_yk:
    vid = k.get("video_id")
    if vid and vid not in goren:
        goren.add(vid); birlesik.append(k)
open("yuklemeler.json","w").write(json.dumps(birlesik, ensure_ascii=False, indent=2))
print(f"  yuklemeler merge: runner {len(runner_yk)} + uzak {len(uzak_yk)} → {len(birlesik)}")

# 19 Ara (denetim): haber_gecmisi artık {"islenen_url": …} diye YENİDEN YAZILMIYOR.
# 'islenen_url' eskisi gibi uzak ∪ koşucu; 'ozneler' (özne + tarih + kalıp; konu soğuması)
# kimlik ozne|tarih ile uzak ∪ koşucu, tarihe göre sıralı, son 1000; diğer (bilinmeyen)
# anahtarlar korunur (koşucu kazanır). Birleştirme patlarsa eski biçime düşülür.
runner_hg = read(f"{Y}/hg.json", {"islenen_url":[]})
uzak_hg = read("haber_gecmisi.json", {"islenen_url":[]})
if not isinstance(runner_hg, dict): runner_hg = {"islenen_url": []}
if not isinstance(uzak_hg, dict): uzak_hg = {"islenen_url": []}
goren = set(); birlesik = []
for u in (uzak_hg.get("islenen_url") or []) + (runner_hg.get("islenen_url") or []):
    if u and u not in goren:
        goren.add(u); birlesik.append(u)
govde = {"islenen_url": birlesik}
try:
    for kaynak in (uzak_hg, runner_hg):
        for a, d in kaynak.items():
            if a not in ("islenen_url", "ozneler"):
                govde[a] = d
    sozluk = {}
    for o in (uzak_hg.get("ozneler") or []) + (runner_hg.get("ozneler") or []):
        if not isinstance(o, dict):
            continue
        kid = f"{o.get('ozne','')}|{o.get('tarih','')}".strip("|")
        if kid:
            sozluk[kid] = o
    ozneler = sorted(sozluk.values(), key=lambda o: str(o.get("tarih", "")))[-1000:]
    if ozneler:
        govde["ozneler"] = ozneler
except Exception as h:
    govde = {"islenen_url": birlesik}
    print(f"  haber_gecmisi: ek anahtarlar korunamadı ({h}) — eski biçim")
open("haber_gecmisi.json","w").write(json.dumps(govde, ensure_ascii=False, indent=2))
print(f"  haber_gecmisi merge → {len(birlesik)} URL, {len(govde.get('ozneler', []))} özne kaydı")

if os.path.exists(f"{Y}/h.json"):
    shutil.copy(f"{Y}/h.json", "haberler.json")
    print("  haberler runner versiyonu kullanıldı")
for _tmp, _hedef in [(f"{Y}/ypp.json","ypp_status.json"),
                     (f"{Y}/kota.json","kota_state.json"),
                     (f"{Y}/mk.json","manuel_konular.json")]:
    if os.path.exists(_tmp):
        shutil.copy(_tmp, _hedef); print(f"  {_hedef} runner versiyonu")

# 18 Tem FIX: comment_replies.json HİÇ commit edilmiyordu (13 gün donuk kalmıştı) ->
# her run taze checkout'ta "replied" boş/eski bulunuyor -> yorum botu AYNI yoruma
# tekrar tekrar cevap yazıyordu. Artık runner+remote "replied" dict UNION merge.
runner_cr = read(f"{Y}/cr.json", {"replied": {}, "last_run": None})
uzak_cr = read("comment_replies.json", {"replied": {}, "last_run": None})
birlesik_replied = dict(uzak_cr.get("replied", {}))
birlesik_replied.update(runner_cr.get("replied", {}))  # runner (en taze) kazanir
son_run = runner_cr.get("last_run") or uzak_cr.get("last_run")
open("comment_replies.json","w").write(json.dumps(
    {"replied": birlesik_replied, "last_run": son_run,
     "last_replied_count": runner_cr.get("last_replied_count", 0)},
    ensure_ascii=False, indent=2))
print(f"  comment_replies merge: runner {len(runner_cr.get('replied',{}))} + uzak {len(uzak_cr.get('replied',{}))} -> {len(birlesik_replied)}")

# 19 Ara (denetim): EK DURUM DOSYALARI (main.yml "state-ek" adımından taşındı; mantık aynı).
#   kullanilan_klipler.json  montaj: videolar arası klip tekrar hafızası
#   muzik_gecmisi.json       montaj: müzik tekrar yasağı
#   hook_ret.json            yayın: günlük hook-ret sayacı (commit edilmezse "günde en çok
#                            2 ret" tavanı çalışmaz)
#   senaryo_durum.json, gemini_kota_defteri.json   senaryo: iskelet dönüşümü + kota defteri
#   viral_patterns.json, retention_feedback.json   konu: öğrenme dosyaları
# Her dosya kendi try/except'inde: biri bozuksa diğerleri ve asıl durum ETKİLENMEZ.
EK = os.path.join(Y, "ek")
def _oku(yol):
    try:
        with open(yol, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None
def _liste(v, anahtar):
    if isinstance(v, dict):
        v = v.get(anahtar, [])
    return [k for k in (v or []) if isinstance(k, dict)]
def _birlestir(ad, anahtar, kimlik, zaman, azami):
    """repodaki + koşucudaki kayıtları kimliğe göre birleştirir (aynı kimlikte koşucu
    kazanır), zamana göre sıralar, son `azami` kaydı tutar. Dosya biçimi (düz liste /
    {anahtar: liste}) koşucunun yazdığı gibi korunur."""
    kosucu = _oku(os.path.join(EK, ad))
    if kosucu is None:
        return
    uzak = _oku(ad)
    sozluk = {}
    for k in _liste(uzak, anahtar) + _liste(kosucu, anahtar):
        kid = kimlik(k)
        if kid:
            sozluk[kid] = k
    kayitlar = sorted(sozluk.values(), key=lambda k: str(k.get(zaman, "")))[-azami:]
    if isinstance(kosucu, dict):
        g = dict(kosucu); g[anahtar] = kayitlar
    else:
        g = kayitlar
    with open(ad, "w", encoding="utf-8") as f:
        f.write(json.dumps(g, ensure_ascii=False, indent=1) + "\n")
    print(f"  {ad}: repo {len(_liste(uzak, anahtar))} + koşucu {len(_liste(kosucu, anahtar))} → {len(kayitlar)}")
for ad, anahtar, kimlik, zaman, azami in [
    ("kullanilan_klipler.json", "klipler", lambda k: f"{k.get('id','')}|{k.get('t','')}".strip("|"), "t", 200),
    ("muzik_gecmisi.json", "parcalar", lambda k: f"{k.get('id','')}|{k.get('t','')}".strip("|"), "t", 60),
    ("hook_ret.json", "retler", lambda k: f"{k.get('t','')}|{k.get('kaynak_dosya','')}".strip("|"), "t", 60),
]:
    try:
        _birlestir(ad, anahtar, kimlik, zaman, azami)
    except Exception as h:
        print(f"  {ad}: birleştirilemedi ({h}) — atlandı")
for ad in ("senaryo_durum.json", "gemini_kota_defteri.json", "viral_patterns.json", "retention_feedback.json"):
    try:
        kaynak = os.path.join(EK, ad)
        if os.path.exists(kaynak) and _oku(kaynak) is not None:   # bozuk JSON commit edilmez
            shutil.copy(kaynak, ad); print(f"  {ad}: koşucu sürümü")
    except Exception as h:
        print(f"  {ad}: kopyalanamadı ({h}) — atlandı")
MERGE_PY
}

# Güncel main + TEMİZ başla — stash/rebase çakışması yok (JSON'lar /tmp'den union merge)
git fetch origin main 2>&1 | tail -1
git reset --hard origin/main 2>&1 | tail -1

# JSON merge — runner + remote union (v1'de bu sadece push reddinde yapılırdı,
# şimdi her zaman → orphan video kaybını kökten önler)
merge_jsonlar

durum_ekle
if git diff --cached --quiet; then
  echo "State değişmedi, commit yok."
  exit 0
fi

git commit -m "state: $(date -u +'%Y-%m-%dT%H:%MZ') run #${GITHUB_RUN_NUMBER:-?}" || true

for deneme in 1 2 3 4 5; do
  if git push 2>&1; then
    echo "✓ State push OK (deneme $deneme)"
    exit 0
  fi

  echo "Push reddedildi (deneme $deneme/5) — fetch + JSON merge + retry..."
  git rebase --abort 2>/dev/null || true
  git merge --abort 2>/dev/null || true
  git fetch origin main 2>&1 | tail -1
  git reset --hard origin/main 2>&1 | tail -1
  merge_jsonlar
  durum_ekle
  if git diff --cached --quiet; then
    echo "Merge sonrası değişiklik yok, push'a gerek yok."
    exit 0
  fi
  git commit -m "state: $(date -u +'%Y-%m-%dT%H:%MZ') run #${GITHUB_RUN_NUMBER:-?} [json-merged]" || true
  sleep 2
done

echo "✗ State push 5 denemede başarısız — bir sonraki run telafi eder."
exit 1

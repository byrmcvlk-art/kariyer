#!/usr/bin/env python3
"""Kariyer Kapısı ilanlarını toplayıp data.json dosyasını günceller.

1. RSS'ten güncel ilan listesini alır.
2. Her ilan için Kariyer Kapısı'nın kendi API'sinden ilan bilgisini ve
   pozisyonları (eğitim şartı dahil) çeker.
3. Sonucu data.json'a yazar. index.html bu dosyayı okuyarak ilanları gösterir.

Sadece standart kütüphane kullanır.

Ortam değişkeni (opsiyonel):
  FEED_URL  varsayılan: https://kariyerkapisi.gov.tr/RSS
"""
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

FEED_URL = os.environ.get("FEED_URL", "").strip() or "https://kariyerkapisi.gov.tr/RSS"
API_BASE = "https://api.kariyerkapisi.gov.tr/api"
PREVIEW_URL = API_BASE + "/ilan/GetIlanPreviewPublic"
ALT_URL = API_BASE + "/altilan/GetAltIlanInfoByIlanIdPublic"
DATA_FILE = Path(__file__).with_name("data.json")
MAX_DETAIL_PER_RUN = 60      # tek çalışmada en fazla bu kadar ilanın ayrıntısı çekilir
PAUSE_SECONDS = 0.4          # istekler arası nezaket beklemesi
UA = "Mozilla/5.0 (ilan-takip; +github-actions)"


# ---------------------------------------------------------------- yardımcılar
def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_pub(text: str):
    try:
        return parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None


def tr_lower(text: str) -> str:
    """Türkçe harfleri doğru küçültür (İ -> i, I -> ı). Uzunluğu korur."""
    return text.replace("İ", "i").replace("I", "ı").lower()


def post_json(url: str, payload: dict):
    """JSON POST atar, çözülmüş yanıtı döndürür. Hata olursa istisna fırlatır."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://kariyerkapisi.gov.tr",
            "Referer": "https://kariyerkapisi.gov.tr/",
            "User-Agent": UA,
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


# ------------------------------------------------------------------ RSS
def fetch_items():
    req = urllib.request.Request(FEED_URL, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        root = ET.fromstring(resp.read())
    items = []
    for item in root.iter("item"):
        guid = (item.findtext("guid") or item.findtext("link") or "").strip()
        if not guid:
            continue
        items.append(
            {
                "guid": guid,
                "title": (item.findtext("title") or "").strip(),
                "link": (item.findtext("link") or guid).strip(),
                "category": (item.findtext("category") or "").strip(),
                "pubDate": (item.findtext("pubDate") or "").strip(),
            }
        )
    return items


def ilan_guid_of(link: str):
    m = re.search(r"[?&]i=([0-9a-fA-F-]{36})", link)
    return m.group(1) if m else None


# ------------------------------------------------------- API yanıtı ayrıştırma
WRAP_KEYS = ("data", "Data", "result", "Result", "value", "Value", "items", "Items")


def unwrap(d):
    """{"data": ...} gibi sarmalayıcıları açar."""
    for _ in range(3):
        if isinstance(d, dict) and "ilanBaslik" not in d:
            for k in WRAP_KEYS:
                if k in d and isinstance(d[k], (dict, list)):
                    d = d[k]
                    break
            else:
                return d
        else:
            return d
    return d


def as_preview(data):
    d = unwrap(data)
    if isinstance(d, list) and d and isinstance(d[0], dict):
        d = d[0]
    return d if isinstance(d, dict) else None


def as_positions(data):
    d = unwrap(data)
    if isinstance(d, dict):
        for v in d.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                d = v
                break
    if isinstance(d, list) and all(isinstance(x, dict) for x in d):
        return d
    return None


BBCODE = re.compile(r"\[/?[a-zA-Z]+(?:=[^\]]*)?\]")


def ozel_sartlar(metin: str) -> str:
    """İlan metninden 'Özel Şartlar' bölümünü (küçük harfle) döndürür.
    Bölüm yoksa boş string döner."""
    t = tr_lower(BBCODE.sub("", metin or "").replace(" ", " "))
    m = re.search(r"özel\s+şartlar\s*:?", t)
    return t[m.end():] if m else ""


def egitim_duzeyleri(ozel: str):
    """Özel şartlar metninden aranan eğitim düzeylerini çıkarır."""
    t = ozel
    levels = set()
    if re.search(r"yüksek\s+lisans|lisansüstü|doktora", t):
        levels.add("yüksek lisans")
        t = re.sub(r"yüksek\s+lisans|lisansüstü|doktora", " ", t)
    if re.search(r"ön\s?lisans", t):
        levels.add("önlisans")
        t = re.sub(r"ön\s?lisans", " ", t)
    if "lisans" in t:
        levels.add("lisans")
    if re.search(r"(?<![a-zçğıöşü])lise|orta\s*[oö][gğ]retim", t):
        levels.add("lise")
    if re.search(r"ilköğretim|ilkokul|ortaokul", t):
        levels.add("ilk/ortaokul")
    return levels


LEVEL_ORDER = ["ilk/ortaokul", "lise", "önlisans", "lisans", "yüksek lisans"]


def build_position(p: dict) -> dict:
    ozel = ozel_sartlar(p.get("ilanMetni", ""))
    levels = egitim_duzeyleri(ozel) if ozel else set()
    kont = p.get("kontenjanList") or []
    iller = [k.get("il", "").strip() for k in kont if k.get("il")]
    toplam = 0
    for k in kont:
        try:
            toplam += int(k.get("kontenjan") or 0)
        except (TypeError, ValueError):
            pass
    return {
        "baslik": (p.get("ilanBaslik") or p.get("unvan") or "").strip(),
        "kontenjan": toplam,
        "iller": iller,
        "egitim": [l for l in LEVEL_ORDER if l in levels],
        "lise": "lise" in levels,
    }


# ------------------------------------------------------------- ayrıntı çekme
def fetch_detail(ilan_guid: str):
    """Bir ilanın ayrıntısını döndürür; olmazsa None."""
    out = {}

    preview = as_preview(post_json(PREVIEW_URL, {"ilanGuid": ilan_guid}))
    if not preview:
        return None
    out["kurum"] = (preview.get("kurumAdi") or "").strip()
    out["bas"] = preview.get("basTarih") or ""
    out["bit"] = preview.get("bitTarih") or ""

    time.sleep(PAUSE_SECONDS)

    positions = None
    last_err = None
    # Alan adından emin olmadığımız için birkaç olası anahtarı sırayla deneriz.
    for key in ("ilanGuid", "ilanId", "ilanID", "id"):
        try:
            positions = as_positions(post_json(ALT_URL, {key: ilan_guid}))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            positions = None
        if positions:
            break
        time.sleep(PAUSE_SECONDS)
    if not positions:
        print(f"  pozisyonlar alınamadı ({last_err})")
        return None

    out["pozisyonlar"] = [build_position(p) for p in positions]
    out["lise_sayisi"] = sum(1 for p in out["pozisyonlar"] if p["lise"])
    out["detay_ok"] = True
    return out


# ------------------------------------------------------------------- ana akış
def load_old():
    if not DATA_FILE.exists():
        return None
    try:
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


DETAIL_KEYS = ("kurum", "bas", "bit", "pozisyonlar", "lise_sayisi", "detay_ok")


def main():
    items = fetch_items()
    if not items:
        print("Feed boş geldi, data.json değiştirilmedi.")
        return

    now = datetime.now(timezone.utc)
    old = load_old()
    old_by_guid = {i["guid"]: i for i in (old or {}).get("items", [])}

    fetched = failed = 0
    for it in items:
        prev = old_by_guid.get(it["guid"])

        # first_seen
        if prev and prev.get("first_seen"):
            it["first_seen"] = prev["first_seen"]
        elif old is None:
            pub = parse_pub(it["pubDate"])
            it["first_seen"] = iso(pub if pub else now)
        else:
            it["first_seen"] = iso(now)

        # ayrıntı: önceden başarıyla alındıysa yeniden çekme
        if prev and prev.get("detay_ok"):
            for k in DETAIL_KEYS:
                if k in prev:
                    it[k] = prev[k]
            continue

        gid = ilan_guid_of(it["link"])
        if not gid or fetched + failed >= MAX_DETAIL_PER_RUN:
            it["detay_ok"] = False
            continue
        try:
            print(f"Ayrıntı çekiliyor: {it['title'][:60]}")
            detail = fetch_detail(gid)
        except Exception as exc:  # noqa: BLE001
            print(f"  hata: {exc}")
            detail = None
        if detail:
            it.update(detail)
            fetched += 1
        else:
            it["detay_ok"] = False
            failed += 1
        time.sleep(PAUSE_SECONDS)

    new_count = sum(1 for i in items if i["guid"] not in old_by_guid) if old else 0
    data = {"updated": iso(now), "feed": FEED_URL, "items": items}
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    lise = sum(1 for i in items if i.get("lise_sayisi"))
    print(
        f"{len(items)} ilan yazıldı · yeni: {new_count} · ayrıntı alınan: {fetched}"
        f" · alınamayan: {failed} · lise pozisyonu olan ilan: {lise}"
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"HATA: {exc}", file=sys.stderr)
        sys.exit(1)

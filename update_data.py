#!/usr/bin/env python3
"""Kariyer Kapısı RSS'ini okuyup data.json dosyasını günceller.

index.html bu dosyayı okuyarak ilanları gösterir. Sadece standart kütüphane kullanır.

Ortam değişkeni (opsiyonel):
  FEED_URL  varsayılan: https://kariyerkapisi.gov.tr/RSS
"""
import json
import os
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

FEED_URL = os.environ.get("FEED_URL", "").strip() or "https://kariyerkapisi.gov.tr/RSS"
DATA_FILE = Path(__file__).with_name("data.json")


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_pub(text: str):
    try:
        return parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None


def fetch_items():
    req = urllib.request.Request(
        FEED_URL, headers={"User-Agent": "Mozilla/5.0 (ilan-takip; +github-actions)"}
    )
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


def load_old():
    if not DATA_FILE.exists():
        return None
    try:
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def main():
    items = fetch_items()
    if not items:
        print("Feed boş geldi, data.json değiştirilmedi.")
        return

    now = datetime.now(timezone.utc)
    old = load_old()
    old_first_seen = {i["guid"]: i["first_seen"] for i in (old or {}).get("items", [])}

    for it in items:
        if it["guid"] in old_first_seen:
            it["first_seen"] = old_first_seen[it["guid"]]
        elif old is None:
            # İlk kurulum: mevcut ilanlar "yeni" sayılmasın, yayın tarihini kullan.
            pub = parse_pub(it["pubDate"])
            it["first_seen"] = iso(pub if pub else now)
        else:
            it["first_seen"] = iso(now)

    new_count = sum(1 for i in items if i["guid"] not in old_first_seen) if old else 0
    data = {"updated": iso(now), "feed": FEED_URL, "items": items}
    DATA_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"{len(items)} ilan yazıldı, yeni: {new_count}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"HATA: {exc}", file=sys.stderr)
        sys.exit(1)

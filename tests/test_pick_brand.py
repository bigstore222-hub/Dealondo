"""접수 때 저장한 운영자 픽의 브랜드에 상품명 첫 단어가 붙어 있으면 딜보드에 올릴 때 떼어 낸다."""
import json
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import scheduler  # noqa: E402

NR = "https://www.nordstromrack.com/s/"


@pytest.mark.parametrize("url,brand,title,want", [
    (NR + "tommy-hilfiger-three-quarter-puffer/1", "Tommy Hilfiger Three", "Three-Quarter Puffer Coat", "Tommy Hilfiger"),
    (NR + "vionic-unwind-leather-bootie/2", "Vionic", "Unwind Leather Bootie", "Vionic"),
    (NR + "nike-air-max/3", "Nike", "Nike Air Max Sneaker", "Nike"),
])
def test_pick_brand(tmp_path, monkeypatch, url, brand, title, want):
    now = datetime.now(timezone.utc)
    deal = {"url": url, "brand": brand, "title": title, "price_current": 50.0, "price_list": 200.0,
            "source": "nordstromrack.com"}
    path = tmp_path / "inbox.json"
    path.write_text(json.dumps({"board_picks": {"k": {"created": now.isoformat(), "deal": deal}}}), encoding="utf-8")
    monkeypatch.setattr(scheduler, "INBOX_JSON", str(path))
    rows = list(scheduler._editor_picks(now).values())
    assert [r["brand"] for r in rows] == [want]

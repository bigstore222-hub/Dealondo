"""CamelCamelCamel RSS 수집기(sources_camel) 파싱·필터·끄기 검사. 실행: python -m pytest tests/test_camel.py -q"""
import os, sys
from datetime import datetime, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import sources_camel as sc  # noqa: E402

NOW = datetime(2026, 12, 15, 7, 0, tzinfo=timezone.utc)


def _item(title, asin="B0DXNB3QB2", pub="Mon, 14 Dec 2026 23:00:00 PST"):
    return (f"<item><title>{title}</title><link>https://camelcamelcamel.com/product/{asin}</link>"
            f"<pubDate>{pub}</pubDate></item>")


def _feed(*items):
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{"".join(items)}</channel></rss>'


GOOD = "Samsung 65-Inch Class The Fram...ssor, Art Mode - down 38.04% ($798.00) to $1,299.99 from $2,097.99"


def test_parses_price_url_and_posted_at():
    (d,) = sc.parse_feed(_feed(_item(GOOD)), NOW)
    assert d.url == "https://www.amazon.com/dp/B0DXNB3QB2"     # CamelCamelCamel 링크가 아니라 아마존 정본
    assert (d.price_current, d.price_list, d.price_baseline) == (1299.99, 2097.99, None)
    assert d.title.startswith("Samsung 65-Inch Class The Fram … ssor")
    assert d.collection_method == "rss" and d.currency == "USD"
    assert d.posted_at.startswith("2026-12-15T07:00")          # 23:00 PST = 07:00 UTC


def test_stale_item_dropped():
    old = _item(GOOD, pub="Sat, 12 Dec 2026 09:00:00 PST")
    assert sc.parse_feed(_feed(old), NOW) == []


def test_bad_items_skipped_not_fatal():
    feed = _feed(
        _item("no price pattern here"),
        _item("Thing - down 5.00% ($5.00) to $120.00 from $100.00"),   # 현재가 >= 직전가
        _item(GOOD, asin="not-an-asin"),
        _item(GOOD),
        _item(GOOD),                                                    # 같은 ASIN 중복
    )
    assert [d.url for d in sc.parse_feed(feed, NOW)] == ["https://www.amazon.com/dp/B0DXNB3QB2"]


def test_broken_xml_raises():
    try:
        sc.parse_feed("<rss><channel>", NOW)
    except Exception:
        return
    raise AssertionError("깨진 피드는 예외로 올라가야 source_run 에 실패로 남는다")


def test_kill_switch(monkeypatch):
    monkeypatch.setattr(sc, "_fetch_xml", lambda: (_ for _ in ()).throw(AssertionError("호출되면 안 됨")))
    monkeypatch.setenv("CAMEL_RSS", "0")
    assert sc.fetch_camel() == []

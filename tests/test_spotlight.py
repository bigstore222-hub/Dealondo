"""스포트라이트 글(브랜드·스토어 딜 3) — info_posts.spotlight_post / choose."""
import datetime as dt, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import info_posts as IP
import deal_writer as W

KST = dt.timezone(dt.timedelta(hours=9))
MON = dt.datetime(2026, 12, 21, 20, 30, tzinfo=KST)      # 월요일 저녁
TUE = dt.datetime(2026, 12, 22, 20, 30, tzinfo=KST)


def _deal(brand, host, n, price=60.0, was=150.0):
    kinds = ["Fleece Hoodie", "Rain Jacket", "Cargo Pants", "Running Shorts"]
    return {"url": f"https://www.{host}/s/{brand}-{n}", "title": f"{brand} {kinds[n % 4]}", "brand": brand,
            "brand_tier": "premium", "price_current": price, "price_list": was, "discount_pct": 60,
            "krw_effective": 90000, "total_krw_min": 110000.0, "total_krw_max": 130000.0, "score": 70, "category": "apparel", "currency": "USD",
            "last_seen": MON.isoformat(), "detected_at": MON.isoformat()}


def _setup(monkeypatch, deals):
    monkeypatch.setattr(IP, "_board", lambda: {"deals": deals, "fx_usd_krw": 1400.0})
    monkeypatch.setattr(IP, "_posted_recently", lambda *a, **k: False)
    monkeypatch.setattr(W, "problems", lambda f: [])


def test_brand_spotlight_when_three_deals(monkeypatch):
    _setup(monkeypatch, [_deal("Nike", "nordstromrack.com", i) for i in range(3)])
    r = IP.spotlight_post({}, MON)
    assert r and r["type"] == "spotlight" and r["group"] == "brand:nike"
    assert "Nike" in r["text"] and len(r["deals"]) == 3 and "배대지비까지" in r["text"]


def test_skip_when_fewer_than_three(monkeypatch):
    _setup(monkeypatch, [_deal("Nike", "nordstromrack.com", i) for i in range(2)])
    assert IP.spotlight_post({}, MON) is None


def test_store_spotlight_needs_distinct_brands(monkeypatch):
    _setup(monkeypatch, [_deal(b, "zappos.com", i) for i, b in enumerate(["Nike", "Adidas", "Hoka"])])
    st = {"info": {"slots": {}, "log": [{"type": "spotlight", "at": "2026-12-01T20:30:00+09:00", "group": "x"}]}}
    r = IP.spotlight_post(st, MON)               # 직전 기록이 1개(홀수)라 스토어 먼저
    assert r and r["group"] == "store:zappos.com"


def test_same_group_not_repeated_within_gap(monkeypatch):
    _setup(monkeypatch, [_deal("Nike", "nordstromrack.com", i) for i in range(3)])
    st = {"info": {"slots": {}, "log": [{"type": "spotlight", "at": "2026-12-15T20:30:00+09:00",
                                         "group": "brand:nike"}]}}
    assert IP.spotlight_post(st, MON) is None


def test_aggregator_sites_excluded(monkeypatch):
    _setup(monkeypatch, [_deal("Nike", "slickdeals.net", i) for i in range(3)])
    assert IP.spotlight_post({}, MON) is None


def test_choose_uses_spotlight_only_on_mon_wed_fri(monkeypatch):
    _setup(monkeypatch, [_deal("Nike", "nordstromrack.com", i) for i in range(3)])
    assert IP.choose({}, "k", "evening", MON)["type"] == "spotlight"
    r = IP.choose({}, "k", "evening", TUE)
    assert not r or r["type"] != "spotlight"


def test_deals_without_korean_item_name_excluded(monkeypatch):
    ds = [_deal("Nike", "nordstromrack.com", i) for i in range(3)]
    ds[0]["title"] = "Nike Findings Footbed"          # 한글 품목명을 모르는 상품
    _setup(monkeypatch, ds)
    assert IP.spotlight_post({}, MON) is None          # 3개 중 1개가 빠져 2개뿐

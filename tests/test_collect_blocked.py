"""노트북 수집기 판단 로직(laptop/collect_blocked.py) — 브라우저 없이 가짜 opener 로 검사."""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "laptop"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import collect_blocked as C  # noqa: E402
import sources  # noqa: E402

SITE = {"name": "macys_sale", "url": "https://www.macys.com/shop/sale?id=3536", "domain": "macys.com",
        "extract": "jsonld", "min_interval_min": 60}
ITEM = {"title": "Polo  shirt", "url": "https://www.macys.com/shop/product/1", "price": "$19.99", "list_price": "60.00"}


def opener(robots="User-agent: *\nAllow: /\n", page=None, page_title="Sale"):
    calls = []
    def f(url, profile, mode="page", extract=None, settle_ms=0):
        calls.append(url)
        if url.endswith("/robots.txt"):
            return {"ok": True, "title": "", "data": {"text": robots}}
        return page or {"ok": True, "title": page_title, "data": {"text": "shop", "items": [ITEM], "jsonld": 1}}
    f.calls = calls
    return f


def test_ok_items_pass_nas_validation():
    doc = C.collect_site(SITE, "", opener())
    assert doc["status"] == "ok" and doc["items"][0] == {
        "title": "Polo shirt", "url": ITEM["url"], "price_usd": 19.99, "list_price_usd": 60.0}
    doc.pop("note")
    sources.validate_inbox(json.dumps(doc).encode(), {"macys.com"})   # NAS 가 받아들이는 형식


def test_robots_disallow_stops_before_page():
    o = opener(robots="User-agent: *\nDisallow: /shop/\n")
    doc = C.collect_site(SITE, "", o)
    assert doc["status"] == "blocked" and doc["items"] == [] and len(o.calls) == 1


def test_robots_unreadable_or_challenge_is_blocked():
    o = opener(robots="Just a moment...")
    assert C.collect_site(SITE, "", o)["status"] == "blocked" and len(o.calls) == 1


def test_challenge_page_blocked():
    for title, text in [("Access Denied", ""), ("Macy's", "Please complete the CAPTCHA"), ("x", "Pardon Our Interruption")]:
        doc = C.collect_site(SITE, "", opener(page={"ok": True, "title": title, "data": {"text": text, "items": [ITEM]}}))
        assert doc["status"] == "blocked" and doc["items"] == []


def test_clean_items_filters():
    raw = [ITEM, dict(ITEM),                                              # 중복 URL
           {**ITEM, "url": "https://evil.com/p"}, {**ITEM, "url": "http://www.macys.com/p2"},
           {**ITEM, "url": "https://macys.com.evil.io/p"}, {**ITEM, "price": None, "url": "https://macys.com/p3"},
           {**ITEM, "url": "https://macys.com/p4", "list_price": "10"}]  # 정가가 판매가보다 낮으면 버림
    out = C.clean_items(raw, "macys.com")
    assert [i["url"] for i in out] == [ITEM["url"], "https://macys.com/p4"] and out[1]["list_price_usd"] is None


def test_due_and_atomic_write(tmp_path):
    assert C.due(SITE, {}, 10**9) and not C.due(SITE, {"macys_sale": 10**9}, 10**9 + 59 * 60)
    p = C.write_atomic(str(tmp_path), "a.json", {"x": 1})
    assert os.path.basename(p) == "a.json" and os.listdir(tmp_path) == ["a.json"]


def test_clean_items_strips_tracking_query():
    import collect_blocked as cb
    raw = [{"title": "a", "price": "1", "url": "https://www.macys.com/shop/product/x?ID=7&cm_sp=q"},
           {"title": "a", "price": "1", "url": "https://www.macys.com/shop/product/x?ID=7&cm_sp=r"}]
    assert [i["url"] for i in cb.clean_items(raw, "macys.com")] == ["https://www.macys.com/shop/product/x?ID=7"]


def test_percent_only_text_is_not_a_price():
    import collect_blocked as cb
    assert cb._price("Up to 50% Off + 40% Off") is None
    assert cb._price("$27 or less") == 27.0


def test_shopify_collects_and_nas_reads_it_from_laptop_drop(tmp_path, monkeypatch):
    import sources_shopify
    site = {"name": "shopsimon", "url": "https://shop.simon.com/collections/x/products.json?limit=250",
            "domain": "shop.simon.com", "extract": "shopify"}
    prod = {"title": "Bag", "handle": "bag", "variants": [{"price": "10", "compare_at_price": "50", "available": True}]}
    doc = C.collect_shopify(site, "", opener(page={"ok": True, "title": "", "data": {"products": [prod]}}))
    assert doc["status"] == "ok" and doc["products"] == [prod]
    assert C.collect_shopify(site, "", opener(page={"ok": True, "title": "Verifying your connection", "data": {}}))["status"] == "blocked"
    C.write_atomic(str(tmp_path / "shopify"), "shop.simon.com.json", {"products": doc["products"]})
    monkeypatch.setattr(sources_shopify, "INBOX_DIR", str(tmp_path / "none"))
    monkeypatch.setattr(sources, "SD_IMPORT_DIR", str(tmp_path))
    assert sources_shopify._from_inbox("shop.simon.com") == [prod]

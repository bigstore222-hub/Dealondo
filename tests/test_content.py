import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scraper"))
import deal_writer as W
import ig_post as IG


def deal(title, brand="Vince", now=70.0, was=350.0, **kw):
    return {"url": f"https://www.zappos.com/product/{abs(hash(title))}", "source": "zappos.com", "brand": brand,
            "title": title, "price_current": now, "price_list": was, "brand_tier": "premium", **kw}


def test_every_hook_and_style_names_product():
    for title in ("Wool Coat", "Leather Belt", "Aviator Sunglasses", "Running Shoes", "Crossbody Bag", "Wireless Mouse"):
        f = W.facts(deal(title), 1400)
        for h in W.hook_eligible(f):
            for s in W.eligible_styles(f):
                t = W.write(s, h, f, title)
                assert f["name"] in t.split("\n")[0] and len(t) <= 500 and "{" not in t and "None" not in t, (h, s, t)


def test_tips_match_product():
    for title in ("Aviator Sunglasses", "Leather Belt", "Crossbody Bag"):
        f = W.facts(deal(title), 1400)
        for s in W.eligible_styles(f):
            t = W.write(s, "scene", f, title)
            assert "신발" not in t and "입어" not in t, t


def test_hooks_and_styles_rotate():
    hooks, styles = [], []
    for i in range(6):
        r = W.compose(deal("Wool Coat"), 1400, styles, [], recent_hooks=hooks)
        styles.insert(0, r["angle"])
        hooks.insert(0, r["hook"])
    assert len(set(hooks)) == 6 and len(set(styles[:5])) == 5


def test_non_usd_price_is_blocked():
    f = W.facts(deal("Sweater Dress", brand="DKNY", now=68400.0, was=170800.0), 1400)
    assert any("통화" in p for p in W.problems(f))


def test_instagram_prefers_viewed_brand():
    posts = [("폴로 랄프로렌 셔츠 …", 100, "a"), ("빈스 샌들 …", 2, "b"), ("기타 글", 5, "c")]
    a, b = deal("Shirt", brand="Polo Ralph Lauren", was=100.0), deal("Sandal", brand="Vince", was=100.0)
    fa, fb = W.facts(a, 1400), W.facts(b, 1400)
    fa["url_key"], fb["url_key"] = "a", "b"
    assert IG.interest(a, fa, posts, {}) > IG.interest(b, fb, posts, {})

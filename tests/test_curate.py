import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scraper"))
import curate  # noqa: E402


def _deals(n, **kw):
    return [dict(title=f"item{i} widget", brand="", score=60, **kw) for i in range(n)]


def test_unbranded_deals_get_their_own_cap():
    """브랜드 빈칸은 한 브랜드가 아니다 — 6건(etc)·1건(unknown)이 아니라 40건까지(12/14)."""
    for tier in ("", "unknown"):
        assert len(curate.cap_per_brand(_deals(50, brand_tier=tier))) == 40


def test_unbranded_cap_keeps_highest_scores_and_named_brands_unchanged():
    deals = _deals(45)
    deals[-1]["score"] = 90
    named = [dict(title=f"shoe{i}", brand="Nike", brand_tier="known", score=60) for i in range(9)]
    out = curate.cap_per_brand(deals + named)
    assert deals[-1] in out
    assert sum(d["brand"] == "Nike" for d in out) == curate.BRAND_CAP["known"]


def _blink(src, title, price, disc):
    return dict(source=src, brand="Blink", title=title, price_current=price, discount_pct=disc, score=80)


def test_same_product_other_retailers_merge_into_one():
    deals = [
        _blink("slickdeals:bestbuy.com", "Blink Outdoor 4 Add-On Wireless 1080p Security Camera $19.99 - Best Buy", 19.99, 71),
        _blink("slickdeals:homedepot.com", "Blink Outdoor 4 Battery Operated Smart Security Camera w/ Sync Module Core", 20.0, 75),
        _blink("dealsofamerica", "Blink Outdoor 4 1080p Sync Module Core Security Camera", 19.99, 60),
    ]
    out = curate.merge_same_product(deals)
    assert len(out) == 1
    assert out[0]["source"] == "slickdeals:homedepot.com" and out[0]["merged_count"] == 3
    assert out[0]["also_sources"] == ["dealsofamerica", "slickdeals:bestbuy.com"]


def test_different_model_number_or_price_not_merged():
    nike = [_blink("a", "Nike Air Max 90 Shoes", 80, 40), _blink("b", "Nike Air Max 270 Shoes", 80, 40)]
    nike[0]["brand"] = nike[1]["brand"] = "Nike"
    assert len(curate.merge_same_product(nike)) == 2
    blink = [_blink("a", "Blink Outdoor 4 Camera", 20, 70), _blink("b", "Blink Outdoor 4 Camera Kit", 120, 40)]
    assert len(curate.merge_same_product(blink)) == 2
    assert len(curate.merge_same_product(_deals(3))) == 3          # 브랜드 없는 딜은 합치지 않는다


def test_same_source_listings_not_merged():
    d = [_blink("slickdeals:nike.com", "Nike Advantage Dri-FIT Tennis Skirt", 18, 40), _blink("slickdeals:nike.com", "Nike Advantage Dri-FIT Tennis Tank", 18, 40)]
    d[0]["brand"] = d[1]["brand"] = "Nike"
    assert len(curate.merge_same_product(d)) == 2

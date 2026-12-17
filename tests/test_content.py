import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scraper"))
import deal_writer as W
import ig_post as IG

ITEMS = ("Wool Coat", "Leather Belt", "Aviator Sunglasses", "Running Shoes", "Crossbody Bag", "Wireless Mouse")
ALL_IDS = [f"{v}{i}" for v, posts in W.VOICES.items() for i in range(len(posts))]


def deal(title, brand="Vince", now=70.0, was=350.0, **kw):
    return {"url": f"https://www.zappos.com/product/{abs(hash(title))}", "source": "zappos.com", "brand": brand,
            "title": title, "price_current": now, "price_list": was, "brand_tier": "premium", **kw}


def rich(title, **kw):
    """모든 조건(국내가·코드·반응·기록)을 켠 딜 — 어떤 글이든 자리표가 다 채워지는지 본다."""
    d = deal(title, kr_lowest_price=600000, krw_effective=100000, coupon_code="SAVE10",
             signals={"sd_hot_origin": True, "sd_votes": 20, "sd_age_min": 60}, history=[["a", 100], ["b", 70]], **kw)
    return W.facts(d, 1400)


def test_many_posts_and_all_render():
    assert len(ALL_IDS) >= 60
    for title in ITEMS:
        for f in (rich(title), rich(title, now=400.0, was=900.0), W.facts(deal(title, was=None), 1400)):
            for i in ALL_IDS:
                need = W.VOICES[i.rstrip("0123456789")][int(i.lstrip("".join(W.VOICES)))][0].split()
                if not set(need) <= W.flags(f):
                    continue
                t = W.write(i, f, title)
                assert t and len(t) <= 500 and "{" not in t and "None" not in t, (i, t)
                assert f["free"] or "관부가세" in t or "관세" in t, (i, t)


def test_no_invented_experience():
    import re
    for posts in W.VOICES.values():
        for _, t in posts:
            assert not re.search(r"써 ?봤|입어 ?봤|신어 ?봤|샀어요|구매했|후기 남", t), t


def test_tips_match_product():
    for title in ("Aviator Sunglasses", "Leather Belt", "Crossbody Bag"):
        f = W.facts(deal(title), 1400)
        for _, i in W.eligible(f):
            t = W.write(i, f, title)
            assert "신발" not in t and "입어" not in t, t


def test_posts_and_voices_rotate():
    ids, voices = [], []
    for _ in range(25):
        r = W.compose(deal("Wool Coat"), 1400, voices, [], recent_hooks=ids)
        assert r["angle"] not in voices[:3]
        voices.insert(0, r["angle"])
        ids.insert(0, r["hook"])
    assert len(set(ids)) == 25


def test_non_usd_price_is_blocked():
    f = W.facts(deal("Sweater Dress", brand="DKNY", now=68400.0, was=170800.0), 1400)
    assert any("통화" in p for p in W.problems(f))


def test_instagram_prefers_viewed_brand():
    posts = [("폴로 랄프로렌 셔츠 …", 100, "a"), ("빈스 샌들 …", 2, "b"), ("기타 글", 5, "c")]
    a, b = deal("Shirt", brand="Polo Ralph Lauren", was=100.0), deal("Sandal", brand="Vince", was=100.0)
    fa, fb = W.facts(a, 1400), W.facts(b, 1400)
    fa["url_key"], fb["url_key"] = "a", "b"
    assert IG.interest(a, fa, posts, {}) > IG.interest(b, fb, posts, {})


def test_instagram_card_shows_landed_total():
    d = dict(deal("Shirt", brand="Vince", was=100.0), total_krw_min=91711.0, total_krw_max=111527.0,
             cost_basis="category_default")
    f = W.facts(d, 1400)
    now = dt.datetime(2026, 12, 13, 21, tzinfo=IG.KST)
    body = IG.deal_body(d, f, 1, 3, now)
    assert "배송비 포함" in body and "9만 2천 원~11만 2천 원" in body
    assert "배송비 별도" not in body
    assert "배송비 별도" in IG.deal_body(deal("Shirt", brand="Vince"), f, 1, 3, now)
    cap = IG.caption([(d, f)], now)
    assert "예: Vince" not in cap and "저장해 두고" in cap


def test_instagram_hot_brand_filter():
    assert all(IG.is_hot(deal("x", brand=b)) for b in ("Nike", "UGG", "Coach", "The North Face", "Lululemon"))
    assert not any(IG.is_hot(deal("x", brand=b)) for b in ("Vince", "AllSaints", "Stuart Weitzman", "Free People"))
    assert IG.is_hot(deal("Bose QC Headphones", brand=""))


def test_instagram_pick_puts_hot_brands_first():
    import json
    data = json.loads((IG.ROOT / "deals.json").read_text(encoding="utf-8"))
    now = dt.datetime.fromisoformat(max(d.get("last_seen") or d["detected_at"] for d in data["deals"]))
    out = IG.pick(None, 5, now)
    assert out and all(IG.is_hot(d) for d, _ in out[:3]) or len(out) < 3


def test_instagram_pick_skips_flights(monkeypatch):
    """텔레그램 접수 딜(drafts)은 하드필터를 안 거치므로 캐러셀 고르기에서 직접 항공권을 뺀다."""
    now = dt.datetime(2026, 12, 17, 12, tzinfo=IG.KST)
    seen = now.isoformat()
    flight = deal("Frontier Airlines Round Trip Nonstop Flights: Las Vegas to Dallas $37", brand="Nike",
                  now=37.0, was=300.0, image="https://x/y.jpg", discount_pct=88.0, last_seen=seen)
    monkeypatch.setattr(IG, "_posted_drafts", lambda st: [flight])
    assert not any("Flights" in d["title"] for d, _ in IG.pick(None, 5, now))

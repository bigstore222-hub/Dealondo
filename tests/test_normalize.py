"""수집 시점 정규화(normalize_raw_deal)·Gmail 가격 파서·정보 글 재게시 안전장치 검사. 실행: python tests/test_normalize.py"""
import datetime as dt, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import filter_engine as fe, sources_email as se, info_posts as IP

KST = dt.timezone(dt.timedelta(hours=9))
SLUG = "https://slickdeals.net/f/1234-sony-wh1000xm5-headphones"


def D(t, u=SLUG, p=20.0, l=None, s="dealsofamerica"):
    return fe.Deal(source=s, source_tier="T2", url=u, title=t, price_current=p, price_list=l)


def test_junk_title_recovered_from_slug():
    assert "Sony" in fe.normalize_raw_deal(D("Prime Exclusive.")).title


def test_junk_title_no_slug_dropped():
    assert fe.normalize_raw_deal(D("Prime Exclusive.", u="https://x.com/a")) is None


def test_missing_price_dropped_only_for_price_sources():
    assert fe.normalize_raw_deal(D("Good Sony Item", p=None)) is None
    assert fe.normalize_raw_deal(D("Good Sony Item", p=None, s="dealnews")) is not None


def test_inverted_list_price_cleared():
    assert fe.normalize_raw_deal(D("Good Sony Item", p=20, l=15)).price_list is None
    assert fe.normalize_raw_deal(D("Good Sony Item", p=20, l=40)).price_list == 40


def test_parse_prices():
    assert se.parse_prices("$29.99 $49.99 40% off") == (29.99, 49.99)
    assert se.parse_prices("was $49.99 now $29.99") == (29.99, 49.99)
    assert se.parse_prices("Only $29.99 (List Price: $49.99)") == (29.99, 49.99)
    assert se.parse_prices("$29.99") == (29.99, None)
    assert se.parse_prices("$49.99 $29.99") == (49.99, None)       # 역전은 정가 버림
    assert se.parse_prices("no price") == (None, None)


def test_first_link_requires_sender_host():
    body = 'a https://evil.com/?r=macys.com b https://evilmacys.com/x c https://click.email.macys.com/p?id=1 d'
    assert se._first_link(body, "macys.com") == "https://click.email.macys.com/p?id=1"
    assert se._first_link("https://evil.com/macys.com", "macys.com") == "https://www.macys.com"
    assert se._first_link("https://www.macys.com/shop/sale", "macys.com") == "https://www.macys.com/shop/sale"


def test_repost_blocked_without_data_days(monkeypatch=None):
    now = dt.datetime.now(KST)
    IP._data_days = lambda n: 3.0
    assert IP.winners({}, now) == []
    os.environ["INFO_REPOST"] = "0"
    IP._data_days = lambda n: 99.0
    assert IP.winners({}, now) == []
    os.environ.pop("INFO_REPOST")


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k)

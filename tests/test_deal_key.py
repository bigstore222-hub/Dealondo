"""deal_key 규칙 검사 — store.deal_key·deal_log.key_for·deal_watch._key 가 같은 규칙을 쓰는지.
실행: python -m pytest tests/test_deal_key.py"""
import hashlib, os, sys
from types import SimpleNamespace as N
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import deal_log, deal_watch, store


def old_key(url, source, title):
    """6단계 이전 규칙(쿼리 제거 + 끝 슬래시 제거, 비면 source:title)."""
    base = (url or "").split("?")[0].rstrip("/") or f"{source}:{title}"
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def D(url, title="t", source="s"):
    return N(url=url, title=title, source=source)


def test_ordinary_urls_keep_their_old_keys():
    for u in ("https://www.amazon.com/dp/B0CN9VK1C6?tag=x", "https://slickdeals.net/f/123456",
              "https://www.macys.com/shop/sale/", "https://www.dealnews.com/products/A/B/1.html?iref=rss"):
        assert store.deal_key(D(u)) == old_key(u, "s", "t"), u          # 기존 이력·알림 기록이 끊기지 않는다


def test_homepage_with_different_titles_gets_different_keys():
    a = store.deal_key(D("https://www.macys.com", "30% off our top gifts"))
    b = store.deal_key(D("https://www.macys.com", "20% off jumbo fragrances"))
    assert a != b


def test_same_homepage_same_title_is_stable_and_ignores_case_and_spacing():
    a = store.deal_key(D("https://www.macys.com/", "30% Off  our top gifts"))
    b = store.deal_key(D("https://www.macys.com", "30% off our top gifts"))
    assert a == b


def test_mail_link_artifacts_count_as_homepage():
    a = store.deal_key(D("https://www.macys.com/)", "A"))
    b = store.deal_key(D("https://www.macys.com/)", "B"))
    assert a != b
    q1 = store.deal_key(D("https://click.email.bloomingdales.com/?qs=abc", "Shoes"))
    q2 = store.deal_key(D("https://click.email.bloomingdales.com/?qs=def", "Dresses"))
    assert q1 != q2                                                     # 쿼리가 의미인 추적 링크도 제목으로 갈린다


def test_empty_url_still_falls_back_to_source_and_title():
    assert store.deal_key(D("", "T", "src")) == old_key("", "src", "T")


def test_all_three_implementations_agree():
    for u, t, s in (("https://www.macys.com", "30% off", "macys.com"), ("https://x.com/p/1?a=1", "t", "x.com"),
                    ("", "T", "src")):
        k = store.deal_key(D(u, t, s))
        assert deal_log.key_for(u, s, t) == k
        assert deal_log._key(u, s, t) == k
        assert deal_watch._key({"url": u, "title": t, "source": s}) == k

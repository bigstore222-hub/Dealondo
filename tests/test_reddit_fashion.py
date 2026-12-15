"""Reddit 패션 딜 수집기(sources_reddit) 제목 파싱·필터·키 없음 검사. 실행: python -m pytest tests/test_reddit_fashion.py -q"""
import os, sys
from datetime import datetime, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import sources_reddit as sr  # noqa: E402

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
FRESH = NOW.timestamp() - 3600


def _post(title, url="https://www.nordstromrack.com/s/nike-air-max/123", score=40, ts=FRESH, **kw):
    d = {"title": title, "url": url, "score": score, "created_utc": ts, "permalink": "/r/x/comments/abc/"}
    d.update(kw)
    return {"data": d}


def _listing(*posts):
    return {"data": {"children": list(posts)}}


def test_title_percent_off_derives_list_price():
    name, store, cur, lst = sr.parse_title("[Nordstrom Rack] Nike Air Max 90 - $60.00 (60% off)")
    assert (name, store, cur, lst) == ("Nike Air Max 90", "Nordstrom Rack", 60.0, 150.0)


def test_title_explicit_original_wins_and_no_info_leaves_list_empty():
    assert sr.parse_title("[Zappos] Hoka Clifton 9 for $89.99 (orig $145)")[2:] == (89.99, 145.0)
    assert sr.parse_title("[Zappos] Hoka Clifton 9 - $89.99")[3] is None
    assert sr.parse_title("no price here")[2] is None


def test_parse_listing_builds_deal():
    (d,) = sr.parse_listing(_listing(_post("[Nordstrom Rack] Nike Air Max 90 - $60 (60% off)",
                                           preview={"images": [{"source": {"url": "https://i.redd.it/a.jpg"}}]})),
                            "frugalmalefashion", NOW)
    assert d.url.startswith("https://www.nordstromrack.com/") and d.source == "reddit:frugalmalefashion"
    assert (d.price_current, d.price_list, d.community_votes) == (60.0, 150.0, 40)
    assert d.title == "Nordstrom Rack Nike Air Max 90" and d.image == "https://i.redd.it/a.jpg"


def test_filters_drop_weak_posts():
    ok = "[Store] Good Shoe - $50 (50% off)"
    posts = _listing(
        _post(ok, score=3),                                          # 추천수 부족
        _post(ok, ts=NOW.timestamp() - 48 * 3600),                   # 오래됨
        _post(ok, link_flair_text="Expired"),                        # 종료
        _post(ok, is_self=True),                                     # 링크 글 아님
        _post(ok, url="https://www.reddit.com/r/x/comments/1/"),     # 레딧 내부 링크
        _post(ok, over_18=True),
        _post("[Store] No Price Shoe"),                              # 가격 없음
    )
    assert sr.parse_listing(posts, "SneakerDeals", NOW) == []


def test_pullpush_opt_in_uses_wrapped_listing(monkeypatch):
    monkeypatch.delenv("REDDIT_CLIENT_ID", raising=False)
    monkeypatch.delenv("REDDIT_CLIENT_SECRET", raising=False)
    monkeypatch.setattr(sr.time, "sleep", lambda s: None)
    fresh = _post("[Zappos] Hoka Clifton 9 - $90 (orig $145)", ts=datetime.now(timezone.utc).timestamp() - 600)
    monkeypatch.setattr(sr, "_get_pullpush", lambda sub: _listing(fresh))
    monkeypatch.delenv("REDDIT_PULLPUSH", raising=False)
    assert sr.fetch_reddit_fashion() == []            # 기본 꺼짐
    monkeypatch.setenv("REDDIT_PULLPUSH", "1")
    rows = sr.fetch_reddit_fashion()
    assert {d.source for d in rows} == {"reddit:frugalmalefashion", "reddit:sneakerdeals"}
    assert all(d.price_list == 145.0 for d in rows)


def test_all_subs_failing_raises(monkeypatch):
    monkeypatch.delenv("REDDIT_CLIENT_ID", raising=False)
    monkeypatch.setenv("REDDIT_PULLPUSH", "1")
    monkeypatch.setattr(sr.time, "sleep", lambda s: None)
    monkeypatch.setattr(sr, "_get_pullpush", lambda sub: (_ for _ in ()).throw(TimeoutError("t")))
    try:
        sr.fetch_reddit_fashion()
    except TimeoutError:
        return
    raise AssertionError("전부 실패하면 예외로 올라가야 source_run 에 실패가 남는다")


def test_no_keys_returns_empty_without_network(monkeypatch):
    monkeypatch.delenv("REDDIT_CLIENT_ID", raising=False)
    monkeypatch.delenv("REDDIT_CLIENT_SECRET", raising=False)
    monkeypatch.setattr(sr, "_get_listing", lambda *a: (_ for _ in ()).throw(AssertionError("호출되면 안 됨")))
    assert sr.fetch_reddit_fashion() == []

"""일본 딜 재연결(12/17): pricing.enrich 가 총액 필드를 채우고, T2 가 jp.fetch_all 을 부른다."""
import fnmatch
import pricing
import filter_engine as fe
import scheduler


def _jp_deal():
    d = fe.Deal(source="jp:amazon.co.jp", source_tier="T2", url="https://www.amazon.co.jp/dp/B0DQ1ABCDE",
                title="Anker Soundcore Earbuds", image="", price_current=5000.0, price_list=None,
                currency="JPY", collection_method="scrape")
    d.country = "JP"
    return d


def test_enrich_fills_totals_for_jp(monkeypatch):
    monkeypatch.setattr(pricing, "jpy_krw", lambda force=False: 9.0)
    monkeypatch.setattr(pricing, "usd_krw", lambda force=False: 1400.0)
    d = pricing.enrich([_jp_deal()])[0]
    assert d.krw_effective and d.signals["landed"]["total_krw"] == d.krw_effective
    assert d.total_krw_min == d.total_krw_max == float(d.krw_effective)   # 예전엔 None → V2 에서 cost_unavailable
    assert d.duty_free_status == "under"                                  # 5,000엔 ≈ $32


def test_t2_calls_jp(monkeypatch, tmp_path):
    calls = []
    import jp, sources
    monkeypatch.setattr(jp, "fetch_all", lambda: calls.append("jp") or [])
    for n in ("fetch_watchlist", "fetch_dealsofamerica", "fetch_dealnews", "fetch_techbargains"):
        monkeypatch.setattr(sources, n, lambda *a, **k: [])
    import sources_feed
    monkeypatch.setattr(sources_feed, "_load_config", lambda: None)
    import store
    con = store.connect(str(tmp_path / "t.db"))
    scheduler.run_tier("T2", con)
    assert calls == ["jp"]
    calls.clear()
    monkeypatch.setenv("JP_ENABLE", "0")
    scheduler.run_tier("T2", con)
    assert calls == []


def test_dealbago_latest_hint_filters_japan_titles():
    import jp
    assert jp.JP_HINT.search("일본직구 닛신 우동") and jp.JP_HINT.search("상품 3,980엔")
    assert not jp.JP_HINT.search("스케쳐스 엔데버 슬립인스") and not jp.JP_HINT.search("카스 맥주")

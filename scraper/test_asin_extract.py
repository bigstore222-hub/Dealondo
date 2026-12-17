"""슬릭딜 글에서 ASIN 추출 — 합성 HTML 로 검증(실제 글은 봇 확인 때문에 로컬에서 못 읽는다)."""
import sources as S

A, B = "B0DQ1ABCDE", "B0HG2FGHIJ"


def page(body: str, store="Amazon") -> str:
    return f'<button>Get Deal at {store}</button>{body}'


def test_single_asin_in_body():
    m = S.parse_slickdeals_page(page(f'<a href="https://www.amazon.com/dp/{A}">x</a>'))
    assert m["asin"] == A and m["direct"].endswith(f"/dp/{A}") and m["asin_n"] == 1


def test_get_deal_target_wins_over_other_asins():
    body = (f'<a href="/click?u2=https%3A%2F%2Fwww.amazon.com%2Fdp%2F{A}%3Ftag%3Dx">Get Deal</a>'
            f'<a href="https://www.amazon.com/dp/{B}">related</a>')
    m = S.parse_slickdeals_page(page(body))
    assert m["asin"] == A and m["asin_n"] == 2          # 본문엔 2개, u2 는 1개 → u2 채택


def test_ambiguous_without_u2_stays_empty():
    body = f'<a href="https://www.amazon.com/dp/{A}">a</a><a href="https://www.amazon.com/dp/{B}">b</a>'
    m = S.parse_slickdeals_page(page(body))
    assert m["asin"] == "" and m["asin_n"] == 2          # 진단: 0개가 아니라 모호한 경우


def test_alt_url_forms():
    assert S.asin_of(f"https://www.amazon.com/gp/aw/d/{A}") == A
    assert S.asin_of(f"https://www.amazon.com/gp/product/{A}?th=1") == A
    assert S.asin_of("https://www.walmart.com/ip/123") == ""


def test_old_cache_gets_asin_from_direct():
    class D: signals = {}
    d = D()
    S.apply_slickdeals_meta(d, {"store_domain": "amazon.com", "direct": f"https://www.amazon.com/dp/{A}"})
    assert d.signals["asin"] == A

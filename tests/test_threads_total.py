"""스레드 글·카드·경고의 원화는 도착 총액(배대지비 포함) 기준. 총액이 없으면 예전 방식(배대지비 별도)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import deal_writer as W  # noqa: E402
import tg_inbox  # noqa: E402
import threads_deal as TD  # noqa: E402


def _d(**kw):
    d = {"url": "https://www.6pm.com/p/x", "title": "Vince Sweater", "brand": "Vince", "price_current": 65.6,
         "price_list": 328, "discount_pct": 80, "krw_effective": 87226, "total_krw_min": 105828.0,
         "total_krw_max": 125707.0, "kr_lowest_price": 300000, "currency": "USD"}
    d.update(kw)
    return d


NO_TOTAL = {"total_krw_min": None, "total_krw_max": None}


def test_domestic_gap_counts_forwarding():
    f = W.facts(_d(), 1329.7)
    assert f["kr_diff"] == 300000 - 125707
    assert W.facts(_d(**NO_TOTAL), 1329.7)["kr_diff"] == 300000 - 87226
    assert "ship" not in W.flags(W.facts(_d(**NO_TOTAL), 1329.7))


def test_every_template_uses_total_and_never_says_shipping_is_extra():
    f = W.facts(_d(), 1329.7)
    for voice, posts in W.VOICES.items():
        for i, (_, tpl) in enumerate(posts):
            if not any(k in tpl for k in ("{won}", "{wonr}", "{shipline}", "{shiptail}")):
                continue
            text = W.write(f"{voice}{i}", f, "seed")
            assert "약 8만 7천" not in text and "8만 원대" not in text, text
            assert "배대지비까지" in text or "배대지비 포함" in text, text
            assert "따로" not in text and "별도" not in text and "배대지비만" not in text, text


def test_without_total_keeps_shipping_extra():
    f = W.facts(_d(**NO_TOTAL), 1329.7)
    assert "배대지비는 따로" in W.write("친구4", f, "seed")
    assert "배대지비는 별도" in W.write("국내비교0", f, "seed")


def test_tax_line_uses_total():
    f = W.facts(_d(price_current=250.0, price_list=500, krw_effective=380000, total_krw_max=420000.0), 1329.7)
    line = W._tax_line(f, "seed")
    assert "배대지비까지 약 42만" in line and "38만" not in line


def test_card_rows():
    rows = dict(TD.card_money_rows(_d()))
    assert rows["한국 도착(배대지 포함)"] == "₩105,828~125,707" and "배대지 배송비" not in rows
    taxed = dict(TD.card_money_rows(_d(price_current=250.0, krw_effective=380000)))
    assert "380,000" not in taxed["관부가세"]
    assert dict(TD.card_money_rows(_d(**NO_TOTAL)))["배대지 배송비"] == "별도"


def test_preview_warning_and_price_change():
    dr = {"deal": _d(kr_lowest_price=100000), "text": "t", "reply": "r"}
    assert "₩125,707" in tg_inbox.preview_text(dr)          # 배대지비를 넣으면 국내가보다 비싸다
    d = _d()
    tg_inbox._recalc(d)                                     # 가격이 바뀌면 예전 총액은 버린다
    assert d.get("total_krw_max") is None and d.get("total_krw_min") is None


def test_card_hides_deal_site_name():
    for d in ({"source": "dealsofamerica"}, {"source": "rss:slickdeals"}, {"store_name": "DealNews"}):
        assert TD.store_name(d) == "미국 쇼핑몰"
    assert TD.store_name({"store_name": "6pm"}) == "6pm"

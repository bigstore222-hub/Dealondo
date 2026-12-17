"""딜 상태 재확인(deal_watch.py): 파서·판정·2회 확인·알림. 네트워크 없이 돈다."""
import os, sqlite3, sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import deal_watch as dw  # noqa: E402
import store  # noqa: E402

NOW = 1_765_800_000.0


def page(avail="InStock", price="79.50", extra=""):
    return ('<html><head><title>Polo Cardigan</title><script type="application/ld+json">'
            '{"@type":"Product","name":"Polo Cardigan","offers":{"@type":"Offer","price":"%s",'
            '"priceCurrency":"USD","availability":"https://schema.org/%s"}}</script></head>'
            '<body>%s</body></html>' % (price, avail, extra))


def db():
    con = sqlite3.connect(":memory:")
    con.executescript(store.SCHEMA)
    return con


def row(url="https://www.zappos.com/p/polo-cardigan/product/1234567", price=79.5, urgency="HOT"):
    return {"url": url, "title": "Polo Cardigan", "price_current": price, "currency": "USD",
            "urgency": urgency, "stock_status": "in_stock", "country": "US"}


def feeder(*results):
    it = iter(results)
    return lambda url: next(it)


def res(status, price=79.5, signal=None):
    return dw._result(status, price, "USD", signal)


# ---- 파서 ----
def test_parse_in_stock_with_signal():
    r = dw.parse(page(extra="<span>Only 1 left</span>"))
    assert (r["status"], r["price"], r["signal"]) == (dw.AVAILABLE, 79.5, "Only 1 left")


def test_parse_sold_out_jsonld():
    assert dw.parse(page("OutOfStock"))["status"] == dw.SOLD_OUT


def test_parse_meta_fallback():
    html = ('<meta property="product:availability" content="out of stock">'
            '<meta property="og:price:amount" content="145.99">')
    r = dw.parse(html)
    assert (r["status"], r["price"]) == (dw.SOLD_OUT, 145.99)


def test_body_phrase_alone_is_not_sold_out():
    # 추천 상품·스크립트에도 'Sold out' 이 있다 — 구조화 데이터 없이는 품절로 보지 않는다
    assert dw.parse("<html><body><div>Sold out</div><script>var a='sold out'</script></body></html>")["status"] == dw.UNKNOWN


def test_large_stock_count_is_not_a_signal():
    assert dw.parse(page(extra="<span>Only 401 left</span>"))["signal"] is None


def test_signal_inside_script_ignored():
    r = dw.parse(page(extra="<script>var s='Only 2 left'</script>"))
    assert r["signal"] is None


def test_variants_any_available_is_available():
    html = ('<script type="application/ld+json">{"@type":"Product","name":"X Jacket Long","offers":['
            '{"price":"50","priceCurrency":"USD","availability":"OutOfStock"},'
            '{"price":"55","priceCurrency":"USD","availability":"InStock"}]}</script>')
    r = dw.parse(html)
    assert (r["status"], r["price"]) == (dw.AVAILABLE, 55.0)


def test_check_blocked_and_404(monkeypatch):
    monkeypatch.setattr(dw.polite, "get", lambda u: (403, "", u))
    assert dw.check("https://x.com/p")["status"] == dw.UNKNOWN          # 차단 ≠ 품절
    monkeypatch.setattr(dw.polite, "get", lambda u: (-3, "", u))
    assert dw.check("https://x.com/p")["status"] == dw.UNKNOWN          # 쉬는 중
    monkeypatch.setattr(dw.polite, "get", lambda u: (404, "", u))
    assert dw.check("https://x.com/p")["status"] == dw.ENDED


# ---- 판정 ----
def test_judge_unknown_keeps_state():
    assert dw.judge({"status": dw.SOLD_OUT, "price": 80.0}, row(), res(dw.UNKNOWN)) == (dw.SOLD_OUT, 80.0, False)


def test_judge_first_look_same_price_no_change():
    assert dw.judge({}, row(), res(dw.AVAILABLE, 79.5))[2] is False


def test_judge_price_move_needs_threshold():
    st = {"status": dw.AVAILABLE, "price": 79.5}
    assert dw.judge(st, row(), res(dw.AVAILABLE, 79.9))[2] is False      # $0.4 < $1.59(2%)
    assert dw.judge(st, row(), res(dw.AVAILABLE, 55.65)) == (dw.AVAILABLE, 55.65, True)


def test_judge_board_price_is_not_the_baseline():
    # Zappos 실측: 보드 $51.8(특정 색상) ↔ 페이지 대표가 $194.25. 첫 관측은 기준만 잡고 변동으로 보지 않는다
    assert dw.judge({}, row(price=51.8), res(dw.AVAILABLE, 194.25)) == (dw.AVAILABLE, 194.25, False)


def test_judge_price_change_does_not_repeat():
    # 프로토타입 결함: '가격변경' 상태가 다음 회차에 '구매가능'과 달라 매번 변화로 잡혔다
    st = {"status": dw.AVAILABLE, "price": 55.65}
    assert dw.judge(st, row(), res(dw.AVAILABLE, 55.65))[2] is False


def test_judge_foreign_currency_price_ignored():
    r = dw._result(dw.AVAILABLE, 12000, "JPY")
    assert dw.judge({}, row(), r) == (dw.AVAILABLE, None, False)


# ---- watch() ----
def test_sold_out_confirmed_twice_updates_row_without_alert():
    con, sent, r = db(), [], row()
    lines = dw.watch([r], con, send=lambda t, p=False: sent.append(t), now=NOW,
                     check_fn=feeder(res(dw.SOLD_OUT), res(dw.SOLD_OUT)))
    assert lines == [] and sent == []                  # 품절은 딜보드에만 반영, 알림 없음
    assert r["stock_status"] == "out_of_stock" and r["watch_status"] == "sold_out"


def test_mismatch_on_second_read_keeps_state_silent():
    con, sent, r = db(), [], row()
    lines = dw.watch([r], con, send=lambda t, p=False: sent.append(t), now=NOW,
                     check_fn=feeder(res(dw.SOLD_OUT), res(dw.AVAILABLE)))
    assert lines == [] and sent == []
    assert r["stock_status"] == "in_stock"
    assert con.execute("SELECT fail_count FROM deal_watch").fetchone()[0] == 1


def test_restock_alert_and_signal_badge():
    con, r = db(), row()
    dw.watch([r], con, now=NOW, check_fn=feeder(res(dw.SOLD_OUT), res(dw.SOLD_OUT)))
    r2 = row()                                         # 새로 수집돼 stock_status 가 초기화된 행
    lines = dw.watch([r2], con, now=NOW + 7200, check_fn=feeder(res(dw.AVAILABLE, 79.5, "Only 1 left"),
                                                                 res(dw.AVAILABLE, 79.5, "Only 1 left")))
    assert lines[0].startswith("🔔 재입고") and "Only 1 left" in lines[0]
    assert r2["stock_status"] == "low" and r2["stock_signal"] == "Only 1 left"


def test_state_reapplied_to_unchecked_rows():
    con = db()
    dw.watch([row()], con, now=NOW, check_fn=feeder(res(dw.SOLD_OUT), res(dw.SOLD_OUT)))
    r = row()
    dw.watch([r], con, now=NOW + 60, check_fn=lambda u: (_ for _ in ()).throw(AssertionError("주기 전엔 읽지 않는다")))
    assert r["stock_status"] == "out_of_stock"


def test_price_change_sets_watch_price_for_a_day(monkeypatch):
    con, r = db(), row()
    monkeypatch.setattr(dw.time, "time", lambda: NOW)
    dw.watch([r], con, now=NOW, check_fn=feeder(res(dw.AVAILABLE, 79.5)))             # 기준 잡기
    assert "watch_price" not in r
    lines = dw.watch([r], con, now=NOW + 7200, check_fn=feeder(res(dw.AVAILABLE, 99.0), res(dw.AVAILABLE, 99.0)))
    assert lines == []                                                                 # 가격 변동은 알림 없이 칩만
    assert r["watch_price"] == 99.0 and r["stock_status"] == "in_stock"
    monkeypatch.setattr(dw.time, "time", lambda: NOW + 7200 + 25 * 3600)
    dw.watch([r], con, now=NOW + 7300, check_fn=lambda u: (_ for _ in ()).throw(AssertionError("주기 전")))
    assert "watch_price" not in r                                                      # 24시간 뒤 칩이 내려간다


def test_aggregators_and_jp_not_fetched():
    rows = [row("https://slickdeals.net/f/123"), row("https://www.dealnews.com/x"), {**row(), "country": "JP"}]
    dw.watch(rows, db(), now=NOW, check_fn=lambda u: (_ for _ in ()).throw(AssertionError("읽으면 안 됨")))


def test_budget_and_priority():
    con = db()
    rows = [row(f"https://shop{i}.example.com/p/{i}") for i in range(12)]
    seen = []
    dw.watch(rows, con, now=NOW, check_fn=lambda u: seen.append(u) or res(dw.AVAILABLE))
    assert len(seen) == dw.WATCH_MAX


def test_one_host_is_capped_per_run():
    rows = [row(f"https://www.zappos.com/p/a/product/{i}00000") for i in range(12)]
    seen = []
    dw.watch(rows, db(), now=NOW, check_fn=lambda u: seen.append(u) or res(dw.AVAILABLE))
    assert len(seen) == dw.PER_HOST_MAX


def test_resting_site_is_not_counted_as_failure(monkeypatch):
    monkeypatch.setattr(dw.polite, "get", lambda u: (-3, "", u))
    assert dw.check("https://www.zappos.com/product/1")["how"] == "skip:-3"
    con, sent, r = db(), [], row(urgency="FLASH")
    t = NOW
    for _ in range(dw.ALERT_FAIL * 2):
        t += 3600 * 16
        dw.watch([r], con, send=lambda x, p=False: sent.append(x), now=t, check_fn=dw.check)
    assert not sent and con.execute("SELECT fail_count FROM deal_watch").fetchone()[0] == 0


def test_alert_names_the_failure_reason():
    con, sent, r = db(), [], row(urgency="FLASH")
    t = NOW
    for _ in range(dw.ALERT_FAIL):
        t += 3600 * 16
        dw.watch([r], con, send=lambda x, p=False: sent.append(x), now=t,
                 check_fn=lambda u: dw._result(how="HTTP 403"))
    assert "zappos.com [HTTP 403]" in sent[0]


def test_repeated_failures_back_off_and_alert_once():
    con, sent, r = db(), [], row(urgency="FLASH")
    t = NOW
    for i in range(dw.ALERT_FAIL):
        t += 3600 * 16                                  # 백오프 최대치보다 길게 건너뛴다
        dw.watch([r], con, send=lambda x, p=False: sent.append(x), now=t, check_fn=lambda u: res(dw.UNKNOWN))
    assert len(sent) == 1 and "점검 필요" in sent[0]
    assert r["stock_status"] == "in_stock"              # 실패만으로는 품절이 되지 않는다


# ---- 전용 어댑터 (2026-12-15 실측 구조를 줄여 옮긴 픽스처) ----
def state_page(stocks):
    import json
    st = {"product": {"detail": {"styles": [{"stocks": stocks}]}}}
    return "<html><script>window.__INITIAL_STATE__ = %s;</script></html>" % json.dumps(st)


def stock(on, size="5", price="$100.50"):
    return {"onHand": str(on), "size": size, "price": price, "originalPrice": "$335.00"}


def test_zappos_state_available_with_low_total():
    r = dw.parse(state_page([stock(2), stock(0, "6"), stock(1, "7")]), "https://www.6pm.com/p/x/product/1")
    assert (r["status"], r["price"], r["signal"]) == (dw.AVAILABLE, 100.5, "Only 3 left")


def test_zappos_state_all_zero_is_sold_out():
    assert dw.parse(state_page([stock(0), stock(0, "6")]), "https://www.zappos.com/product/1")["status"] == dw.SOLD_OUT


def test_zappos_state_plenty_has_no_signal():
    assert dw.parse(state_page([stock(40), stock(30, "6")]), "https://www.zappos.com/product/1")["signal"] is None


def test_zappos_without_state_falls_back_to_jsonld():
    assert dw.parse(page("OutOfStock"), "https://www.zappos.com/product/1")["status"] == dw.SOLD_OUT


def test_amazon_buybox_and_unavailable():
    ok = '<div id="add-to-cart-button"></div><span class="priceToPay"><span class="a-offscreen">$119.99</span></span>'
    r = dw.parse(ok, "https://www.amazon.com/dp/B0FMS77LZ5")
    assert (r["status"], r["price"]) == (dw.AVAILABLE, 119.99)
    assert dw.parse("<span>Currently unavailable.</span>", "https://www.amazon.com/dp/B0")["status"] == dw.SOLD_OUT
    assert dw.parse("<title>Robot Check</title>", "https://www.amazon.com/dp/B0")["status"] == dw.UNKNOWN


def group_page(*avail):
    import json
    v = [{"@type": "Product", "offers": {"@type": "Offer", "availability": "http://schema.org/" + a,
                                         "price": "56.00", "priceCurrency": "USD"}} for a in avail]
    return ('<script type="application/ld+json">%s</script>'
            % json.dumps({"@type": "ProductGroup", "name": "Jabbar Low", "hasVariant": v}))


def test_product_group_any_variant_in_stock():
    r = dw.parse(group_page("OutOfStock", "InStock"), "https://www.endclothing.com/en-kr/products/x")
    assert (r["status"], r["price"]) == (dw.AVAILABLE, 56.0)
    assert dw.parse(group_page("OutOfStock", "OutOfStock"), "u")["status"] == dw.SOLD_OUT


def test_imperva_challenge_page_is_unknown():
    html = "<html><head><title></title></head><body><script>window['istlWasHere'] = true;</script></body></html>"
    assert dw.parse(html, "https://www.nordstromrack.com/s/x/1")["status"] == dw.UNKNOWN


def shopify_get(variants, status=200):
    import json
    return lambda u, **k: (status, json.dumps({"variants": variants}) if status == 200 else "", u)


def test_shopify_js(monkeypatch):
    seen = []
    def get(u, **k):
        seen.append(u)
        return shopify_get([{"available": False, "price": 9900}, {"available": True, "price": 5500}])(u)
    monkeypatch.setattr(dw.polite, "get", get)
    r = dw.check("https://shop.simon.com/products/coach-jacket?variant=1&utm=x")
    assert (r["status"], r["price"]) == (dw.AVAILABLE, 55.0)
    assert seen == ["https://shop.simon.com/products/coach-jacket.js"]


def test_shopify_all_unavailable_sold_out(monkeypatch):
    monkeypatch.setattr(dw.polite, "get", shopify_get([{"available": False, "price": 100}]))
    assert dw.check("https://x.com/products/a")["status"] == dw.SOLD_OUT


def test_non_shopify_products_path_falls_through_to_page(monkeypatch):
    calls = []
    def get(u, **k):
        calls.append(u)
        return (404, "", u) if u.endswith(".js") else (200, page("InStock"), u)
    monkeypatch.setattr(dw.polite, "get", get)
    assert dw.check("https://x.com/products/a")["status"] == dw.AVAILABLE and len(calls) == 2


def test_unknown_currency_price_far_off_is_ignored():
    # endclothing 처럼 .js 가 통화를 안 주고 지역 통화(KRW)로 오면 가격 변동으로 보지 않는다
    r = dw._result(dw.AVAILABLE, 58000.0, None)
    assert dw.judge({}, row(price=42.0), r) == (dw.AVAILABLE, None, False)


# ---- 6pm 품절 리다이렉트 · 노드스트롬랙 목록 기반 ----
def test_oos_redirect_is_sold_out(monkeypatch):
    monkeypatch.setattr(dw.polite, "get", lambda u: (200, "<html>search</html>", "https://www.6pm.com/search?oosRedirected=true&term=x"))
    assert dw.check("https://www.6pm.com/product/1")["status"] == dw.SOLD_OUT


def test_nordstromrack_uses_listing_not_product_page(monkeypatch):
    monkeypatch.setattr(dw.wa, "_listing_cache", {"nordstromrack.com": {"/s/a-b/1": 49.9}})
    monkeypatch.setattr(dw.polite, "get", lambda u: (_ for _ in ()).throw(AssertionError("상품 페이지는 읽지 않는다")))
    r = dw.check("https://www.nordstromrack.com/s/a-b/1?x=1")
    assert (r["status"], r["price"]) == (dw.AVAILABLE, 49.9)
    assert dw.check("https://www.nordstromrack.com/s/gone/2")["status"] == dw.UNKNOWN   # 목록에 없다고 품절로 단정하지 않는다


def test_blind_host_failures_do_not_alert():
    con, sent, r = db(), [], row(urgency="FLASH", url="https://www.nordstromrack.com/s/x/9")
    t = NOW
    for _ in range(dw.ALERT_FAIL):
        t += 3600 * 16
        dw.watch([r], con, send=lambda x, p=False: sent.append(x), now=t, check_fn=lambda u: res(dw.UNKNOWN))
    assert not sent

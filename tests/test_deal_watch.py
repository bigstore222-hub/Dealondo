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
    assert dw.judge({}, row(), res(dw.AVAILABLE, 79.9))[2] is False      # $0.4 < $1.59(2%)
    assert dw.judge({}, row(), res(dw.AVAILABLE, 55.65)) == (dw.AVAILABLE, 55.65, True)


def test_judge_price_change_does_not_repeat():
    # 프로토타입 결함: '가격변경' 상태가 다음 회차에 '구매가능'과 달라 매번 변화로 잡혔다
    st = {"status": dw.AVAILABLE, "price": 55.65}
    assert dw.judge(st, row(), res(dw.AVAILABLE, 55.65))[2] is False


def test_judge_foreign_currency_price_ignored():
    r = dw._result(dw.AVAILABLE, 12000, "JPY")
    assert dw.judge({}, row(), r) == (dw.AVAILABLE, None, False)


# ---- watch() ----
def test_sold_out_confirmed_twice_updates_row_and_alerts():
    con, sent, r = db(), [], row()
    lines = dw.watch([r], con, send=lambda t, p=False: sent.append(t), now=NOW,
                     check_fn=feeder(res(dw.SOLD_OUT), res(dw.SOLD_OUT)))
    assert len(lines) == 1 and "구매가능 → 품절" in lines[0] and len(sent) == 1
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


def test_price_change_sets_watch_price():
    con, r = db(), row()
    dw.watch([r], con, now=NOW, check_fn=feeder(res(dw.AVAILABLE, 99.0), res(dw.AVAILABLE, 99.0)))
    assert r["watch_price"] == 99.0 and r["stock_status"] == "in_stock"


def test_aggregators_and_jp_not_fetched():
    rows = [row("https://slickdeals.net/f/123"), row("https://www.dealnews.com/x"), {**row(), "country": "JP"}]
    dw.watch(rows, db(), now=NOW, check_fn=lambda u: (_ for _ in ()).throw(AssertionError("읽으면 안 됨")))


def test_budget_and_priority():
    con = db()
    rows = [row(f"https://www.zappos.com/p/a/product/{i}00000") for i in range(12)]
    seen = []
    dw.watch(rows, con, now=NOW, check_fn=lambda u: seen.append(u) or res(dw.AVAILABLE))
    assert len(seen) == dw.WATCH_MAX


def test_repeated_failures_back_off_and_alert_once():
    con, sent, r = db(), [], row(urgency="FLASH")
    t = NOW
    for i in range(dw.ALERT_FAIL):
        t += 3600 * 16                                  # 백오프 최대치보다 길게 건너뛴다
        dw.watch([r], con, send=lambda x, p=False: sent.append(x), now=t, check_fn=lambda u: res(dw.UNKNOWN))
    assert len(sent) == 1 and "점검 필요" in sent[0]
    assert r["stock_status"] == "in_stock"              # 실패만으로는 품절이 되지 않는다

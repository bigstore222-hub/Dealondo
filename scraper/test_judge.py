"""2단계 판정 규칙 테스트 — 네트워크 없이 돈다(설계 dealondo-landed-judge 2-7).

실행: python -m pytest scraper/test_judge.py -q
"""
import sqlite3
import unittest
from unittest import mock

import filter_engine as fe
import kr_price
import product_page
from filter_engine import Deal


def deal(**kw):
    base = dict(source="t", source_tier="T1", url="https://www.zappos.com/p/1", title="Polo shirt",
                category="premium_fashion", price_current=50.0, price_list=200.0,
                total_krw_min=80000.0, total_krw_max=90000.0, duty_free_status="under", cost_basis="category_default")
    base.update(kw)
    return Deal(**base)


def db():
    import store
    c = sqlite3.connect(":memory:")
    c.executescript(store.SCHEMA)
    return c


class Judge(unittest.TestCase):
    def setUp(self):
        self.lookup = mock.patch("kr_price.lookup", return_value=None).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict("os.environ", {"JUDGE_V2": "0"}).start()

    def test_b_only(self):
        self.assertEqual(fe.judge(deal(), db()), (True, "B", ""))
        self.lookup.assert_not_called()                       # B 통과면 국내가 조회 안 함

    def test_a_only(self):
        self.lookup.return_value = {"price_krw": 400000, "source": "danawa", "title": "SONY WH-1000XM5", "checked_at": "x"}
        d = deal(title="Sony WH-1000XM5 Headphones", brand="Sony", price_list=None, total_krw_max=230000.0)
        self.assertEqual(fe.judge(d, db()), (True, "A", ""))
        self.assertEqual((d.model_code, d.model_code_source, d.kr_price_source), ("WH-1000XM5", "title_regex", "danawa"))
        self.assertIsNone(d.kr_lowest_price)                  # V2=0: H2 하드필터 입력은 건드리지 않음

    def test_both_fail(self):
        self.lookup.return_value = {"price_krw": 300000, "source": "enuri", "title": "x", "checked_at": "x"}
        d = deal(title="Sony WH-1000XM5", brand="Sony", price_list=None, total_krw_max=230000.0)
        self.assertEqual(fe.judge(d, db()), (False, "", "ab_fail"))

    def test_fit_reject_beats_a_and_b(self):
        d = deal(title="Anker power bank 20000mAh")
        self.assertEqual(fe.judge(d, db()), (False, "", "fit_reject"))
        self.assertIn("battery_only", d.fit_tags)

    def test_fit_warn_only_tags(self):
        d = deal(title="Graco stroller")
        self.assertTrue(fe.judge(d, db())[0])
        self.assertIn("bulky_warn", d.fit_tags)

    def test_list_clearance_excluded_uses_150(self):
        d = deal(title="Vitamin D3 supplements", price_current=170.0, price_list=400.0)
        self.assertEqual(fe.judge(d, None), (False, "", "ab_fail"))
        self.assertEqual(d.duty_free_status, "over")

    def test_straddle_fails_b(self):
        self.assertEqual(fe.judge(deal(duty_free_status="straddle"), db())[2], "ab_fail")

    def test_no_kr_price_means_a_false(self):
        d = deal(title="Sony WH-1000XM5", brand="Sony", price_list=None)
        self.assertEqual(fe.judge(d, db()), (False, "", "ab_fail"))

    def test_empty_category_still_looks_up_kr_price(self):
        d = deal(title="JBL Professional AC299 Two-Way speaker", brand="", category="", duty_free_status="over")
        fe.judge(d, db())
        self.assertEqual(self.lookup.call_args.args[1], "AC299")
        self.assertEqual((d.model_code, d.category), ("AC299", ""))    # 카테고리 확정은 채점 단계 몫

    def test_cost_states(self):
        self.assertEqual(fe.judge(deal(total_krw_max=None), db())[2], "cost_unavailable")
        self.assertEqual(fe.judge(deal(reject_code="cost_error"), db())[2], "cost_error")

    def test_one_error_does_not_stop_batch(self):
        a, b = deal(), deal()
        real = fe.judge
        with mock.patch.object(fe, "judge", side_effect=[RuntimeError("x"), real(b, None)]):
            self.assertEqual(fe.judge_all([a, b]), 1)
        self.assertEqual((a.reject_code, a.v2_publish), ("cost_error", False))
        self.assertEqual((b.pass_reason, b.v2_publish), ("B", True))

    def test_v2_switch(self):
        d = deal(score=10, passed_hard_filter=False)
        fe.judge_all([d])
        self.assertFalse(fe.should_publish(d))                # V2=0: 기존 점수 기준 그대로
        with mock.patch.dict("os.environ", {"JUDGE_V2": "1"}):
            self.assertTrue(fe.should_publish(d))
        e = deal(score=90, passed_hard_filter=True, total_krw_max=None)
        fe.judge_all([e])
        self.assertTrue(fe.should_publish(e))
        with mock.patch.dict("os.environ", {"JUDGE_V2": "1"}):
            self.assertFalse(fe.should_publish(e))


class ModelCode(unittest.TestCase):
    def test_title_regex(self):
        self.assertEqual(kr_price.resolve_model_code(deal(title="Sony WH-1000XM5 Wireless", brand="Sony")),
                         ("WH-1000XM5", "title_regex"))
        self.assertEqual(kr_price.resolve_model_code(deal(title="Samsung Galaxy S24 Ultra SM-S928 256GB", brand="")),
                         ("SM-S928", "title_regex"))
        self.assertEqual(kr_price.resolve_model_code(deal(title="Nike shirt")), (None, ""))

    def test_jsonld_wins(self):
        d = deal(title="Sony WH-1000XM5", brand="Sony", model_code="WH1000XM5/B", model_code_source="jsonld")
        self.assertEqual(kr_price.resolve_model_code(d), ("WH1000XM5/B", "jsonld"))

    def test_product_page_jsonld(self):
        html = ('<script type="application/ld+json">{"@type":"Product","name":"Sony WH-1000XM5","mpn":"",'
                '"gtin13":"4548736132597","offers":{"price":"299.99"}}</script>')
        self.assertEqual(product_page._from_html(html)["model_code"], "4548736132597")


class KrPrice(unittest.TestCase):
    ENURI = ('<script type="application/ld+json">{"itemListElement":['
             '{"item":{"name":"스코코 SONY WH-1000XM5 보호필름","offers":{"lowPrice":7800}}},'
             '{"item":{"name":"SONY WH-1000XM5","offers":{"lowPrice":378470}}}]}</script>')

    def setUp(self):
        kr_price.new_run()
        mock.patch.object(kr_price, "_gap").start()
        self.addCleanup(mock.patch.stopall)

    def test_pick_skips_accessory_and_other_codes(self):
        self.assertEqual(kr_price.pick(kr_price._parse_enuri(self.ENURI), "WH-1000XM5"), ("SONY WH-1000XM5", 378470))
        self.assertIsNone(kr_price.pick([("SONY WH-1000XM4", 300000)], "WH-1000XM5"))

    def test_no_match_is_not_parser_breakage(self):
        """일치 상품 없음·검색 결과 없음은 idle(연속 0건 경보 제외), 아무것도 못 읽은 페이지만 경보 대상."""
        con = db()
        for code, body, idle in (("SM-S928", self.ENURI, True),
                                 ("SM-S929", "<div>검색결과가 없습니다.</div>", True),
                                 ("SM-S930", "<html>바뀐 구조</html>", False)):
            con.execute("DELETE FROM source_run")
            with mock.patch("polite.get", return_value=(200, body, "")):
                kr_price.lookup(con, code)
            errs = [e for (e,) in con.execute("SELECT error FROM source_run WHERE source='kr_price:enuri'")]
            self.assertEqual([e.startswith("idle") for e in errs], [idle], code)

    def test_parse_danawa_payload(self):
        body = r'[{\"productSeq\":\"1\",\"productName\":\"SONY <b>WH-1000XM5</b>\",\"minPrice\":392910}]'
        self.assertEqual(kr_price._parse_danawa(body), [("SONY WH-1000XM5", 392910)])

    def test_lookup_falls_through_and_caches(self):
        con = db()
        calls = []

        def get(url):
            calls.append(url)
            return (200, "<html></html>", url) if "danawa" in url else (200, self.ENURI, url)
        with mock.patch("polite.get", side_effect=get):
            r = kr_price.lookup(con, "WH-1000XM5")
            self.assertEqual((r["price_krw"], r["source"]), (378470, "enuri"))
            r2 = kr_price.lookup(con, "wh-1000xm5")            # 7일 캐시(다나와 '없음'도 캐시)
        self.assertEqual(len(calls), 2)
        self.assertEqual(r2["checked_at"], "cache")

    def test_blocked_logged_not_cached_and_budget(self):
        con = db()
        with mock.patch("polite.get", return_value=(403, "", "u")):
            self.assertIsNone(kr_price.lookup(con, "SM-S928"))
        self.assertEqual(con.execute("SELECT count(*) FROM kr_price_cache").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT source, error FROM source_run").fetchall(),
                         [("kr_price:danawa", "blocked"), ("kr_price:enuri", "blocked")])
        kr_price._run["n"] = kr_price.MAX_PER_RUN
        with mock.patch("polite.get") as g:
            self.assertIsNone(kr_price.lookup(con, "SM-S928"))
            g.assert_not_called()


if __name__ == "__main__":
    unittest.main()

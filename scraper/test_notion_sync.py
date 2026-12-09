"""notion_sync 테스트 — 노션 API는 mock, 네트워크 없이 돈다.

실행: cd scraper && python -m unittest test_notion_sync -v
"""
import unittest
from unittest import mock

import notion_sync as NS

MAP = NS._load_map()
DB_PROPS = {"상품명": {"type": "title"}, "구매처": {"type": "select"}, "총지출액": {"type": "number"},
            "배송비": {"type": "number"}, "딜등급": {"type": "select"}, "링크": {"type": "url"},
            "엉뚱한속성": {"type": "checkbox"}}


class Pure(unittest.TestCase):
    def test_extract_value(self):
        self.assertEqual(NS.extract_value({"type": "title", "title": [{"plain_text": "a"}, {"plain_text": "b"}]}), "ab")
        self.assertEqual(NS.extract_value({"type": "number", "number": 0}), 0)
        self.assertIsNone(NS.extract_value({"type": "select", "select": None}))
        self.assertEqual(NS.extract_value({"type": "formula", "formula": {"type": "number", "number": 5}}), 5)
        self.assertEqual(NS.extract_value({"type": "date", "date": {"start": "2026-12-09"}}), "2026-12-09")
        self.assertIsNone(NS.extract_value(None))

    def test_resolve_and_build(self):
        r = NS.resolve_schema(DB_PROPS, MAP["property_aliases"])
        self.assertEqual(r["item_name"], {"actual_name": "상품명", "type": "title"})
        props = NS.build_properties(r, {"item_name": "x", "total_landed_krw": "123", "url": "https://u",
                                        "customs_krw": 5, "shipping_krw": None})
        self.assertEqual(props["총지출액"], {"number": 123.0})
        self.assertEqual(props["링크"], {"url": "https://u"})
        self.assertNotIn("배송비", props)          # None 은 건너뜀
        self.assertEqual(len(props), 3)            # customs_krw 는 DB에 없음

    def test_deal_to_values_adds_proxy_shipping_only(self):
        proxy = {"title": "t", "url": "u", "urgency": "HOT", "krw_effective": 100000,
                 "signals": {"landed": {"platform": "macys", "direct": False, "ship_krw": 18000, "tax_krw": 0}}}
        direct = {"title": "t", "url": "u", "urgency": "STEADY", "krw_effective": 100000,
                  "signals": {"landed": {"platform": "endclothing", "direct": True, "ship_krw": 22000}}}
        self.assertEqual(NS.deal_to_values(proxy)["total_landed_krw"], 118000)
        self.assertEqual(NS.deal_to_values(direct)["total_landed_krw"], 100000)
        self.assertEqual(NS.deal_to_values(proxy)["deal_grade"], NS.GRADE_HOT)
        self.assertEqual(NS.deal_to_values(direct)["deal_grade"], NS.GRADE_NORMAL)

    def test_select_deals(self):
        deals = [{"url": "a", "passed_hard_filter": True, "urgency": "HOT", "score": 1},
                 {"url": "b", "passed_hard_filter": True, "urgency": "FLASH", "score": 9},
                 {"url": "c", "passed_hard_filter": True, "urgency": "STEADY", "score": 99},
                 {"url": "d", "passed_hard_filter": False, "urgency": "HOT", "score": 99}]
        self.assertEqual([d["url"] for d in NS.select_deals(deals, 5)], ["b", "a"])

    def test_normalize_archive(self):
        r = NS.normalize_archive_record({"item_name": "x", "platform": "어딘가몰", "paid_krw": 100,
                                         "shipping_krw": 10, "total_landed_krw": None}, MAP)
        self.assertIsNone(r["platform_id"])         # 예전엔 조용히 amazon_us
        self.assertEqual(r["actual_total_krw"], 110)
        r2 = NS.normalize_archive_record({"item_name": "x", "platform": "엔드클로딩 앱", "total_landed_krw": 5}, MAP)
        self.assertEqual(r2["platform_id"], "endclothing")
        self.assertIsNone(NS.normalize_archive_record({"item_name": "", "total_landed_krw": 5}, MAP))

    def test_historical_low_requires_all_tokens(self):
        recs = [{"item_name": "Barbour Bedale Jacket", "actual_total_krw": 400000},
                {"item_name": "Barbour Socks", "actual_total_krw": 20000}]
        self.assertEqual(NS.historical_low(recs, ["barbour", "bedale"]), 400000)
        self.assertIsNone(NS.historical_low(recs, ["x"]))


class Upsert(unittest.TestCase):
    def _fake(self, existing):
        calls = []

        def fake(token, method, path, body=None, retries=3):
            calls.append((method, path))
            if method == "GET":
                return {"properties": DB_PROPS}
            if path.endswith("/query"):
                return {"results": [{"id": "page-1"}] if existing else []}
            return {"id": "new-page"}
        return fake, calls

    def test_existing_url_is_patched_not_duplicated(self):
        fake, calls = self._fake(existing=True)
        with mock.patch.object(NS, "_request", side_effect=fake):
            pid = NS.NotionSync("tok", MAP).upsert_deal("db", {"title": "t", "url": "https://u", "urgency": "HOT"})
        self.assertEqual(pid, "page-1")
        self.assertIn(("PATCH", "/pages/page-1"), calls)
        self.assertNotIn(("POST", "/pages"), calls)

    def test_new_url_is_created(self):
        fake, calls = self._fake(existing=False)
        with mock.patch.object(NS, "_request", side_effect=fake):
            pid = NS.NotionSync("tok", MAP).upsert_deal("db", {"title": "t", "url": "https://u"})
        self.assertEqual(pid, "new-page")
        self.assertEqual(sum(1 for c in calls if c[0] == "GET"), 1)   # 스키마 조회는 한 번만

    def test_push_without_token_is_noop(self):
        with mock.patch.dict("os.environ", {"NOTION_TOKEN": "", "NOTION_DEALONDO_DB_ID": ""}), \
             mock.patch.object(NS, "_request") as req:
            self.assertEqual(NS.cmd_push(5, dry_run=False), 0)
            req.assert_not_called()

class ReviewFixes(unittest.TestCase):
    def test_select_strips_commas(self):
        r = NS.resolve_schema(DB_PROPS, MAP["property_aliases"])
        self.assertEqual(NS.build_properties(r, {"platform": "a,b"})["구매처"], {"select": {"name": "a b"}})

    def test_it_category_word_match_only(self):
        r = NS.normalize_archive_record({"item_name": "x", "category": "OUTFIT", "total_landed_krw": 1}, MAP)
        self.assertIsNone(r["category"])
        r = NS.normalize_archive_record({"item_name": "x", "category": "IT 기기", "total_landed_krw": 1}, MAP)
        self.assertEqual(r["category"], "electronics_audio")

    def test_no_url_property_refuses_to_create_duplicates(self):
        props = {k: v for k, v in DB_PROPS.items() if k != "링크"}
        with mock.patch.object(NS, "_request", return_value={"properties": props}):
            with self.assertRaises(NS.NotionError):
                NS.NotionSync("tok", MAP).upsert_deal("db", {"title": "t", "url": "u"})

    def test_one_bad_deal_does_not_stop_run(self):
        deals = {"deals": [{"url": "a", "passed_hard_filter": True, "urgency": "HOT", "score": 2},
                           {"url": "b", "passed_hard_filter": True, "urgency": "HOT", "score": 1}]}
        seen = []

        def upsert(self, db, d):
            seen.append(d["url"])
            if d["url"] == "a":
                raise KeyError("boom")
            return "ok"
        with mock.patch.dict("os.environ", {"NOTION_TOKEN": "t", "NOTION_DEALONDO_DB_ID": "db"}),              mock.patch.object(NS.DEALS_JSON.__class__, "read_text", return_value=__import__("json").dumps(deals)),              mock.patch.object(NS.NotionSync, "upsert_deal", upsert):
            self.assertEqual(NS.cmd_push(5, dry_run=False), 0)
        self.assertEqual(seen, ["a", "b"])

    def test_timeout_becomes_notion_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("slow")), mock.patch("time.sleep"):
            with self.assertRaises(NS.NotionError):
                NS._request("t", "GET", "/x", retries=1)


if __name__ == "__main__":
    unittest.main()

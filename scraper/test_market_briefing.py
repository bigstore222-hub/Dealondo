import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import market_briefing as MB
import store

DOC = {"fx_usd_krw": 1400.0, "fx_jpy_krw": 9.1, "deals": [
    {"id": "a1", "title": "Sony WH-1000XM5", "title_kr": "소니 헤드폰", "krw_effective": 300000, "score": 90,
     "badge": "관측 최저 (2026-12-04 이후 14일 중)", "kr_lowest_price": 380000},
    {"id": "b2", "title": "Soldout", "krw_effective": 1000, "badge": "관측 최저 (x)", "stock_status": "out_of_stock"},
    {"id": "c3", "title": "Plain", "krw_effective": 50000, "badge": "이력 부족", "kr_lowest_price": 60000},
]}
NOW = datetime(2026, 12, 18, 0, 30, tzinfo=timezone.utc)          # KST 09:30


class BriefingTest(unittest.TestCase):
    def _con(self):
        con = sqlite3.connect(":memory:")
        con.executescript(store.SCHEMA)
        return con

    def test_text_sections(self):
        t = MB.briefing_text(DOC, NOW)
        self.assertIn("USD 1,400.0원", t)
        self.assertIn("JPY 100엔 910원", t)
        self.assertIn("소니 헤드폰", t)
        self.assertNotIn("Soldout", t)                      # 품절 제외
        self.assertIn("−80,000원", t)                        # 차익 380000-300000
        self.assertNotIn("Plain", t)                        # 차익 3만 미만·배지 없음

    def test_empty_sections(self):
        t = MB.briefing_text({"deals": []}, NOW)
        self.assertIn("해당 딜이 없어요", t)
        self.assertNotIn("차익 TOP", t)

    def test_due_and_once_per_day(self):
        con = self._con()
        self.assertIsNone(MB.due(con, datetime(2026, 12, 17, 23, 59, tzinfo=timezone.utc)))      # KST 08:59
        self.assertEqual(MB.due(con, NOW), "market:2026-12-18")
        p = Path(tempfile.mkdtemp()) / "deals.json"
        p.write_text(json.dumps(DOC), encoding="utf-8")
        sent = []
        os.environ["MARKET_BRIEFING"] = "1"
        try:
            self.assertEqual(MB.maybe_send(con, NOW, send=lambda t: sent.append(t) or True, path=p), "market:2026-12-18")
            self.assertIsNone(MB.maybe_send(con, NOW, send=lambda t: sent.append(t) or True, path=p))
            self.assertEqual(len(sent), 1)
            os.environ["MARKET_BRIEFING"] = "0"
            con.execute("DELETE FROM health_alert")
            self.assertIsNone(MB.maybe_send(con, NOW, send=lambda t: sent.append(t) or True, path=p))   # 기본 꺼짐
        finally:
            os.environ.pop("MARKET_BRIEFING", None)

    def test_failed_send_retries(self):
        con = self._con()
        p = Path(tempfile.mkdtemp()) / "deals.json"
        p.write_text(json.dumps(DOC), encoding="utf-8")
        os.environ["MARKET_BRIEFING"] = "1"
        try:
            self.assertIsNone(MB.maybe_send(con, NOW, send=lambda t: False, path=p))
            self.assertEqual(MB.due(con, NOW), "market:2026-12-18")        # 실패는 기록하지 않아 다시 시도
        finally:
            os.environ.pop("MARKET_BRIEFING", None)


if __name__ == "__main__":
    unittest.main()

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import store
import watch as W

DEALS = [
    {"id": "a1", "title": "Sony WH-1000XM5", "title_kr": "소니 헤드폰", "brand": "Sony", "krw_effective": 280000},
    {"id": "b2", "title": "Sony Speaker", "brand": "Sony", "krw_effective": 90000},
    {"id": "c3", "title": "Sony WH-1000XM4", "title_kr": "소니 헤드폰", "krw_effective": 250000, "stock_status": "out_of_stock"},
]


def con():
    c = sqlite3.connect(":memory:")
    c.executescript(store.SCHEMA)
    return c


class WatchTest(unittest.TestCase):
    def test_commands(self):
        c = con()
        self.assertIn("#1", W.reply_for(c, "10", "/watch 소니 헤드폰 300,000원"))
        self.assertIn("형식", W.reply_for(c, "10", "/watch 소니"))
        self.assertIn("소니 헤드폰 ≤ 300,000원", W.reply_for(c, "10", "/watchlist"))
        self.assertIn("그 번호의 조건이 없어요", W.reply_for(c, "11", "/unwatch 1"))          # 남의 조건은 못 지운다
        self.assertEqual(W.reply_for(c, "10", "/unwatch 1"), "삭제했어요.")
        self.assertEqual(W.reply_for(c, "10", "그냥 말"), "")

    def test_limits_and_stop(self):
        c = con()
        for i in range(W.MAX_RULES_PER_CHAT):
            W.reply_for(c, "10", f"/watch 키워드{i} 10000")
        self.assertIn("최대", W.reply_for(c, "10", "/watch 하나더 10000"))
        W.reply_for(c, "10", "/stop")
        self.assertEqual(c.execute("SELECT COUNT(*) FROM watch_rules").fetchone()[0], 0)

    def test_match_rules(self):
        self.assertTrue(W.matches("소니 헤드폰", 300000, DEALS[0]))
        self.assertTrue(W.matches("sony xm5", 300000, DEALS[0]))
        self.assertFalse(W.matches("소니 헤드폰", 200000, DEALS[0]))      # 상한 초과
        self.assertFalse(W.matches("소니 헤드폰", 300000, DEALS[1]))      # 키워드 하나 없음
        self.assertFalse(W.matches("소니 헤드폰", 300000, DEALS[2]))      # 품절

    def test_alert_once_and_realert_on_drop(self):
        c = con()
        W.reply_for(c, "10", "/watch 소니 헤드폰 300000")
        sent = []
        send = lambda chat, t: sent.append((chat, t)) or True
        self.assertEqual(W.run_matches(c, DEALS, send), 1)
        self.assertEqual(W.run_matches(c, DEALS, send), 0)                       # 같은 딜 반복 알림 없음
        cheaper = [dict(DEALS[0], krw_effective=250000)]
        self.assertEqual(W.run_matches(c, cheaper, send), 1)                     # 5% 이상 하락 → 다시
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0][0], "10")

    def test_failed_send_not_recorded(self):
        c = con()
        W.reply_for(c, "10", "/watch 소니 헤드폰 300000")
        self.assertEqual(W.run_matches(c, DEALS, lambda chat, t: False), 0)
        self.assertEqual(W.run_matches(c, DEALS, lambda chat, t: True), 1)

    def test_off_without_token_and_private_only(self):
        c = con()
        self.assertEqual(W.maybe_run(c, token=""), {})
        p = Path(tempfile.mkdtemp()) / "deals.json"
        p.write_text(json.dumps({"deals": DEALS}), encoding="utf-8")

        def api(method, **kw):
            if method == "getUpdates":
                self.assertNotIn("timeout", kw)                              # _api 의 접속 제한 시간(0이면 연결 실패)
                return [{"update_id": 5, "message": {"chat": {"id": 10, "type": "private"}, "text": "/watch 소니 헤드폰 300000"}},
                        {"update_id": 6, "message": {"chat": {"id": -99, "type": "group"}, "text": "/watch 소니 헤드폰 300000"}}]
            return True
        out = W.maybe_run(c, token="x", path=p, api=api)
        self.assertEqual(out["commands"], 1)                                     # 그룹 명령은 무시
        self.assertEqual(c.execute("SELECT COUNT(*) FROM watch_rules").fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT v FROM watch_state WHERE k='offset'").fetchone()[0], "7")
        self.assertEqual(out["alerts"], 1)


if __name__ == "__main__":
    unittest.main()

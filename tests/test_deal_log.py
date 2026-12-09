"""deal_log 기록·갱신·백필 검사. 실행: python tests/test_deal_log.py"""
import os, sqlite3, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import deal_log as DL


def con():
    c = sqlite3.connect(":memory:"); DL.ensure(c); return c


D = lambda **k: {"source": "zappos.com", "url": "https://z.com/p/1?utm=a", "title": "Sandal", "brand": "X",
                 "price_current": 50.0, "score": 70, "urgency": "HOT", "passed_hard_filter": True, **k}


def test_upsert_tracks_range_and_best_urgency():
    c = con()
    DL.log_deals(c, [D()]); DL.log_deals(c, [D(price_current=40.0, score=90, urgency="FLASH")])
    DL.log_deals(c, [D(price_current=60.0, score=50, urgency="STEADY")])
    r = c.execute("SELECT price_min,price_max,score_max,urgency_best,urgency_last,seen_count FROM deal_log").fetchone()
    assert r == (40.0, 60.0, 90, "FLASH", "STEADY", 3), r
    assert c.execute("SELECT COUNT(*) FROM deal_log").fetchone()[0] == 1     # 추적 파라미터 달라도 같은 딜


def test_obs_only_on_change():
    c = con()
    DL.log_deals(c, [D()]); DL.log_deals(c, [D()]); DL.log_deals(c, [D(score=75)])
    assert c.execute("SELECT COUNT(*) FROM deal_obs").fetchone()[0] == 2


def test_hard_reject_stage_and_failure_safe():
    c = con()
    DL.log_deals(c, [D(urgency="", passed_hard_filter=False, reject_reason="H1")])
    assert c.execute("SELECT stage FROM deal_log").fetchone()[0] == "hard_reject"
    assert DL.log_deals(sqlite3.connect(":memory:"), [None]) == 0           # 테이블 없고 잘못된 입력이어도 예외 없음


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k)

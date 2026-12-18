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


def test_ensure_adds_judge_columns_to_old_db():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE deal_log (deal_key TEXT PRIMARY KEY, source TEXT, title TEXT, first_seen TEXT)")          # 컬럼 추가 전 DB
    c.execute("INSERT INTO deal_log(deal_key, title) VALUES ('k', 't')")
    DL.ensure(c); DL.ensure(c)                                                          # 두 번 불러도 안전
    cols = {r[1] for r in c.execute("PRAGMA table_info(deal_log)")}
    assert set(DL._ADDED_COLUMNS) <= cols, cols
    assert c.execute("SELECT title, reject_code FROM deal_log").fetchone() == ("t", None)


from datetime import datetime, timezone, timedelta

NOW = datetime(2026, 12, 20, 3, 0, tzinfo=timezone.utc)          # KST 12-20 12:00


def _seed(c, days_ago, n, price_min=40.0, origins=("git", "live"), price_max=60.0):
    """deal_log 1행 + deal_obs 행(origin 별 1개)을 직접 만든다."""
    first = (NOW - timedelta(days=days_ago)).isoformat()
    c.execute("INSERT INTO deal_log(deal_key, first_seen, last_seen, seen_count, price_min, price_max) VALUES ('k',?,?,?,?,?)",
              (first, NOW.isoformat(), n, price_min, price_max))
    for o in origins:
        c.execute("INSERT INTO deal_obs(deal_key, at, price, origin) VALUES ('k', ?, 40.0, ?)", (first, o))


def test_badge_n_and_d_boundaries():
    for days, n, want in [(14, 3, "관측 최저"), (13, 3, "이력 부족"), (14, 2, "이력 부족"), (30, 50, "관측 최저")]:
        c = con(); _seed(c, days, n)
        b, got_n = DL.badge_for(c, "k", 40.0, now=NOW)
        assert b.startswith(want) and got_n == n, (days, n, b)


def test_badge_needs_live_row():
    c = con(); _seed(c, 60, 200, origins=("git",))
    assert DL.badge_for(c, "k", 10.0, now=NOW) == ("이력 부족", 200)


def test_badge_empty_when_not_lowest_and_unknown_deal():
    c = con(); _seed(c, 30, 5)
    assert DL.badge_for(c, "k", 41.0, now=NOW) == ("", 5)
    assert DL.badge_for(c, "nope", 1.0, now=NOW) == ("이력 부족", 0)


def test_badge_text_uses_first_seen_kst_date():
    c = con()
    c.execute("INSERT INTO deal_log(deal_key, first_seen, seen_count, price_min, price_max) VALUES ('k','2026-11-30T16:00:00+00:00',4,40,55)")
    c.execute("INSERT INTO deal_obs(deal_key, at, origin) VALUES ('k','2026-12-01','live')")
    assert DL.badge_for(c, "k", 40.0, now=NOW)[0] == "관측 최저 (2026-12-01 이후 19일 중)"   # UTC 11-30 16시 = KST 12-01


def test_badge_needs_price_change():
    c = con(); _seed(c, 140, 1858, price_min=2.56, price_max=2.56)       # 몇 달째 같은 값인 상시 딜
    assert DL.badge_for(c, "k", 2.56, now=NOW) == ("", 1858)
    assert DL.badge_for(c, "k", 2.0, now=NOW)[0].startswith("관측 최저")  # 그보다 내려가면 단다
    c = con(); _seed(c, 140, 10, price_max=None)
    assert DL.badge_for(c, "k", 40.0, now=NOW) == ("", 10)


def test_first_live_sighting_after_backfill_writes_live_row():
    c = con()
    r = DL._row(D()); DL._put(c, r, "2026-11-01T00:00:00+00:00", "git")
    DL.log_deals(c, [D()]); DL.log_deals(c, [D()])                       # 값은 같지만 첫 실수집 1행만
    assert [o for (o,) in c.execute("SELECT origin FROM deal_obs ORDER BY id")] == ["git", "live"]


def test_judge_fields_logged_and_kept_by_backfill_rows():
    c = con()
    DL.log_deals(c, [D(model_code="WH-1000XM5", model_code_source="title_regex", v2_publish=True, pass_reason="A",
                       reject_code="", rules_version="judge@x")])
    DL._put(c, DL._row(D()), "2099-01-01T00:00:00+00:00", "git")          # 판정 없는 행이 덮어쓰지 않는다
    assert c.execute("SELECT model_code, v2_publish, pass_reason, reject_code, rules_version FROM deal_log").fetchone() \
        == ("WH-1000XM5", 1, "A", "", "judge@x")


def test_log_failure_recorded_in_source_run():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE source_run(source TEXT, started_at TEXT, ok INTEGER, n_deals INTEGER, error TEXT)")
    c.execute("CREATE TABLE deal_log(deal_key TEXT PRIMARY KEY)")                 # 컬럼이 모자란 망가진 표
    c.execute("CREATE TABLE deal_obs(id INTEGER)")
    assert DL.log_deals(c, [D()]) == 0
    assert c.execute("SELECT source, ok FROM source_run").fetchone() == ("deal_log", 0)


def test_store_attaches_badge():
    import store
    c = sqlite3.connect(":memory:"); c.executescript(store.SCHEMA)
    class X: url, source, title, price_current, badge, obs_n = "https://z.com/p/1", "s", "t", 50.0, "", 0
    x = X()
    store.enrich_with_history(c, [x])
    assert (x.badge, x.obs_n) == ("이력 부족", 0)


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k)

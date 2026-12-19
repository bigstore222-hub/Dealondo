"""P4: 딜 수집 주간 리포트·영상 주제 후보(scraper/weekly_ops.py) — 메모리 DB."""
import os, sqlite3, sys
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import store, deal_log, weekly_ops as W  # noqa: E402

MON = datetime(2026, 12, 14, 0, 30, tzinfo=timezone.utc)     # 월요일 09:30 KST


def db():
    c = sqlite3.connect(":memory:")
    c.executescript(store.SCHEMA)
    deal_log.ensure(c)
    return c


def ago(h):
    return (MON - timedelta(hours=h)).isoformat(timespec="seconds")


def add_deal(c, key, brand, pct, v2=1, origin="live", h=10):
    c.execute("INSERT INTO deal_log(deal_key, brand, discount_last, v2_publish, origin, first_seen) VALUES (?,?,?,?,?,?)",
              (key, brand, pct, v2, origin, ago(h)))


def test_due_only_monday_morning_once():
    c = db()
    assert W.due(c, MON - timedelta(hours=2)) is None                       # 월 07:30 KST
    assert W.due(c, MON + timedelta(days=1)) is None                        # 화요일
    sent = []
    assert W.maybe_send(c, MON, sent.append) == "weekly:2026-W51"
    assert W.maybe_send(c, MON + timedelta(hours=3), sent.append) is None   # 같은 주 두 번 안 보냄
    assert len(sent) == 1


def test_daily_once_after_23_kst():
    c = db()
    day = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)                # 12/15 23:00 KST
    sent = []
    assert W.maybe_send_daily(c, day - timedelta(minutes=1), sent.append) is None   # 22:59
    assert W.maybe_send_daily(c, day, sent.append) == "daily:2026-12-15"
    assert W.maybe_send_daily(c, day + timedelta(minutes=30), sent.append) is None  # 같은 날 두 번 안 보냄
    assert W.maybe_send_daily(c, day + timedelta(days=1), sent.append) == "daily:2026-12-16"
    assert len(sent) == 2 and "SNS" in sent[0] and "최근 1일" in sent[0]


def test_daily_send_failure_retries():
    c = db()
    day = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)
    assert W.maybe_send_daily(c, day, lambda t: False) is None
    assert W.maybe_send_daily(c, day, lambda t: True) == "daily:2026-12-15"


def test_report_counts_and_topics():
    c = db()
    for i in range(10):
        c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES (?,?,?,?,?)", ("dealnews", ago(i), 0 if i < 3 else 1, 5, ""))
        c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES (?,?,?,?,?)", ("woot_api", ago(i), 1, 0, ""))
        c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES (?,?,?,?,?)", ("email:gmail", ago(i), 1, 0, ""))
    c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES (?,?,?,?,?)", ("old", ago(24 * 9), 0, 0, ""))     # 지난주 밖
    for i in range(3):
        add_deal(c, f"n{i}", "Nike", 40 + i)
    add_deal(c, "a1", "Arc'teryx", 60)
    add_deal(c, "r1", "Nike", 90, v2=0)                     # 통과 못함
    add_deal(c, "g1", "Coach", 70, origin="git")            # 과거분 채우기 — 제외
    add_deal(c, "old", "Coach", 70, h=24 * 10)              # 지난주 밖
    t = W.report_text(c, MON)
    assert "수집 3곳 · 30회 실행 · 실패 3회 (10.0%)" in t
    assert "실패 많은 곳: dealnews 3/10" in t
    assert "한 주 내내 0건: woot_api" in t and "email:gmail" not in t.split("한 주 내내 0건:")[1].split("\n")[0]
    assert "새로 본 딜 5건 · 게시 기준 통과 4건" in t
    lines = [ln for ln in t.splitlines() if ln[:2] in ("1.", "2.", "3.")]
    assert len(lines) == 2 and "통과 3건, 최대 42%" in lines[0] and "누적 관측 딜 4건" in lines[0]
    assert "Coach" not in t and "코치" not in t


def test_report_days_param_narrows_window():
    c = db()
    add_deal(c, "a", "Nike", 60, h=10)          # 10시간 전
    add_deal(c, "b", "Adidas", 60, h=30)        # 30시간 전
    assert "새로 본 딜 2건" in W.report_text(c, MON)
    day = W.report_text(c, MON, days=1)
    assert "새로 본 딜 1건" in day and "최근 1일" in day


def test_sns_text_counts_recent_and_reports_last(tmp_path):
    import json
    p = tmp_path / "s.json"
    p.write_text(json.dumps({
        "last": {"at": "2026-12-14T09:00:00+09:00", "result": "게시"},
        "history": [{"at": "2026-12-14T09:00:00+09:00", "result": "게시"},
                    {"at": "2026-11-01T09:00:00+09:00", "result": "게시"}],
        "ig": {"days": {"2026-12-14": {"result": "게시"}, "2026-10-01": {"result": "실패"}}}}), encoding="utf-8")
    t = W.sns_text(MON, 1, p)
    assert "기록 1건" in t and "게시 1" in t and "실패" not in t
    assert "읽지 못했어요" in W.sns_text(MON, 1, tmp_path / "none.json")


def test_actions_text_groups_and_survives_errors():
    runs = {"workflow_runs": [
        {"name": "Dealondo 쇼츠", "conclusion": "success", "status": "completed", "created_at": "2026-12-14T00:00:00Z"},
        {"name": "Dealondo 쇼츠", "conclusion": "failure", "status": "completed", "created_at": "2026-12-14T01:00:00Z"},
        {"name": "pages build and deployment", "conclusion": "success", "status": "completed", "created_at": "2026-12-14T01:00:00Z"},
        {"name": "Dealondo Radar", "conclusion": "success", "status": "completed", "created_at": "2026-11-01T00:00:00Z"}]}
    t = W.actions_text(MON, 1, fetch=lambda url: runs)
    assert "쇼츠 failure 1/success 1" in t and "pages" not in t and "Radar" not in t
    def boom(url): raise OSError("x")
    assert "조회 실패" in W.actions_text(MON, 1, fetch=boom)

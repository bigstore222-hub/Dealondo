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


def test_report_counts_and_topics():
    c = db()
    for i in range(10):
        c.execute("INSERT INTO source_run VALUES (?,?,?,?,?)", ("dealnews", ago(i), 0 if i < 3 else 1, 5, ""))
        c.execute("INSERT INTO source_run VALUES (?,?,?,?,?)", ("woot_api", ago(i), 1, 0, ""))
        c.execute("INSERT INTO source_run VALUES (?,?,?,?,?)", ("email:gmail", ago(i), 1, 0, ""))
    c.execute("INSERT INTO source_run VALUES (?,?,?,?,?)", ("old", ago(24 * 9), 0, 0, ""))     # 지난주 밖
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

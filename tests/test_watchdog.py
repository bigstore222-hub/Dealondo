"""P0: NAS 밖 생존 감시(scraper/watchdog.py) — 네트워크 없이 돈다."""
import os, sys
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import watchdog  # noqa: E402

# 2026-12-10 14:00 KST = 05:00 UTC (09시 요약 칸 안)
NOW = datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc)


def board(age_min, sources=None, detected=None):
    return {"generated_at": (NOW - timedelta(minutes=age_min)).isoformat(), "count": 2,
            "deals": [{"detected_at": d} for d in (detected or [])],
            "pipeline": {"sources": sources or {}}}


def test_summary_slot_boundaries():
    kst = lambda h: datetime(2026, 12, 10, h, 30, tzinfo=watchdog.KST)
    assert watchdog.summary_slot(kst(8)) == "2026-12-09 21"
    assert watchdog.summary_slot(kst(9)) == "2026-12-10 09"
    assert watchdog.summary_slot(kst(20)) == "2026-12-10 09"
    assert watchdog.summary_slot(kst(21)) == "2026-12-10 21"


def test_fresh_board_sends_summary_once_per_slot():
    st = {}
    b = board(5, {"a": {"ok": True}, "dealnews": {"ok": False, "err": "HTTPError <503>"}},
              [(NOW - timedelta(hours=2)).isoformat(), (NOW - timedelta(days=3)).isoformat()])
    msgs = watchdog.check(b, st, NOW, 60)
    assert len(msgs) == 1 and "[딜온도 생존]" in msgs[0]
    assert "수집처 1/2 정상" in msgs[0] and "&lt;503&gt;" in msgs[0]
    assert "24시간 내 첫 관측 1건" in msgs[0]
    assert watchdog.check(b, st, NOW + timedelta(minutes=30), 60) == []          # 같은 칸 → 다시 안 보냄
    fresh = {**b, "generated_at": (NOW + timedelta(hours=8)).isoformat()}
    assert len(watchdog.check(fresh, st, NOW + timedelta(hours=8), 60)) == 1     # 21시 칸 → 보냄


def test_stale_alert_repeat_and_recovery():
    st = {"summary_slot": watchdog.summary_slot(NOW)}
    msgs = watchdog.check(board(90), st, NOW, 60)
    assert len(msgs) == 1 and msgs[0].startswith("🔴") and "90분" in msgs[0]
    assert watchdog.check(board(120), st, NOW + timedelta(minutes=30), 60) == []   # 6시간 안 재경고 없음
    later = NOW + timedelta(hours=6)
    st["summary_slot"] = watchdog.summary_slot(later)
    assert watchdog.check(board(450), st, later, 60)[0].startswith("🔴")          # 6시간 지나면 다시
    msgs = watchdog.check({"generated_at": later.isoformat()}, st, later + timedelta(minutes=5), 60)
    assert msgs[0].startswith("✅") and "6시간" in msgs[0]
    assert "stale_sent" not in st and "stale_since" not in st


def test_unreadable_board_is_stale():
    st = {}
    msgs = watchdog.check(None, st, NOW, 60)
    assert msgs[0].startswith("🔴") and "읽지 못했어요" in msgs[0]
    assert "deals.json 을 읽지 못했어요" in msgs[1]

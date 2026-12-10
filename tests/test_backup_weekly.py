"""P1: NAS 주간 백업(scraper/backup_weekly.py) — 임시 폴더에서 돈다."""
import os, sqlite3, sys, tempfile
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import backup_weekly as bw  # noqa: E402

NOW = datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc)      # 2026-W50


def make_db(path, rows=3):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE deal_log(k TEXT)")
    c.executemany("INSERT INTO deal_log VALUES (?)", [(str(i),) for i in range(rows)])
    c.commit(); c.close()


def test_copies_latest_once_per_week_and_keeps_8():
    d = tempfile.mkdtemp()
    make_db(os.path.join(d, "radar-20261209.db"), 1)
    make_db(os.path.join(d, "radar-20261210.db"), 5)
    weekly = os.path.join(d, "weekly"); os.makedirs(weekly)
    for w in range(40, 50):                                      # 지난 10주치
        open(os.path.join(weekly, f"radar-2026-W{w}.db"), "w").close()
    msg = bw.run(d, NOW)
    assert msg.startswith("🗄") and "2026-W50" in msg and "radar-20261210.db" in msg and "5행" in msg
    files = sorted(f for f in os.listdir(weekly) if f.endswith(".db"))
    assert len(files) == 8 and files[-1] == "radar-2026-W50.db" and "radar-2026-W42.db" not in files
    assert bw.run(d, NOW + timedelta(days=2)) is None           # 같은 주 → 할 일 없음
    assert bw.run(d, NOW + timedelta(days=7)).startswith("🗄")   # 다음 주 → 다시


def test_corrupt_backup_alerts_once_a_day_and_copies_nothing():
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "radar-20261210.db"), "wb") as f:
        f.write(b"not a database" * 100)
    msg = bw.run(d, NOW)
    assert msg.startswith("🔴") and "검사 실패" in msg
    assert bw.run(d, NOW + timedelta(minutes=10)) is None       # 같은 날 재알림 없음
    assert bw.run(d, NOW + timedelta(days=1)).startswith("🔴")   # 다음 날 다시
    assert not [f for f in os.listdir(os.path.join(d, "weekly")) if f.endswith(".db")]


def test_no_daily_backup():
    assert "일일 백업 파일이 없어요" in bw.run(tempfile.mkdtemp(), NOW)


def test_send_failure_is_retried_and_status_visible():
    import json, scheduler
    d = tempfile.mkdtemp()
    make_db(os.path.join(d, "radar-20261209.db"))
    args = ["--backup-dir", d]
    tries = []
    bw.main(args, NOW, send=lambda t: tries.append(t) and False)          # 텔레그램 실패
    st = json.load(open(bw.status_path(d), encoding="utf-8"))
    assert st["sent"] is False and st["week"] == "2026-W50" and "🗄" in st["msg"]
    bw.main(args, NOW + timedelta(minutes=10), send=lambda t: tries.append(t) or True)   # 다음 회차에 다시
    bw.main(args, NOW + timedelta(minutes=20), send=lambda t: tries.append(t) or True)   # 보냈으면 끝
    assert len(tries) == 2
    vis = scheduler._weekly_backup(d)
    assert vis["files"] == ["radar-2026-W50.db"] and vis["status"]["sent"] is True
    assert scheduler._weekly_backup(os.path.join(d, "없음")) == {}

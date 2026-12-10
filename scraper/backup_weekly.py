"""
backup_weekly.py — NAS 주간 백업(loop_radar.sh 가 매 회차 일일 백업 직후 부른다).

일일 백업(/data/backup/radar-YYYYMMDD.db)은 14일치만 남는다. 망가진 DB가 14일 넘게 모르고 쌓이면
멀쩡한 사본이 하나도 없게 된다. 그래서 ISO 주마다 1번:
  1) 가장 최근 일일 백업을 integrity_check 로 검사하고
  2) 통과하면 weekly/radar-YYYY-Www.db 로 복사해 8주치 보관
  3) 결과를 텔레그램 한 줄로 알린다(실패면 🔴, 다음 회차에 다시 시도).
이번 주 파일이 이미 있으면 아무것도 안 한다(그래서 매 회차 불러도 된다).
NAS 밖 사본(구글드라이브 등)은 DSM Cloud Sync·Hyper Backup 으로 backup/weekly 폴더를 올린다(nas/README.md).

실행: python backup_weekly.py --backup-dir /data/backup
"""
from __future__ import annotations
import argparse, glob, json, os, shutil, sqlite3
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
KEEP_WEEKS = 8


def week_name(now: datetime) -> str:
    y, w, _ = now.astimezone(KST).isocalendar()
    return f"radar-{y}-W{w:02d}.db"


def check_db(path: str) -> tuple[bool, str]:
    """(통과 여부, 설명). 읽기 전용으로 열어 백업 원본을 건드리지 않는다."""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            res = con.execute("PRAGMA integrity_check").fetchone()[0]
            if res != "ok":
                return False, f"integrity_check: {res[:80]}"
            try:
                rows = con.execute("SELECT COUNT(*) FROM deal_log").fetchone()[0]
                return True, f"deal_log {rows:,}행"
            except sqlite3.Error:
                return True, "deal_log 표 없음"
        finally:
            con.close()
    except sqlite3.Error as e:
        return False, f"{type(e).__name__}: {e}"


def run(backup_dir: str, now: datetime) -> str | None:
    """보낼 메시지를 돌려준다(할 일이 없으면 None)."""
    weekly = os.path.join(backup_dir, "weekly")
    dest = os.path.join(weekly, week_name(now))
    if os.path.exists(dest):
        return None
    os.makedirs(weekly, exist_ok=True)

    def fail(msg: str) -> str | None:
        # 매 회차(10분) 다시 시도하지만 실패 알림은 하루 1번만
        mark = os.path.join(weekly, f".fail-{now.astimezone(KST):%Y%m%d}")
        print(msg)
        if os.path.exists(mark):
            return None
        for old in glob.glob(os.path.join(weekly, ".fail-*")):
            os.remove(old)
        open(mark, "w").close()
        return msg

    daily = sorted(glob.glob(os.path.join(backup_dir, "radar-*.db")))
    if not daily:
        return fail("🔴 [딜온도 주간 백업] 일일 백업 파일이 없어요 (/data/backup).")
    src = daily[-1]                                   # 이름이 날짜순이라 마지막이 최신
    ok, info = check_db(src)
    if not ok:
        return fail(f"🔴 [딜온도 주간 백업] {os.path.basename(src)} 검사 실패 — {info}. 다음 회차에 다시.")
    shutil.copy2(src, dest + ".tmp")
    os.replace(dest + ".tmp", dest)                   # 복사 도중 끊겨도 반쪽 파일이 이번 주 파일로 남지 않게
    for old in sorted(glob.glob(os.path.join(weekly, "radar-*-W*.db")))[:-KEEP_WEEKS]:
        os.remove(old)
    mb = os.path.getsize(dest) / 1_048_576
    return f"🗄 [딜온도 주간 백업] {week_name(now)[6:-3]} 완료 — {os.path.basename(src)} 검사 통과, {info}, {mb:.1f}MB"


def status_path(backup_dir: str) -> str:
    return os.path.join(backup_dir, "weekly", "status.json")


def main(argv=None, now: datetime | None = None, send=None) -> int:
    """결과를 weekly/status.json 에 남긴다(scheduler 가 deals.json 에 실어 NAS 밖에서 확인).
    텔레그램이 실패하면 sent=False 로 남겨 다음 회차에 다시 보낸다."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--backup-dir", default="/data/backup")
    a = ap.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    if send is None:
        import notify
        send = lambda t: notify.send(t, True)                       # noqa: E731
    sp = status_path(a.backup_dir)
    try:
        with open(sp, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    try:
        msg = run(a.backup_dir, now)
    except Exception as e:                                          # 예외도 남겨야 밖에서 보인다
        msg = f"🔴 [딜온도 주간 백업] 오류 — {type(e).__name__}: {str(e)[:120]}"
    if msg:
        st = {"week": week_name(now)[6:-3], "msg": msg, "sent": False}
    elif not st or st.get("sent"):
        return 0                                                    # 할 일도, 못 보낸 알림도 없음
    print(st["msg"])
    st["sent"] = bool(send(st["msg"]))
    st["at"] = now.isoformat(timespec="seconds")
    os.makedirs(os.path.dirname(sp), exist_ok=True)
    with open(sp + ".tmp", "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(sp + ".tmp", sp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

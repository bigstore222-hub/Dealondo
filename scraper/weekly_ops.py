"""
weekly_ops.py — 딜 수집 주간 리포트 + 다음 주 영상 주제 후보 (제안서 P4).

스레드·인스타 성과 주간 리포트는 threads_metrics.weekly_report 가 따로 보낸다. 이건 딜 쪽만 본다.
NAS 루프가 10분마다 부르는 `scheduler.py --health` 끝에서 maybe_send() 가 돈다(레포 코드라 재빌드 불필요).
월요일 08시(KST) 이후 첫 회차에 1번 보내고, 보낸 주차는 health_alert 표에 'weekly:YYYY-Www' 로 남긴다.

숫자는 전부 radar.db(source_run·deal_log)에서 센다. 주제 후보는 고르지 않고 후보만 보낸다(선택은 사람).
deal_log 중 origin='git'(과거분 채우기) 행은 first_seen 이 실제 관측 시각이 아니라서 뺀다.
"""
from __future__ import annotations
import html
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import kr_names as K

KST = timezone(timedelta(hours=9))
SEND_FROM_HOUR = 8               # 월요일 이 시각(KST) 이후
TOP_BRANDS = 5


def week_key(now: datetime) -> str:
    y, w, _ = now.astimezone(KST).isocalendar()
    return f"weekly:{y}-W{w:02d}"


def due(con, now: datetime) -> str | None:
    k = now.astimezone(KST)
    if k.weekday() != 0 or k.hour < SEND_FROM_HOUR:
        return None
    key = week_key(now)
    return None if con.execute("SELECT 1 FROM health_alert WHERE key=?", (key,)).fetchone() else key


def _brand(b: str) -> str:
    return K.brand_kr(b) or b


def report_text(con, now: datetime, days: int = 7) -> str:
    end = now.astimezone(timezone.utc)
    start = end - timedelta(days=days)
    s = start.isoformat(timespec="seconds")
    k0, k1 = start.astimezone(KST), end.astimezone(KST)
    label = "주간" if days == 7 else f"최근 {days}일"
    L = [f"📦 딜온도 {label} 운영 리포트 ({k0:%m/%d %H:%M}~{k1:%m/%d %H:%M})" if days < 7
         else f"📦 딜온도 {label} 운영 리포트 ({k0:%m/%d}~{k1:%m/%d})", ""]

    runs = con.execute("""SELECT source, COUNT(*), SUM(ok = 0), SUM(n_deals) FROM source_run
                          WHERE started_at >= ? GROUP BY source""", (s,)).fetchall()
    total, fails = sum(r[1] for r in runs), sum(r[2] or 0 for r in runs)
    L.append(f"수집 {len(runs)}곳 · {total:,}회 실행 · 실패 {fails:,}회 ({fails / total * 100:.1f}%)" if total
             else "수집 기록이 없어요 — NAS 수집이 멈췄는지 확인해 주세요.")
    bad = sorted((r for r in runs if r[2]), key=lambda r: -(r[2] / r[1]))[:3]
    if bad:
        L.append("실패 많은 곳: " + ", ".join(f"{html.escape(r[0])} {r[2]}/{r[1]}" for r in bad))
    dead = [r[0] for r in runs if not r[3] and not r[0].startswith(("email:", "laptop:"))]
    if dead:
        L.append(("한 주 내내" if days == 7 else f"{label} 내내") + " 0건: " + ", ".join(html.escape(x) for x in sorted(dead)))

    new, passed = con.execute("""SELECT COUNT(*), SUM(v2_publish = 1) FROM deal_log
                                 WHERE first_seen >= ? AND origin != 'git'""", (s,)).fetchone()
    L += ["", f"새로 본 딜 {new or 0:,}건 · 게시 기준 통과 {passed or 0:,}건"]

    rows = con.execute("""SELECT brand, COUNT(*), MAX(discount_last) FROM deal_log
                          WHERE first_seen >= ? AND origin != 'git' AND v2_publish = 1 AND COALESCE(brand, '') != ''
                          GROUP BY lower(brand) ORDER BY COUNT(*) DESC, MAX(discount_last) DESC LIMIT ?""",
                       (s, TOP_BRANDS)).fetchall()
    L += ["", "🎬 다음 주 영상 주제 후보 (이번 주 통과 딜 많은 브랜드)"]
    if not rows:
        L.append("이번 주 통과 딜이 없어 후보가 없어요.")
    for i, (b, n, pct) in enumerate(rows, 1):
        seen = con.execute("SELECT COUNT(*) FROM deal_log WHERE lower(brand) = lower(?) AND origin != 'git'",
                           (b,)).fetchone()[0]
        name = html.escape(_brand(b))
        L.append(f"{i}. {name} — 통과 {n}건, 최대 {pct or 0:.0f}% · 누적 관측 딜 {seen:,}건"
                 f" → '{name}, 직구로 언제 사야 싼가'")
    return "\n".join(L)


def _send_once(con, now: datetime, key: str | None, text, send, label: str) -> str | None:
    """key 가 있을 때만 text() 를 만들어 보내고, 성공하면 health_alert 에 남겨 같은 key 는 다시 안 보낸다."""
    if not key:
        return None
    if send is None:
        import notify
        send = lambda t: notify.send(t, True)  # noqa: E731
    if send(text()) is False:
        print(f"[{label}] 전송 실패 — 다음 회차에 다시")
        return None
    con.execute("INSERT OR REPLACE INTO health_alert(key, sent_at) VALUES (?, ?)",
                (key, now.isoformat(timespec="seconds")))
    con.commit()
    return key


def maybe_send(con, now: datetime | None = None, send=None) -> str | None:
    now = now or datetime.now(timezone.utc)
    return _send_once(con, now, due(con, now), lambda: report_text(con, now), send, "주간 리포트")


DAILY_FROM_HOUR = 23             # 매일 이 시각(KST) 이후 첫 회차에 1번


def daily_due(con, now: datetime) -> str | None:
    k = now.astimezone(KST)
    if k.hour < DAILY_FROM_HOUR:
        return None
    key = f"daily:{k:%Y-%m-%d}"
    return None if con.execute("SELECT 1 FROM health_alert WHERE key=?", (key,)).fetchone() else key


def daily_text(con, now: datetime) -> str:
    """수집 현황 + 스레드·인스타 게시 결과. Actions 이력은 네트워크 호출이라 감시 루프에서는 뺀다(CLI briefing 에만 있다)."""
    return "\n".join([report_text(con, now, 1), "", "📣 SNS", sns_text(now, 1)])


def maybe_send_daily(con, now: datetime | None = None, send=None) -> str | None:
    now = now or datetime.now(timezone.utc)
    return _send_once(con, now, daily_due(con, now), lambda: daily_text(con, now), send, "일일 리포트")


# ── 수동 현황 브리핑(CLI 전용): 수집 리포트 + SNS 게시 결과 + Actions 실행 이력 ─────────────────
REPO = "bigstore222-hub/Dealondo"
STATUS_JSON = Path(__file__).resolve().parents[1] / "threads_status.json"


def sns_text(now: datetime, days: int, path: Path = STATUS_JSON) -> str:
    """threads_status.json(스레드·인스타 게시 결과)에서 최근 days 일 요약. 파일 시각이 낡았으면 그대로 드러낸다."""
    try:
        st = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "SNS: threads_status.json 을 읽지 못했어요."
    since = now - timedelta(days=days)
    hist = [h for h in st.get("history", []) if (_ts(h.get("at")) or since) >= since]
    last = st.get("last") or {}
    out = [f"스레드: 최근 {days}일 기록 {len(hist)}건 · 마지막 '{last.get('result', '-')}' ({str(last.get('at', '-'))[:16]})"]
    ig = [v.get("result", "?") for d, v in (st.get("ig") or {}).get("days", {}).items()
          if (_ts(d + "T00:00:00+09:00") or since) >= since - timedelta(days=1)]
    out.append("인스타: " + (", ".join(f"{r} {ig.count(r)}" for r in sorted(set(ig))) if ig else f"최근 {days}일 기록 없음"))
    return "\n".join(out)


def _ts(v) -> datetime | None:
    try:
        return datetime.fromisoformat(v).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def actions_text(now: datetime, days: int, fetch=None) -> str:
    """공개 GitHub API(인증 없음, 시간당 60회)로 워크플로별 최근 실행 결과. 실패해도 브리핑은 계속한다."""
    try:
        if fetch is None:
            import urllib.request
            def fetch(url):  # noqa: E306
                with urllib.request.urlopen(url, timeout=15) as r:
                    return json.load(r)
        runs = fetch(f"https://api.github.com/repos/{REPO}/actions/runs?per_page=100")["workflow_runs"]
    except Exception as e:  # noqa: BLE001
        return f"Actions: 조회 실패 ({type(e).__name__})"
    since = now - timedelta(days=days)
    by: dict[str, dict] = {}
    for r in runs:
        if r["name"] == "pages build and deployment" or (_ts(r["created_at"]) or since) < since:
            continue
        b = by.setdefault(r["name"], {})
        b[r["conclusion"] or r["status"]] = b.get(r["conclusion"] or r["status"], 0) + 1
    if not by:
        return f"Actions: 최근 {days}일 실행 기록 없음 (최근 100건 기준)"
    return "Actions (최근 100건 중): " + " · ".join(
        f"{n} " + "/".join(f"{k} {v}" for k, v in sorted(c.items())) for n, c in sorted(by.items()))


def briefing(con, now: datetime, days: int = 1) -> str:
    return "\n".join([report_text(con, now, days), "", "📣 SNS", sns_text(now, days), "", "⚙️ " + actions_text(now, days)])


if __name__ == "__main__":
    # 수동 현황 조회: python scraper/weekly_ops.py [일수=1]   (전송 없이 출력만)
    import sys
    import store
    sys.stdout.reconfigure(encoding="utf-8")   # 윈도우 cp949 콘솔에서 이모지 출력 오류 방지
    print(briefing(store.connect(), datetime.now(timezone.utc), int(sys.argv[1]) if len(sys.argv) > 1 else 1))

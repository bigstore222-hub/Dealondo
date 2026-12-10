"""
watchdog.py — NAS 밖에서 도는 생존 감시(GitHub Actions watchdog.yml).

NAS 안의 감시(scheduler.check_health)는 수집처별 실패·0건 연속을 알린다.
하지만 NAS 자체가 멈추거나 push 가 끊기면 그 감시도 같이 멈춘다.
그래서 이 스크립트는 다른 기계에서 deals.json 하나만 보고 두 가지만 한다.

  1) 딜보드 갱신 끊김: generated_at 이 WATCHDOG_STALE_MIN(기본 60분)보다 오래되면 🔴.
     같은 경고는 6시간에 1번. 다시 갱신되면 ✅ 복구를 1번 보낸다.
  2) 생존 요약: 하루 2번(09시·21시 KST 이후 첫 실행) 문제가 없어도 보낸다.
     이 요약이 안 오면 감시자 자체가 멈춘 것이다.

상태(마지막 경고·요약 시각)는 JSON 파일에 남긴다(Actions 캐시로 회차 간 유지).
실행: python scraper/watchdog.py --deals deals.json --state .watchdog/state.json
"""
from __future__ import annotations
import argparse, html, json, os
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
REPEAT_HOURS = 6
SUMMARY_HOURS = (9, 21)          # KST


def _parse(ts: str | None) -> datetime | None:
    try:
        t = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def summary_slot(now: datetime) -> str:
    """지금이 속한 요약 칸. 09시 전이면 전날 21시 칸이다."""
    k = now.astimezone(KST)
    passed = [h for h in SUMMARY_HOURS if k.hour >= h]
    if not passed:
        k -= timedelta(days=1)
        passed = [SUMMARY_HOURS[-1]]
    return f"{k:%Y-%m-%d} {passed[-1]:02d}"


def _age_text(minutes: float) -> str:
    m = int(minutes)
    return f"{m}분" if m < 120 else f"{m // 60}시간 {m % 60}분"


def summary(board: dict | None, now: datetime) -> str:
    head = f"[딜온도 생존] {now.astimezone(KST):%m/%d %H:%M} KST"
    if board is None:
        return head + "\n🔴 deals.json 을 읽지 못했어요."
    gen = _parse(board.get("generated_at"))
    age = (now - gen).total_seconds() / 60 if gen else None
    deals = board.get("deals") or []
    new24 = sum(1 for d in deals if (t := _parse(d.get("detected_at"))) and now - t <= timedelta(hours=24))
    lines = [head,
             f"딜보드 갱신 {_age_text(age) + ' 전' if age is not None else '시각 없음'}"
             f" · 게시 {board.get('count', len(deals))}건 · 24시간 내 첫 관측 {new24}건"]
    src = (board.get("pipeline") or {}).get("sources") or {}
    # notify.send 는 HTML 모드라 오류 문구의 < > & 를 이스케이프한다
    bad = [html.escape(f"{k}({(v.get('err') or '실패')[:40]})") for k, v in sorted(src.items()) if not v.get("ok")]
    line = f"수집처 {len(src) - len(bad)}/{len(src)} 정상"
    lines.append(line + (" — " + ", ".join(bad) if bad else ""))
    return "\n".join(lines)


def check(board: dict | None, state: dict, now: datetime, stale_min: float) -> list[str]:
    """보낼 메시지 목록을 돌려주고 state 를 갱신한다. 네트워크 없음(테스트용 순수 함수)."""
    out = []
    gen = _parse((board or {}).get("generated_at"))
    age = (now - gen).total_seconds() / 60 if gen else None
    stale = age is None or age > stale_min
    last = _parse(state.get("stale_sent"))
    if stale:
        if last is None or now - last >= timedelta(hours=REPEAT_HOURS):
            why = (f"딜보드가 {_age_text(age)}째 갱신되지 않았어요" if age is not None
                   else "deals.json 을 읽지 못했어요(파일·generated_at 없음)")
            out.append(f"🔴 [딜온도 감시] {why}. NAS 컨테이너(radar)와 git push 를 확인해 주세요.")
            state["stale_sent"] = now.isoformat(timespec="seconds")
            state.setdefault("stale_since", state["stale_sent"])
    elif last is not None:
        since = _parse(state.get("stale_since")) or last
        out.append(f"✅ [딜온도 감시] 딜보드 갱신 복구 (멈춘 지 {_age_text((now - since).total_seconds() / 60)} 만)")
        state.pop("stale_sent", None)
        state.pop("stale_since", None)
    slot = summary_slot(now)
    if state.get("summary_slot") != slot:
        out.append(summary(board, now))
        state["summary_slot"] = slot
    return out


def _load(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deals", default="deals.json")
    ap.add_argument("--state", default=".watchdog/state.json")
    a = ap.parse_args()
    import notify
    board = _load(a.deals)
    state = _load(a.state) or {}
    stale_min = float(os.environ.get("WATCHDOG_STALE_MIN") or 60)
    now = datetime.now(timezone.utc)
    msgs = check(board, state, now, stale_min)
    for m in msgs:
        if not notify.send(m, True):
            print("[감시] 텔레그램 전송 실패 — 다음 회차에 다시")
            return 1          # 상태를 저장하지 않아 다음 회차에 재시도
    os.makedirs(os.path.dirname(a.state) or ".", exist_ok=True)
    with open(a.state, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    print(f"[감시] 메시지 {len(msgs)}건, 상태 {state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

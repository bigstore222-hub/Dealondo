"""
radar.db 실태 점검 (설계 dealondo-landed-judge 0-1). 읽기만 한다.

출력:
  - 수집처별 deal_log 행 수와 단계(stage)별 비율(현재 게시 통과율)
  - 딜당 seen_count 분포, 관측 기간(first_seen~last_seen) 분포
  - deal_obs origin 비율
  - 배지 기준(N>=3, D>=14, 실수집 행 1개 이상)으로 "관측 최저" 판정이 가능한 딜 비율
  - 분류 미상 비율(category 가 비었거나 DEAL_CATEGORY_MAP 에 없는 딜)

  --shadow: 그림자 모드(JUDGE_V2=0) 비교 — 예전 판정(stage 가 published/notified)과 새 판정(v2_publish)의
           차이 표, 탈락 사유, 새 규칙 통과 건수/일 (설계 5-10)

사용: python tools/audit_data.py [--db 경로] [--now 2026-12-10] [--shadow [--days 7]]
"""
from __future__ import annotations

import argparse, os, sqlite3, sys
from collections import Counter
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scraper"))

BADGE_MIN_OBS, BADGE_MIN_DAYS = 3, 14


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _bucket(v: float, edges: list[float]) -> str:
    for lo, hi in zip(edges, edges[1:]):
        if lo <= v < hi:
            return f"{lo:g}~{hi:g}"
    return f"{edges[-1]:g}+"


def _pct(n: int, total: int) -> str:
    return f"{n:>6} ({n / total * 100:5.1f}%)" if total else f"{n:>6}"


def _show(title: str, counter: Counter, total: int, order: list[str] | None = None) -> None:
    print(f"\n## {title}")
    keys = order if order else [k for k, _ in counter.most_common()]
    for k in keys:
        if counter.get(k):
            print(f"  {str(k):<28} {_pct(counter[k], total)}")


def audit(con: sqlite3.Connection, now: datetime) -> dict:
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT deal_key, source, category, stage, seen_count, first_seen, last_seen, "
                       "price_last, price_min FROM deal_log").fetchall()
    total = len(rows)
    live_keys = {r[0] for r in con.execute("SELECT DISTINCT deal_key FROM deal_obs WHERE origin='live'")}
    print(f"# radar.db 점검  deal_log {total}행, 기준 시각 {now.isoformat(timespec='seconds')}")

    _show("수집처별 행 수", Counter(r["source"] or "(없음)" for r in rows), total)
    _show("단계(stage)별 비율 = 현재 게시 통과율", Counter(r["stage"] or "(없음)" for r in rows), total)

    seen_edges = [1, 2, 3, 5, 10, 50, 200]
    _show("딜당 seen_count 분포", Counter(_bucket(r["seen_count"] or 1, seen_edges) for r in rows), total,
          [_bucket(e, seen_edges) for e in seen_edges])

    span_edges = [0, 1, 3, 7, 14, 30, 60]
    spans = Counter()
    for r in rows:
        a, b = _dt(r["first_seen"]), _dt(r["last_seen"])
        spans[_bucket((b - a).total_seconds() / 86400, span_edges) if a and b else "(시각 없음)"] += 1
    _show("관측 기간(first_seen~last_seen, 일) 분포", spans, total,
          [_bucket(e, span_edges) for e in span_edges] + ["(시각 없음)"])

    obs = Counter(o or "(없음)" for (o,) in con.execute("SELECT origin FROM deal_obs"))
    _show("deal_obs origin 비율", obs, sum(obs.values()))

    # 배지: D 는 first_seen 부터 지금까지(설계 G4). 실수집(live) 행이 있어야 D 를 인정한다.
    badge, no_live = Counter(), 0
    for r in rows:
        first = _dt(r["first_seen"])
        n, d = r["seen_count"] or 1, ((now - first).total_seconds() / 86400 if first else 0)
        if n < BADGE_MIN_OBS or d < BADGE_MIN_DAYS or r["deal_key"] not in live_keys:
            badge["이력 부족"] += 1
            no_live += n >= BADGE_MIN_OBS and d >= BADGE_MIN_DAYS and r["deal_key"] not in live_keys
        elif r["price_last"] is not None and r["price_min"] is not None and r["price_last"] <= r["price_min"]:
            badge["관측 최저"] += 1
        else:
            badge["배지 없음(최저 아님)"] += 1
    _show(f"배지 판정 가능 비율 (N>={BADGE_MIN_OBS}, D>={BADGE_MIN_DAYS}, 실수집 행 필요)", badge, total,
          ["관측 최저", "배지 없음(최저 아님)", "이력 부족"])
    print(f"  (이력 부족 중 N·D는 넘지만 실수집 행이 없어 떨어진 딜: {no_live}, deal_obs live 딜 {len(live_keys)}개)")

    try:
        from landed_cost import DEAL_CATEGORY_MAP
    except Exception as e:                                 # 점검 도구라 import 실패해도 나머지는 출력한다
        print(f"\n(DEAL_CATEGORY_MAP import 실패: {type(e).__name__}) 분류 미상 비율 생략")
        DEAL_CATEGORY_MAP = None
    if DEAL_CATEGORY_MAP is not None:
        cat = Counter()
        for r in rows:
            c = (r["category"] or "").strip()
            cat["미상(빈 값)" if not c else ("미상(맵에 없음)" if c not in DEAL_CATEGORY_MAP
                                             else ("etc" if DEAL_CATEGORY_MAP[c] == "etc" else "분류됨"))] += 1
        _show("분류 미상 비율 (etc 세율 카테고리는 따로 표시)", cat, total,
              ["분류됨", "etc", "미상(빈 값)", "미상(맵에 없음)"])
    return {"total": total, "badge": badge}


OLD_PUB = ("published", "notified")


def shadow(con: sqlite3.Connection, now: datetime, days: int = 7) -> dict:
    """새 판정이 기록된 딜(rules_version 있음) 중 최근 days 일에 본 것만 비교한다."""
    from datetime import timedelta
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    if "rules_version" not in {r[1] for r in con.execute("PRAGMA table_info(deal_log)")}:
        print("\n# 그림자 모드 비교: deal_log 에 판정 열이 아직 없음(새 코드가 한 번도 안 돈 DB)")
        return {"total": 0}
    rows = con.execute("SELECT stage, v2_publish, pass_reason, reject_code, first_seen FROM deal_log "
                       "WHERE rules_version IS NOT NULL AND last_seen >= ?", (since,)).fetchall()
    total = len(rows)
    print(f"\n# 그림자 모드 비교  최근 {days}일, 새 판정 기록 {total}건")
    if not total:
        print("  (새 판정 기록 없음 — JUDGE_V2 코드가 돈 뒤에 다시 보세요)")
        return {"total": 0}
    grid = Counter((r[0] in OLD_PUB, bool(r[1])) for r in rows)
    print("\n## 예전 판정 × 새 판정")
    print(f"  {'':<14}{'새 게시':>10}{'새 탈락':>10}")
    for old, name in ((True, "예전 게시"), (False, "예전 탈락")):
        print(f"  {name:<14}{grid[(old, True)]:>10}{grid[(old, False)]:>10}")
    same = grid[(True, True)] + grid[(False, False)]
    print(f"  같은 판정 {_pct(same, total)}")
    _show("새 판정 통과 이유", Counter(r[2] or "-" for r in rows if r[1]), total)
    _show("새 판정 탈락 사유(reject_code)", Counter(r[3] or "-" for r in rows if not r[1]), total)
    per_day = Counter((r[4] or "")[:10] for r in rows if r[1])
    print("\n## 새 규칙 통과 건수/일 (first_seen 날짜, UTC)")
    for d in sorted(per_day):
        print(f"  {d or '-':<12} {per_day[d]:>5}")
    n_days = max(1, len(per_day))
    print(f"  평균 {sum(per_day.values()) / n_days:.1f}건/일 ({len(per_day)}일)")
    return {"total": total, "grid": dict(grid), "per_day": dict(per_day)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--db", default=os.environ.get("RADAR_DB", os.path.join(os.path.dirname(ROOT), "radar.db")))
    ap.add_argument("--now", help="기준 날짜(YYYY-MM-DD, UTC). 기본은 지금")
    ap.add_argument("--shadow", action="store_true", help="그림자 모드 비교만 출력")
    ap.add_argument("--days", type=int, default=7, help="--shadow 비교 기간(일)")
    a = ap.parse_args(argv)
    if not os.path.exists(a.db):
        print(f"DB 없음: {a.db}")
        return 2
    now = _dt(a.now) if a.now else datetime.now(timezone.utc)
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)       # 읽기 전용
    if a.shadow:
        shadow(con, now, a.days)
    else:
        audit(con, now)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""
운영자 품질 점검 표본 (설계 dealondo-landed-judge 5-9, 목표 G2).

뽑기:  python tools/review_sample.py --db data/radar.db --out D:\\dealondo-review
       → 지난 7일 deal_log 에서 게시 40건 + 탈락 10건(reject_code 별로 고르게)을 CSV 로 쓴다.
         게시/탈락은 새 판정 v2_publish 기준(그림자 모드 기간에도 같다). CSV 는 저장소 밖에만 쓴다.
         keep 열에 1(올릴 딜) 또는 0(안 올릴 딜)을 채운다.
채점:  python tools/review_sample.py --score 1주차.csv 2주차.csv
       → 합친 일치율(keep == 엔진 판정)과 불일치 목록. 80% 이상이면 G2 통과.
"""
from __future__ import annotations

import argparse, csv, os, random, sqlite3, sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
N_PUB, N_REJ, G2_TARGET = 40, 10, 0.80
COLS = ["deal_key", "source", "brand", "title", "url", "price_last", "price_list_max", "discount_last",
        "engine_publish", "pass_reason", "reject_code", "rules_version", "model_code", "keep"]


def sample(con: sqlite3.Connection, now: datetime, days: int = 7, seed: int | None = None) -> list[dict]:
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute(
        "SELECT deal_key, source, brand, title, url, price_last, price_list_max, discount_last, v2_publish, "
        "pass_reason, reject_code, rules_version, model_code FROM deal_log "
        "WHERE rules_version IS NOT NULL AND last_seen >= ?", (since,))]
    rnd = random.Random(seed)
    pub = [r for r in rows if r["v2_publish"]]
    picked = rnd.sample(pub, min(N_PUB, len(pub)))
    by_code = defaultdict(list)
    for r in rows:
        if not r["v2_publish"]:
            by_code[r["reject_code"] or "-"].append(r)
    for lst in by_code.values():
        rnd.shuffle(lst)
    rej = []
    while len(rej) < N_REJ and any(by_code.values()):      # 사유별로 한 건씩 돌아가며 뽑는다
        for code in sorted(by_code):
            if by_code[code] and len(rej) < N_REJ:
                rej.append(by_code[code].pop())
    out = []
    for r in picked + rej:
        r["engine_publish"] = int(bool(r.pop("v2_publish")))
        r["keep"] = ""
        out.append(r)
    return out


def _outside_repo(path: str) -> bool:
    p, root = os.path.realpath(path), os.path.realpath(ROOT)
    try:
        return os.path.commonpath([p, root]) != root
    except ValueError:          # 윈도우에서 드라이브가 다르면 비교 불가 = 저장소 밖
        return True


def score(paths: list[str]) -> dict:
    total = agree = 0
    miss = []
    for path in paths:
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                k = (r.get("keep") or "").strip()
                if k not in ("0", "1"):
                    continue
                total += 1
                if int(k) == int(r["engine_publish"]):
                    agree += 1
                else:
                    miss.append(r)
    rate = agree / total if total else 0.0
    print(f"채점 {total}건, 일치 {agree}건 = {rate * 100:.1f}% (목표 {G2_TARGET * 100:.0f}%) → "
          f"{'G2 통과' if total and rate >= G2_TARGET else 'G2 미달'}")
    for r in miss:
        print(f"  불일치 엔진={'게시' if r['engine_publish'] == '1' else '탈락'} 운영자={'올림' if r['keep'] == '1' else '안 올림'}"
              f" [{r.get('pass_reason') or r.get('reject_code') or '-'}] {r.get('rules_version', '')} {r.get('title', '')[:70]}")
    return {"total": total, "agree": agree, "rate": rate, "mismatch": len(miss)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="운영자 품질 점검 표본(G2)")
    ap.add_argument("--db", default=os.environ.get("RADAR_DB", os.path.join(os.path.dirname(ROOT), "radar.db")))
    ap.add_argument("--out", help="CSV 를 쓸 폴더(저장소 밖)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--seed", type=int)
    ap.add_argument("--score", nargs="+", metavar="CSV", help="keep 을 채운 CSV(여러 개 가능)")
    a = ap.parse_args(argv)
    if a.score:
        score(a.score)
        return 0
    if not a.out:
        ap.error("--out 이나 --score 중 하나가 필요합니다")
    if not _outside_repo(a.out):
        print(f"--out 은 저장소 밖이어야 합니다(딜 판정 표본은 공개 레포에 올리지 않는다): {a.out}")
        return 2
    if not os.path.exists(a.db):
        print(f"DB 없음: {a.db}")
        return 2
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    if "rules_version" not in {r[1] for r in con.execute("PRAGMA table_info(deal_log)")}:
        print("deal_log 에 판정 열이 아직 없습니다(새 코드가 한 번도 안 돈 DB)")
        return 2
    rows = sample(con, datetime.now(timezone.utc), a.days, a.seed)
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, f"review-{datetime.now():%Y%m%d}.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:       # 엑셀에서 한글이 깨지지 않게 BOM
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)
    n_pub = sum(r["engine_publish"] for r in rows)
    print(f"표본 {len(rows)}건(게시 {n_pub}, 탈락 {len(rows) - n_pub}) → {path}")
    if len(rows) < N_PUB + N_REJ:
        print(f"  주의: 목표 {N_PUB + N_REJ}건보다 적습니다(지난 {a.days}일 판정 기록 부족)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

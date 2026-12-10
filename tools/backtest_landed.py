"""
G1 백테스트 (설계 dealondo-landed-judge 1-5). 읽기만 한다.

실측 상자(purchases.db shipments 중 무게·배송비가 둘 다 있는 상자)마다 몰테일 요금표로 배송비를 계산해
실측 배송비와 비교한다. 결과는 배대지별로 따로 낸다(작성자 결정). 투패스츠는 연도별로도 나눈다.

  출력 1 (G1): 실측 무게 → 몰테일 요금표 배송비가 실측 배송비의 ±15% 안에 드는 상자 비율, 오차 중앙값
  출력 2: 단일 상품 상자에서, 분류 기본 무게 범위로 낸 배송비 범위가 실측 배송비를 포함하는 비율

사용: python tools/backtest_landed.py [--purchase-db F:\\dealondo\\purchase-db\\data] [--rates 요금표.json]
"""
from __future__ import annotations

import argparse, os, sqlite3, sys
from collections import defaultdict
from statistics import median

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scraper"))
import landed_cost as LC  # noqa: E402

DEFAULT_DIR = r"F:\dealondo\purchase-db\data"
TOLERANCE = 0.15
G1_PASS = 0.70                  # 확정(작성자 결정 2026-12-10): 몰테일 상자 결과에 적용. 투패스츠는 참고용
PURCHASE_TO_TAX = {"shoes": "apparel_shoes", "apparel": "apparel_shoes"}   # purchases.db items.category → 세율 카테고리


def load_boxes(con: sqlite3.Connection) -> list[dict]:
    rows = con.execute("SELECT id, forwarder, weight_lb, ship_fee_usd, substr(requested_at, 1, 4) FROM shipments "
                       "WHERE weight_lb IS NOT NULL AND ship_fee_usd IS NOT NULL AND ship_fee_usd > 0").fetchall()
    items = defaultdict(list)
    for sid, cat, qty in con.execute("SELECT shipment_id, category, qty FROM items WHERE shipment_id IS NOT NULL"):
        items[sid].append((cat, int(qty or 1)))
    out = []
    for sid, fw, w, fee, year in rows:
        its = items.get(sid, [])
        single = len(its) == 1 and its[0][1] == 1
        out.append({"forwarder": fw, "weight_lb": float(w), "fee": float(fee), "year": year or "?",
                    "single_cat": its[0][0] if single else None})
    return out


def evaluate(boxes: list[dict], table: dict, weights: dict) -> dict:
    """{그룹: {n, within, errors, range_n, range_hit}} — 그룹은 배대지, 투패스츠는 '2fasts:연도'도."""
    res: dict = defaultdict(lambda: {"n": 0, "within": 0, "errors": [], "range_n": 0, "range_hit": 0, "over_table": 0})
    for b in boxes:
        groups = [b["forwarder"]] + ([f"{b['forwarder']}:{b['year']}"] if b["forwarder"] == "2fasts" else [])
        try:
            est = LC.malltail_fee_usd(b["weight_lb"], table)
        except LC.CostError:
            for g in groups:
                res[g]["over_table"] += 1
            continue
        err = (est - b["fee"]) / b["fee"]
        if b["single_cat"] is not None:
            w = weights.get(PURCHASE_TO_TAX.get(b["single_cat"], ""), weights["_unknown"])
            try:
                lo, hi = LC.malltail_fee_usd(w["min_lb"], table), LC.malltail_fee_usd(w["max_lb"], table)
                hit = lo <= b["fee"] * (1 + TOLERANCE) and b["fee"] * (1 - TOLERANCE) <= hi
            except LC.CostError:
                hit = False
        for g in groups:
            r = res[g]
            r["n"] += 1
            r["within"] += abs(err) <= TOLERANCE
            r["errors"].append(err)
            if b["single_cat"] is not None:
                r["range_n"] += 1
                r["range_hit"] += hit
    return res


def report(res: dict) -> None:
    print(f"## G1: 실측 무게 → 몰테일 요금표 배송비, ±{TOLERANCE:.0%} 이내 비율 (통과 기준 {G1_PASS:.0%}, 몰테일 상자에만 적용)")
    print(f"  {'그룹':<14}{'상자':>5}{'이내':>6}{'비율':>8}{'오차중앙':>9}{'범위포함':>10}{'표 초과':>8}")
    for g in sorted(res, key=lambda k: (k.split(':')[0] != 'malltail', k)):
        r = res[g]
        rate = r["within"] / r["n"] if r["n"] else 0
        med = f"{median(r['errors']):+.0%}" if r["errors"] else "-"
        rng = f"{r['range_hit']}/{r['range_n']}" if r["range_n"] else "-"
        mark = ("  통과" if rate >= G1_PASS else "  미달") if g == "malltail" else ""
        print(f"  {g:<14}{r['n']:>5}{r['within']:>6}{rate:>8.0%}{med:>9}{rng:>10}{r['over_table']:>8}{mark}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--purchase-db", default=DEFAULT_DIR)
    ap.add_argument("--rates", default=str(LC.RATE_TABLE_PATH))
    ap.add_argument("--weights", default=str(LC.CATEGORY_WEIGHT_PATH))
    a = ap.parse_args(argv)
    con = sqlite3.connect(f"file:{os.path.join(a.purchase_db, 'purchases.db')}?mode=ro", uri=True)
    boxes = load_boxes(con)
    print(f"실측 상자 {len(boxes)}개: " + ", ".join(f"{fw} {sum(b['forwarder'] == fw for b in boxes)}"
                                             for fw in sorted({b['forwarder'] for b in boxes})))
    try:
        table, weights = LC.load_rate_table(a.rates), LC.load_category_weight(a.weights)
    except LC.RateTableMissing as e:
        print(f"백테스트 중단: {e}\n  → data/rates/malltail_us_air.json 의 brackets 를 몰테일 공식 요금표로 채운 뒤 다시 실행")
        return 2
    report(evaluate(boxes, table, weights))
    return 0


if __name__ == "__main__":
    sys.exit(main())

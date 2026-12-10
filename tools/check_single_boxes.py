"""
G1 검증 세트 점검 (설계 dealondo-landed-judge 0-2). 읽기만 한다.

입력:
  - purchases.db (purchase-db 의 buydb 결과. 노션 '구매 아이템'의 원천이라 노션 CSV 대신 쓴다)
  - data/raw/<배대지>/requests.json (배대지 사이트에서 수집한 원본)

출력:
  1. 배대지별 상자 수, 무게 보유, 배송비 보유, 단일 상품 상자 수
  2. 단일 상품 판정 불일치: purchases.db 에선 상품 1개인데 원본 신청서엔 품목이 2개 이상인 상자(또는 반대)
  3. 원본 필드 보유율(특히 2fasts)
  4. G1에 쓸 수 있는 상자(무게·배송비 둘 다 있음)의 배대지·연도별 분포

사용: python tools/check_single_boxes.py [--purchase-db F:\\dealondo\\purchase-db\\data]
"""
from __future__ import annotations

import argparse, json, os, sqlite3, sys
from collections import Counter, defaultdict

DEFAULT_DIR = r"F:\dealondo\purchase-db\data"
FORWARDERS = ("malltail", "2fasts", "ohmyzip")


def load_raw(raw_dir: str) -> dict[str, dict[str, dict]]:
    """{배대지: {request_no: 원본 행}}"""
    out: dict[str, dict[str, dict]] = {}
    for fw in FORWARDERS:
        p = os.path.join(raw_dir, fw, "requests.json")
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as f:
            rows = json.load(f)
        out[fw] = {str(r.get("request_no")): r for r in rows}
    return out


def raw_qty(r: dict) -> int:
    return sum(int(i.get("qty") or 1) for i in (r.get("items") or []))


def field_coverage(rows: list[dict]) -> dict[str, float]:
    keys = sorted({k for r in rows for k in r if k != "items"})
    n = len(rows) or 1
    return {k: sum(r.get(k) not in (None, "", []) for r in rows) / n for k in keys}


def check(con: sqlite3.Connection, raw: dict[str, dict[str, dict]]) -> dict:
    ships = con.execute("SELECT id, forwarder, request_no, weight_lb, ship_fee_usd, requested_at FROM shipments").fetchall()
    item_qty: dict[int, int] = defaultdict(int)
    for sid, qty in con.execute("SELECT shipment_id, qty FROM items WHERE shipment_id IS NOT NULL"):
        item_qty[sid] += int(qty or 1)

    print("## 1. 배대지별 상자")
    print(f"  {'배대지':<10}{'상자':>6}{'무게':>6}{'배송비':>7}{'단일상품':>9}{'G1가능':>8}")
    by_fw: dict[str, Counter] = defaultdict(Counter)
    g1_years: Counter = Counter()
    for sid, fw, req, w, fee, req_at in ships:
        c = by_fw[fw]
        c["상자"] += 1
        c["무게"] += w is not None
        c["배송비"] += fee is not None
        c["단일상품"] += item_qty.get(sid) == 1
        if w is not None and fee is not None:
            c["G1가능"] += 1
            g1_years[(fw, (req_at or "")[:4] or "?")] += 1
    for fw, c in sorted(by_fw.items()):
        print(f"  {fw:<10}{c['상자']:>6}{c['무게']:>6}{c['배송비']:>7}{c['단일상품']:>9}{c['G1가능']:>8}")

    print("\n## 2. 단일 상품 판정 불일치 (purchases.db 품목 수 vs 원본 신청서 품목 수)")
    mism = []
    for sid, fw, req, *_ in ships:
        r = raw.get(fw, {}).get(str(req))
        if r is None or sid not in item_qty:
            continue
        db_single, raw_single = item_qty[sid] == 1, raw_qty(r) == 1
        if db_single != raw_single:
            mism.append((fw, req, item_qty[sid], raw_qty(r)))
    print(f"  비교한 상자: {sum(1 for s in ships if s[0] in item_qty and str(s[2]) in raw.get(s[1], {}))}, 불일치: {len(mism)}")
    for fw, req, a, b in mism[:30]:
        print(f"  {fw:<10}{req:<16} db={a}  원본={b}")

    print("\n## 3. 원본 필드 보유율")
    for fw, rows in raw.items():
        cov = field_coverage(list(rows.values()))
        shown = ", ".join(f"{k} {v:.0%}" for k, v in cov.items() if k in
                          ("weight_lb", "ship_fee_usd", "goods_total_usd", "us_shipping_usd", "us_tax_usd",
                           "local_tax_usd", "box_no", "requested_at", "store"))
        print(f"  {fw:<10}{len(rows):>4}건  {shown}")

    print("\n## 4. G1 가능 상자(무게·배송비 있음)의 배대지·연도")
    for (fw, y), n in sorted(g1_years.items()):
        print(f"  {fw:<10}{y:<6}{n:>5}")
    return {"by_fw": by_fw, "mismatch": mism, "g1_years": g1_years}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--purchase-db", default=DEFAULT_DIR, help="purchases.db 와 raw/ 가 있는 폴더")
    a = ap.parse_args(argv)
    db = os.path.join(a.purchase_db, "purchases.db")
    if not os.path.exists(db):
        print(f"purchases.db 없음: {db}")
        return 2
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)       # 읽기 전용
    check(con, load_raw(os.path.join(a.purchase_db, "raw")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

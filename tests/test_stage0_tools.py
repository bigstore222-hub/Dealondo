"""0단계 점검 스크립트 검사. 실행: python tests/test_stage0_tools.py"""
import io, os, sqlite3, sys
from contextlib import redirect_stdout
from datetime import datetime, timezone

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scraper"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import deal_log as DL
import audit_data, check_single_boxes

NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)


def _deal_db():
    c = sqlite3.connect(":memory:"); DL.ensure(c)
    ins = ("INSERT INTO deal_log(deal_key, source, category, stage, seen_count, first_seen, last_seen, price_last, price_min)"
           " VALUES (?,?,?,?,?,?,?,?,?)")
    c.execute(ins, ("lowest", "s", "beauty", "published", 5, "2026-11-01T00:00:00+00:00", "2026-12-09T00:00:00+00:00", 10, 10))
    c.execute(ins, ("notlow", "s", "beauty", "published", 5, "2026-11-01T00:00:00+00:00", "2026-12-09T00:00:00+00:00", 12, 10))
    c.execute(ins, ("nolive", "s", "", "published", 5, "2026-11-01T00:00:00+00:00", "2026-12-09T00:00:00+00:00", 10, 10))
    c.execute(ins, ("young", "s", "zzz", "published", 5, "2026-12-01T00:00:00+00:00", "2026-12-09T00:00:00+00:00", 10, 10))
    for k in ("lowest", "notlow", "young"):
        c.execute("INSERT INTO deal_obs(deal_key, at, price, origin) VALUES (?,?,?,?)", (k, "2026-12-09", 10, "live"))
    c.execute("INSERT INTO deal_obs(deal_key, at, price, origin) VALUES ('nolive','2026-12-09',10,'git')")
    return c


def test_badge_rules():
    with redirect_stdout(io.StringIO()) as out:
        r = audit_data.audit(_deal_db(), NOW)
    b = r["badge"]
    assert (b["관측 최저"], b["배지 없음(최저 아님)"], b["이력 부족"]) == (1, 1, 2), b   # young: D<14, nolive: live 없음
    assert "미상(빈 값)" in out.getvalue() and "미상(맵에 없음)" in out.getvalue()


def test_single_box_mismatch():
    c = sqlite3.connect(":memory:")
    c.executescript("""CREATE TABLE shipments(id INTEGER PRIMARY KEY, forwarder TEXT, request_no TEXT, weight_lb REAL,
                         ship_fee_usd REAL, requested_at TEXT);
                       CREATE TABLE items(id INTEGER PRIMARY KEY, shipment_id INTEGER, qty INTEGER);
                       INSERT INTO shipments VALUES (1,'malltail','A',3,17.5,'2026-08-27'),(2,'malltail','B',NULL,9,'2026');
                       INSERT INTO items VALUES (1,1,1),(2,2,1);""")
    raw = {"malltail": {"A": {"items": [{"qty": 1}, {"qty": 1}]}, "B": {"items": [{"qty": 1}]}}}
    with redirect_stdout(io.StringIO()):
        r = check_single_boxes.check(c, raw)
    assert r["mismatch"] == [("malltail", "A", 1, 2)], r["mismatch"]
    assert r["by_fw"]["malltail"]["G1가능"] == 1                     # B 는 무게 없음


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)

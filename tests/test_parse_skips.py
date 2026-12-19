"""파서 건너뜀 집계(parse_stats)·Amazon 통화 방어·source_run.n_skipped·감시 경보 검사.
실행: python -m pytest tests/test_parse_skips.py"""
import os, sqlite3, sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as N
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import parse_stats, parsers, scheduler, sources_camel, store

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def mem():
    c = sqlite3.connect(":memory:")
    c.executescript(store.SCHEMA)
    return c


# --- Camel: 형식이 깨진 항목만 센다(오래된 항목·정상 필터는 세지 않는다)
def _item(title, asin="B0AAAAAAAA", age_h=1):
    pub = (NOW - timedelta(hours=age_h)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    return (f"<item><title>{title}</title><link>https://camelcamelcamel.com/product/{asin}</link>"
            f"<pubDate>{pub}</pubDate></item>")


def test_camel_counts_only_broken_items():
    good = "Gadget - down 20.00% ($20.00) to $80.00 from $100.00"
    xml = ("<rss><channel>" + _item(good, "B0AAAAAAAA") + _item("totally different title", "B0BBBBBBBB")
           + _item(good, "B0CCCCCCCC", age_h=48) + "</channel></rss>")        # 두 번째는 형식 오류, 세 번째는 정상 필터(오래됨)
    parse_stats.take()
    rows = sources_camel.parse_feed(xml, now=NOW)
    assert len(rows) == 1
    assert parse_stats.take() == 1


# --- Amazon: 원화 조각·상한 초과는 건너뛰고 센다
def _amz(asin, price, extra=""):
    return (f'{{"asin":"{asin}","title":"A product title long enough","link":"/x/dp/{asin}",'
            f'"price":{{"priceToPay":{{"price":"{price}"}},"basisPrice":{{"price":"999999.00"}}}}{extra}}}')


SITE = N(base_url="https://www.amazon.com")


def test_amazon_skips_krw_and_absurd_usd_and_counts():
    html = _amz("B0AAAAAAAA", "50.00") + _amz("B0BBBBBBBB", "50.00", ',"note":"₩"') + _amz("B0CCCCCCCC", "568,570.75")
    parse_stats.take()
    rows = parsers.amazon(html, SITE)
    assert [r["url"].rsplit("/", 1)[-1] for r in rows] == ["B0AAAAAAAA"]
    assert parse_stats.take() == 2


# --- source_run 기록과 _collect
def test_log_run_stores_skipped():
    c = mem()
    store.log_run(c, "x", True, 3, skipped=7)
    assert c.execute("SELECT n_deals, n_skipped FROM source_run").fetchone() == (3, 7)


def test_collect_passes_skipped_count():
    c = mem()

    def fn():
        parse_stats.skip(4)
        return [object(), object()]

    scheduler._collect(c, "T1", "src", "label", fn)
    assert c.execute("SELECT n_deals, n_skipped FROM source_run").fetchone() == (2, 4)


def test_collect_does_not_leak_skips_between_sources():
    c = mem()
    parse_stats.skip(5)                       # 앞선 수집이 남긴 잔여
    scheduler._collect(c, "T1", "src", "label", lambda: [object()])
    assert c.execute("SELECT n_skipped FROM source_run").fetchone() == (0,)


# --- 감시
def _runs(c, src, n_deals, n_skipped, count=1):
    t = (NOW - timedelta(hours=1)).isoformat(timespec="seconds")
    for _ in range(count):
        c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error, n_skipped) VALUES (?,?,1,?,'',?)",
                  (src, t, n_deals, n_skipped))


def test_health_alerts_when_many_items_skipped():
    c = mem()
    _runs(c, "camelcamelcamel", 5, 8)         # 13개 중 8개(62%) 건너뜀
    keys = [k for k, _ in scheduler.health_problems(c, NOW, inbox=os.devnull)]
    assert "skip:camelcamelcamel" in keys


def test_health_ignores_small_or_low_ratio():
    c = mem()
    _runs(c, "tiny", 1, 3)                    # 비율은 높지만 총 4개 → 표본 부족
    _runs(c, "fine", 40, 2)                   # 42개 중 2개(5%)
    keys = [k for k, _ in scheduler.health_problems(c, NOW, inbox=os.devnull)]
    assert not any(k.startswith("skip:") for k in keys)


def test_health_ignores_runs_outside_window():
    c = mem()
    old = (NOW - timedelta(hours=scheduler.SKIP_WINDOW_H + 2)).isoformat(timespec="seconds")
    c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error, n_skipped) VALUES ('s',?,1,2,'',30)", (old,))
    keys = [k for k, _ in scheduler.health_problems(c, NOW, inbox=os.devnull)]
    assert "skip:s" not in keys


# --- 기존 DB(버전 2, n_skipped 없음)가 연결 시 컬럼을 얻는다
def test_existing_v2_db_gets_n_skipped(tmp_path):
    p = str(tmp_path / "v2.db")
    o = sqlite3.connect(p)
    o.execute("CREATE TABLE source_run (source TEXT, started_at TEXT, ok INTEGER, n_deals INTEGER, error TEXT)")
    o.execute("INSERT INTO source_run VALUES ('x','2026-12-01T00:00:00+00:00',1,3,'')")
    o.execute("PRAGMA user_version=2")
    o.commit(); o.close()
    c = store.connect(p)
    assert c.execute("SELECT n_deals, n_skipped FROM source_run").fetchone() == (3, 0)
    assert c.execute("PRAGMA user_version").fetchone()[0] == store._SCHEMA_VERSION
    c.close()

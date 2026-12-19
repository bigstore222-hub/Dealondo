"""price_history 적재 규칙·통화 분리·마이그레이션 검사. 실행: python -m pytest tests/test_store_history.py"""
import os, sqlite3, sys
from types import SimpleNamespace as N
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import store


def mem():
    c = sqlite3.connect(":memory:")
    c.executescript(store.SCHEMA)
    return c


def D(url="https://x.com/p/1", price=10.0, cur="USD", source="x.com"):
    return N(source=source, title="Thing", url=url, price_current=price, currency=cur, brand="", signals={})


def at(monkeypatch, iso):
    monkeypatch.setattr(store, "_now", lambda: iso)


def rows(c):
    return c.execute("SELECT price, currency, scraped_at FROM price_history ORDER BY id").fetchall()


def test_same_day_same_price_not_stored_again(monkeypatch):
    c = mem()
    at(monkeypatch, "2026-12-01T01:00:00+00:00"); store.record_prices(c, [D()])
    at(monkeypatch, "2026-12-01T01:15:00+00:00"); store.record_prices(c, [D()])
    assert len(rows(c)) == 1


def test_price_change_and_new_day_are_stored(monkeypatch):
    c = mem()
    at(monkeypatch, "2026-12-01T01:00:00+00:00"); store.record_prices(c, [D(price=10)])
    at(monkeypatch, "2026-12-01T02:00:00+00:00"); store.record_prices(c, [D(price=8)])      # 같은 날 변동
    at(monkeypatch, "2026-12-02T02:00:00+00:00"); store.record_prices(c, [D(price=8)])      # 다음 날 하트비트
    assert [r[0] for r in rows(c)] == [10, 8, 8]


def test_duplicate_key_in_one_run_keeps_lowest(monkeypatch):
    c = mem()
    at(monkeypatch, "2026-12-01T01:00:00+00:00")
    store.record_prices(c, [D(price=30), D(price=35), D(price=50)])
    assert [r[0] for r in rows(c)] == [30]


def test_currency_change_is_new_row(monkeypatch):
    c = mem()
    at(monkeypatch, "2026-12-01T01:00:00+00:00"); store.record_prices(c, [D(price=10, cur="USD")])
    at(monkeypatch, "2026-12-01T02:00:00+00:00"); store.record_prices(c, [D(price=10, cur="KRW")])
    assert [r[1] for r in rows(c)] == ["USD", "KRW"]


def test_gate_rejects_bad_values(monkeypatch):
    c = mem()
    at(monkeypatch, "2026-12-01T01:00:00+00:00")
    bad = [D(url=f"https://x.com/{i}", price=p) for i, p in
           enumerate([0, None, float("nan"), float("inf"), -5, 99999.0, 100000.0])]
    ok_krw = D(url="https://x.com/krw", price=14_722_627.74, cur="KRW")       # 원화는 상한이 다르다
    store.record_prices(c, bad + [ok_krw])
    assert [r[0] for r in rows(c)] == [14_722_627.74]


def _seed(c, key, currency, price, day):
    c.execute("INSERT INTO price_history(deal_key, source, price, currency, scraped_at) VALUES (?,?,?,?,?)",
              (key, "x.com", price, currency, f"2026-12-{day:02d}T00:00:00+00:00"))


def test_history_ignores_other_currency():
    c = mem()
    d = D()
    k = store.deal_key(d)
    for day in (1, 2, 3, 4):
        _seed(c, k, "USD", 20 + day, day)
    _seed(c, k, "KRW", 5.0, 5)            # 통화가 다른 값은 최저가에 섞이면 안 된다
    store.enrich_with_history(c, [d])
    assert d.price_alltime_low == 21
    assert store.history_series(c, {"url": d.url, "source": d.source, "title": d.title}, days=3650)[-1][1] != 5.0


def test_legacy_null_currency_counts_as_usd():
    c = mem()
    d = D()
    k = store.deal_key(d)
    for day in (1, 2, 3, 4):
        _seed(c, k, None, 30 - day, day)
    store.enrich_with_history(c, [d])
    assert d.price_alltime_low == 26


def test_migration_compacts_dedupes_and_sets_version(tmp_path):
    p = str(tmp_path / "old.db")
    o = sqlite3.connect(p)           # 구버전 스키마: currency·price_last 없음, 같은 (키, 시각) 중복·연속 동일가 포함
    o.execute("CREATE TABLE price_history (id INTEGER PRIMARY KEY AUTOINCREMENT, deal_key TEXT, source TEXT, "
              "price REAL, scraped_at TEXT)")
    data = [("k", 30, "2026-12-01T01:00:00+00:00"), ("k", 35, "2026-12-01T01:00:00+00:00"),   # 같은 시각 중복 → 30 유지
            ("k", 30, "2026-12-01T01:15:00+00:00"), ("k", 30, "2026-12-01T01:30:00+00:00"),   # 같은 날 동일가 → 제거
            ("k", 30, "2026-12-02T01:00:00+00:00"), ("k", 25, "2026-12-02T02:00:00+00:00")]
    o.executemany("INSERT INTO price_history(deal_key, source, price, scraped_at) VALUES (?,'x',?,?)", data)
    pre = o.execute("SELECT MIN(price), MIN(scraped_at) FROM price_history").fetchone()
    o.commit(); o.close()

    c = store.connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == store._SCHEMA_VERSION
    assert [r[0] for r in c.execute("SELECT price FROM price_history ORDER BY id")] == [30, 30, 25]
    assert c.execute("SELECT MIN(price), MIN(scraped_at) FROM price_history").fetchone() == pre   # 불변식
    assert c.execute("SELECT price, currency FROM price_last WHERE deal_key='k'").fetchone() == (25, None)
    assert {r[1] for r in c.execute("PRAGMA table_info(price_history)")} >= {"currency"}
    try:
        c.execute("INSERT INTO price_history(deal_key, source, price, scraped_at) VALUES ('k','x',1,"
                  "'2026-12-02T01:00:00+00:00')")
        raise AssertionError("UNIQUE 인덱스가 없다")
    except sqlite3.IntegrityError:
        pass
    c.close()
    store.connect(p).close()          # 두 번째 연결은 마이그레이션을 다시 하지 않는다(멱등)

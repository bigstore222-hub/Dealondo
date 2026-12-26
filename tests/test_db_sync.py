import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import db_sync  # noqa: E402


def deal(i, source="woot.com"):
    return {"id": str(i), "source": source, "price_current": 10, "price_list": 20, "title": "t"}


class FakeRest:
    def __init__(self, live):
        self.live, self.patched = live, []

    def upsert(self, table, rows, conflict, returning=False):
        keys = [r[conflict] for r in rows]
        assert len(keys) == len(set(keys)), "duplicate conflict key in one batch"
        return [{**r, "id": r.get("id", n)} for n, r in enumerate(rows)]

    def call(self, method, path, body=None, prefer=""):
        if method == "PATCH" and path.startswith("deals"):
            self.patched.append(path)
        return [{"id": i} for i in self.live] if path.startswith("deals?select") else []


def test_variant_domains_share_one_store():
    p = db_sync.plan([deal(1), deal(2, "woot!.com"), deal(3, "ebay.io"), deal(4, "ebay.com"), deal(5, "a.co")])
    assert sorted(p["stores"]) == ["amazon", "ebay", "woot"]
    db_sync.sync(p, FakeRest([]))


def test_backlog_expires_but_half_empty_board_does_not():
    old = ["old%d" % i for i in range(1000)]
    full = db_sync.sync(db_sync.plan([deal(i) for i in range(200)]), FakeRest(old))
    assert full["deals_expired"] == 1000
    rest = FakeRest(old)
    assert db_sync.sync(db_sync.plan([deal(i) for i in range(30)]), rest)["deals_expired"] == 0
    assert rest.patched == []


def test_priceless_sale_event_is_synced_with_null_price():
    row = db_sync.plan([{**deal(1), "price_current": None, "price_list": None}])["rows"][0]
    assert row["price_usd"] is None and row["was_usd"] is None

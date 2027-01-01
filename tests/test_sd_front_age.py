"""슬릭딜 첫 화면 딜의 24시간 알림 제한(store.stale_sd_front). 실행: python -m pytest tests/test_sd_front_age.py -q"""
import os, sqlite3, sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import store  # noqa: E402


def db(*rows):
    c = sqlite3.connect(":memory:"); c.executescript(store.SCHEMA)
    for thread, hours_ago in rows:
        posted = "" if hours_ago is None else (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
        c.execute("INSERT INTO sd_votes(thread, posted_at) VALUES (?,?)", (thread, posted))
    return c


def deal(thread, source="laptop:slickdeals_front"):
    return NS(source=source, url=f"https://slickdeals.net/f/{thread}-some-title")


def test_older_than_a_known_old_thread_is_stale():
    c = db(("20600500", 30))
    assert store.stale_sd_front(c, deal(20600121))
    assert store.stale_sd_front(c, deal(20600500))


def test_newer_or_unproven_is_kept():
    c = db(("20600000", 30), ("20600500", 2), ("20600900", None))
    assert not store.stale_sd_front(c, deal(20600121))
    assert not store.stale_sd_front(db(), deal(20600121))


def test_other_sources_untouched():
    assert not store.stale_sd_front(db(("20600500", 30)), deal(20600121, "slickdeals:amazon.com"))

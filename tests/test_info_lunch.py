"""점심 데이터 글(오늘의 면세 딜 3)은 블프 시즌과 무관하게 매일 슬롯이 열린다 — info_posts.due."""
import datetime as dt, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import info_posts as IP

KST = dt.timezone(dt.timedelta(hours=9))


def test_lunch_slot_open_after_black_friday():
    now = dt.datetime(2026, 12, 16, 12, 30, tzinfo=KST)
    assert IP.due({}, now) == ("2026-12-16-lunch", "lunch")


def test_lunch_slot_closed_once_posted_and_outside_window():
    now = dt.datetime(2026, 12, 16, 12, 30, tzinfo=KST)
    done = {"info": {"slots": {"2026-12-16-lunch": {"status": "posted", "tries": 1}}, "log": []}}
    assert IP.due(done, now) is None
    assert IP.due({}, now.replace(hour=15)) is None

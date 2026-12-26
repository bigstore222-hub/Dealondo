import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import tg_inbox as TI  # noqa: E402


def rank(brand, title, day=dt.date(2026, 12, 28)):
    return TI.trial_rank({"brand": brand, "title": title}, day)


def test_trial_prefers_brand_then_winter_and_expires():
    assert rank("UGG", "Classic Boots") > rank("Polo Ralph Lauren", "Oxford Shirt") > rank("Coach", "Wool Coat")
    assert rank("Coach", "Wool Coat") > rank("Coach", "Leather Bag") > rank("Coach", "Slide Sandals")
    assert rank("Coach", "Button-Down Shirt") == 0
    assert rank("UGG", "Classic Boots", dt.date(2027, 1, 10)) == 0

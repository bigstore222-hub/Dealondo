"""브랜드 없이 접수된 딜의 이름(2026-12-14): 카드에 '스마트워치'·'백팩'만 뜨던 문제."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import brands  # noqa: E402
import generic_parser as G  # noqa: E402
import kr_names as K  # noqa: E402

CASES = [
    ("Garmin vívoactive 5 GPS Smartwatch, Orchid", "가민 스마트워치"),
    ("Harman Kardon Onyx Studio 8 Portable Stereo Bluetooth Speaker (3 Colors)", "하만카돈 블루투스 스피커"),
    ("The North Face Vault Everyday Laptop Backpack, Anthracite Grey, One Size", "노스페이스 백팩"),
    ("Marshall Acton III Bluetooth Home Speaker - Cream/Black", "마샬 스피커"),
]


def test_leading_brand_is_found():
    for title, want in CASES:
        brand = brands.lead_brand(title)[0]
        assert K.board_title(brand, title) == want, (brand, K.board_title(brand, title))


def test_no_false_brand():
    for title in ("Energy Drinks 12-Pack", "Ring Light with Tripod", "Carrying Case for Apple Watch"):
        assert brands.lead_brand(title)[0] == "", title


def test_short_brand_with_line_name():
    assert K.brand_kr("Ugg M Knit") == "어그"


def test_icon_alt_is_not_a_product_name():
    assert G.alt_title('<img alt="arrow icon"><img alt="Carhartt Work Jacket">') == "Carhartt Work Jacket"

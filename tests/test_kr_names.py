"""kr_names: 사양의 SSD·'Double Ring' 을 품목으로 읽던 오판(2026-12-12)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import kr_names as K  # noqa: E402

CASES = [
    ("", "Acer Swift 16 AI 16“ Intel Core Ultra X7 358H 16GB 1TB SSD Win11 Refurbished", "노트북"),
    ("", "Firebat F1 Mini PC: Ryzen5 Pro 7640HS, 24GB RAM, 512GB SSD", "미니PC"),
    ("Philips", 'Philips 9.8" LED Double Ring Flush Mount Ceiling Light', "천장등"),
]


def test_reported_titles():
    for brand, title, want in CASES:
        assert K.board_title(brand, title).endswith(want), K.board_title(brand, title)
        assert K.item_kr(title) == want, (title, K.item_kr(title))   # 스레드 글도 같은 판정
    assert K.kind(CASES[0][1]) == K.kind(CASES[1][1]) == "electronics"
    assert K.kind(CASES[2][1]) == "etc"


def test_real_parts_and_jewelry_unchanged():
    assert K.item_kr("Samsung 990 Pro 2TB NVMe SSD") == "SSD"
    assert K.item_kr("Philips LED Light Bulb 2700K") == "전구"
    assert K.item_kr("Pandora Sterling Silver Ring") == "반지"
    assert K.item_kr("Swissgear 17 inch Laptop Backpack") == "백팩"
    assert K.item_kr("Apple iPad Air 11-inch M2 128GB Tablet") == "태블릿"
    assert K.board_title("Dell", "Dell Slim Desktop ECS1250 w/Core i3, 512GB SSD, 8GB RAM").endswith("데스크톱 PC")


def test_roll_top_pack_is_backpack_not_top():
    title = "Patagonia Fieldsmith Roll-Top Pack for $47 for members"
    assert K.item_kr(title) == "백팩"
    assert K.board_title("Patagonia", title).endswith("백팩")
    assert K.item_kr("Nike Crop Top") == "상의"   # 진짜 상의는 그대로

"""Nordstrom Rack 브랜드: 주소의 상품명이 잘려 있어도 상품명 첫 단어가 브랜드에 붙지 않아야 한다."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import parsers  # noqa: E402


@pytest.mark.parametrize("slug,title,brand", [
    ("tommy-hilfiger-three-quarter-puffer", "Three-Quarter Puffer Coat", "Tommy Hilfiger"),
    ("calvin-klein-two-button-wool-blend", "Two Button Wool Blend Suit Set", "Calvin Klein"),
    ("vince-camuto-adria", "Adria Faux Leather Knee High Boot", "Vince Camuto"),
    ("rachael-ray-6-piece-kitchen-tool", "6-Piece Kitchen Tool Set", "Rachael Ray"),
    ("kate-spade-new-york-kara-loafer-women", "Kara Loafer", "Kate Spade New York"),
    ("vince-pleated-a-line-halter-dress", "Pleated A-Line Halter Dress", "Vince"),
])
def test_slug_to_brand(slug, title, brand):
    assert parsers._slug_to_brand(f"/s/{slug}/1", title) == brand

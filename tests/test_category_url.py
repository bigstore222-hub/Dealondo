"""모음(카테고리) 페이지가 딜로 올라가던 문제(2027-01-01 carhartt)."""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import generic_parser as G  # noqa: E402
import sources  # noqa: E402

SITE = SimpleNamespace(base_url="https://www.carhartt.com", name="Carhartt")


def _tile(path, title):
    return (f'<li class="product-tile"><a href="{path}"><img alt="{title}">{title}</a>'
            f'<span>$50.00</span> <span>$150.00</span></li>')


def test_category_tile_is_not_a_deal():
    html = _tile("/c/gift-guides-mens-stocking-stuffers", "Gifts for Him")
    assert G.parse(html, SITE) == []
    assert sources.generic_sale_parser(html, SITE) == []     # 근접 패턴 폴백에서도 빠진다


def test_product_tile_still_parsed():
    html = _tile("/product/105000/work-jacket", "Work Jacket") + _tile("/c/gift-guides", "Gifts for Her")
    assert [r["title"] for r in G.parse(html, SITE)] == ["Work Jacket"]


def test_other_sites_untouched():
    assert not G.is_category_url("https://www.example.com/c/12345")


def test_shopify_collection_is_not_a_deal():
    assert G.is_category_url("https://www.100percent.com/collections/moto-mtb-goggles")
    assert not G.is_category_url("https://x.com/collections/sale/products/work-jacket")
    assert not G.is_category_url("https://x.com/products/work-jacket")

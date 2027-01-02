"""carhartt.com /c/sale 상품 격자 파서(fixture 는 2027-01-01 실응답에서 카드 2개)."""
import os
import sys
from types import SimpleNamespace

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "scraper"))
import parsers  # noqa: E402
import watchlist  # noqa: E402

SITE = SimpleNamespace(base_url="https://www.carhartt.com", name="Carhartt")
with open(os.path.join(HERE, "..", "scraper", "fixtures", "carhartt_sale.html"), encoding="utf-8") as f:
    HTML = f.read()


def test_sale_cards():
    rows = parsers.REGISTRY["carhartt.com"](HTML, SITE)
    assert [(r["title"], r["price_current"], r["price_list"]) for r in rows] == [
        ("Paxton 1/4-Zip Sweatshirt", 52.49, 69.99),
        ("Women's Sawyer Script Logo Sweatshirt", 37.49, 49.99),
    ]
    assert all("/product/" in r["url"] and r["image"] for r in rows)


def test_no_list_price_is_not_a_deal():
    assert parsers.carhartt(HTML.replace("strike-through", "plain"), SITE) == []


def test_not_cheaper_is_not_a_deal():
    assert parsers.carhartt(HTML.replace("$52.49", "$69.99").replace("$37.49", "$49.99"), SITE) == []


def test_sale_path():
    assert watchlist.SALE_PATHS["carhartt.com"] == ["/c/sale"]

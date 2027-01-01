"""제목에서 브랜드 읽기와 딜보드 상한. 실행: python -m pytest tests/test_brand_title.py -q"""
import os, sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import brands, curate, sources  # noqa: E402


@pytest.mark.parametrize("title,brand", [
    ("6-Pack 28-Oz Cento Organic Certified San Marzano Tomatoes", "Cento"),
    ("Lugz Men's Palmer Lace-Up Boots", "Lugz"),
    ("CXK 23g Bluetooth Open Ear Air Conduction Headphones", "CXK"),
    ("KINGROON 10kg Mixed-Color HS-PETG 3D Printer Filament", "KINGROON"),
    ("Select Stores: 2-Pk 4Ah DEWALT 20V MAX XR Batteries", "DEWALT"),
    ("Costco Members: 10-Pc Pyrex Glass Food Storage Set", "Pyrex"),
    ('50" Vizio Quantum 4K QLED HDR Smart TV', "Vizio"),
    ("5x 1KG Spools Elegoo PETG-GF Filament", "Elegoo"),
    ("(Refurb: Premium) Dyson V10 Animal+ Cordless Vacuum", "Dyson"),
    ("Open Box Excellent: Lenovo Yoga 7i 2-in-1", "Lenovo"),
    ("Suitisbest Leather Bands Compatible for Apple Watch", "Suitisbest"),
])
def test_title_brand(title, brand):
    assert brands.title_brand(title) == brand


@pytest.mark.parametrize("title", ["$100 Wayfair eGift Card", "Roundtrip Airfare: New York to Punta Cana",
                                   "Leather Case Compatible for Apple Watch", "Select Accounts: Your Next Meal", "", "25% Off"])
def test_title_brand_does_not_guess(title):
    assert brands.title_brand(title) == ""


def test_listed_brand_gets_known_cap_and_unlisted_stays_one():
    rows = [{"brand": b, "score": 90 - i, "brand_tier": "unknown"} for i, b in enumerate(["Milwaukee"] * 6 + ["Adornia"] * 3)]
    kept = [r["brand"] for r in curate.cap_per_brand(rows)]
    assert kept.count("Milwaukee") == curate.BRAND_CAP["known"] and kept.count("Adornia") == 1

"""전압 판정: 동봉품 단어(온도계·컵·부속)가 고전력 가전을 통과시키던 문제(2026-12-15 닌자 에어프라이어 HOT 알림)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import filter_engine as fe  # noqa: E402

HIGH = [
    "Ninja DualZone 10-Qt Smart Dual Basket Air Fryer w/ Smart Thermometer (Grey) for $130 at Amazon",
    "Ninja Professional Blender with 2 Cups",
    "Shark Navigator Vacuum w/ Attachments",
    "Keurig K-Mini K-Cup Pod Coffee Maker",
    "Keurig K-Express Coffee Maker, Single Serve K-Cup Pod",
    "Breville Espresso Machine + Coffee Beans",
    "Instant Pot Duo Crisp + Air Fryer with Extra Cover",
    "Instant Vortex Air Fryer for $60 at Amazon",
    "De'Longhi Dedica Maestro 50oz Espresso Machine with Milk Frother",
]
NOT_HIGH = [
    "Keurig K-Cup Pods, 96 Count",
    "Air Fryer Accessories Set",
    "HEPA Filter for Dyson Vacuum",
    "Meat Thermometer for Smoker",
    "Ninja Blast Portable Blender",
    "Tineco Vacuum with Rechargeable Battery",
    "Samsung Soundbar + Wireless Subwoofer",
    "Coleman Propane Griddle",
    "Amazon Saver, Coffee Pods, Variety Pack Compatible with Keurig 2.0",
    "Cascade Lemon Platinum Plus Detergent Dishwasher Pods (57-Count)",
    "Lavazza Super Crema Whole Bean Coffee, Medium Espresso Roast, 2.2 lb Bag",
    "120-Ct Bestpresso for Nespresso Original Coffee Pods (Variety Pack)",
    "Stainless Steel Espresso Cup for Latte Art",
    'Greenworks - 15" Pressure Washer Surface Cleaner Attachment',
    "JBL Bar 500 - 5.1-channel Soundbar with Subwoofer",
]


def verdict(title):
    return fe.us_voltage(fe.Deal(title=title, url="u", source="slickdeals", source_tier=1))


def test_bundled_extra_does_not_exempt_appliance():
    for t in HIGH:
        assert verdict(t) == "high", t


def test_accessories_and_no_mains_still_pass():
    for t in NOT_HIGH:
        assert verdict(t) != "high", (verdict(t), t)

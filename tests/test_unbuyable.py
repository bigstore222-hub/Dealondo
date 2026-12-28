"""매장 픽업·유료 회원 전용 제외(H13)와 리퍼 감점 — 제목은 2026-12-28 딜보드 실측."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scraper"))
import filter_engine as fe  # noqa: E402

BLOCK = [
    "Nike Girls' 7-16 Club Fleece Wide-Leg Sweatpants (Black, S-XL) $13.46 + Free Pickup @ Macy's",
    "PETLIBRO Scout 1080p Pan-Tilt Smart AI Pet Security Camera (Coffee) $24 + Free Store Pickup at Best Buy",
    "Select Micro Center Stores: Apple Mac Studio Desktop $2800 + Free Pickup",
    "Select Costco Stores: COSCO 5-in-1 Convertible Hand Truck $120 (In-Store Only)",
    "Samsung EDU/EPP Galaxy buds 4 and a free case $78.66",
    "Costco Members: TOTO Washlet KC2 Electronic Bidet Seat $270 + Free S&H",
    "BJ's Wholesale Members: Select Ice Cream Products From $8 + Free Pickup on Orders $50+",
]
KEEP = [
    "Sony WH-1000XM5 Headphones $248 + Free Shipping",
    "Lodge 12\" Skillet $20 + Free Shipping or Pickup",
    "Levi's 501 Jeans $25 + Free Store Pickup at Macy's or FS on $39+",
    "Crayola Markers $5 + Free Store Pickup at Target or on $35+",
    "Prime Members: Project Cloud Manchester Leather Clogs $29.90",
    "Men's Jump Strike Shoe $39.99 - Free shipping for Prime members",
    "Anker Charger $12 + Free Shipping for Walmart+ Members",
]


def deal(title, **kw):
    base = dict(source="slickdeals:bose.com", source_tier="T1", url="https://example.com/x", title=title,
                brand="Bose", price_current=150.0, price_list=300.0)
    base.update(kw)
    return fe.Deal(**base)


class Unbuyable(unittest.TestCase):
    def test_block(self):
        for t in BLOCK:
            self.assertTrue(fe.unbuyable_reason(t), t)

    def test_keep(self):
        for t in KEEP:
            self.assertEqual(fe.unbuyable_reason(t), "", t)

    def test_hard_filter(self):
        d = fe.score_deal(deal("Bose QuietComfort Earbuds $150 + Free Store Pickup at Best Buy"))
        self.assertFalse(d.passed_hard_filter)
        self.assertTrue(d.reject_reason.startswith("H13"))


class Used(unittest.TestCase):
    def test_short_and_walmart_wording(self):
        for t in ("Cert Refurb: Bose TV Speaker", "Dyson V10 (Restored) $179", "HP EliteBook 32GB RAM Refurb"):
            self.assertTrue(fe.is_used(deal(t)), t)

    def test_low_discount_refurb_rejected(self):
        d = fe.score_deal(deal("Cert Refurb: Bose TV Speaker $210 + Free Shipping", price_current=210.0))
        self.assertTrue(d.reject_reason.startswith("H5"), d.reject_reason)

    def test_penalty_and_idempotent(self):
        new = fe.score_deal(deal("Bose TV Speaker $250 + Free Shipping", price_current=250.0, price_list=500.0))
        used = fe.score_deal(deal("Cert Refurb: Bose TV Speaker $250 + Free Shipping", price_current=250.0,
                                  price_list=500.0))
        self.assertEqual(new.score - used.score, fe.USED_PENALTY)
        first = used.score
        self.assertEqual(fe.score_deal(used).score, first)

    def test_duty_free_refurb_like_new(self):
        new = fe.score_deal(deal("Bose TV Speaker $150 + Free Shipping"))
        used = fe.score_deal(deal("Cert Refurb: Bose TV Speaker $150 + Free Shipping"))
        self.assertEqual(new.score, used.score)
        # 면세 가격대는 30% 할인도 통과, 면세 초과는 40% 미만이면 탈락
        ok = fe.score_deal(deal("Cert Refurb: Bose TV Speaker $140", price_current=140.0, price_list=200.0))
        self.assertTrue(ok.passed_hard_filter, ok.reject_reason)
        # 무선기기는 $150 이 한도
        self.assertFalse(fe.duty_free_used(deal("Refurb: Bose Bluetooth Speaker", price_current=180.0)))
        row = {"title": "Cert Refurb: Bose TV Speaker", "brand": "Bose", "price_current": 140.0,
               "discount_pct": 30.0, "score": 80, "urgency": "HOT"}
        self.assertTrue(fe.penalize_used_row(row))
        self.assertEqual(row["score"], 80)

    def test_old_board_row(self):
        row = {"source": "slickdeals:ebay.com", "title": "Cert Refurb: Bose TV Speaker $149.99", "brand": "Bose",
               "discount_pct": 46.0, "score": 80, "urgency": "HOT", "score_breakdown": {"category": 10}}
        self.assertTrue(fe.penalize_used_row(row))
        self.assertEqual((row["score"], row["urgency"]), (72, "HOT"))
        self.assertTrue(fe.penalize_used_row(row))          # 두 번 깎지 않는다
        self.assertEqual(row["score"], 72)
        self.assertFalse(fe.penalize_used_row(dict(row, score_breakdown={}, discount_pct=None)))
        new = {"title": "Bose TV Speaker", "score": 80, "urgency": "HOT"}
        self.assertTrue(fe.penalize_used_row(new))
        self.assertEqual(new["score"], 80)


if __name__ == "__main__":
    unittest.main()

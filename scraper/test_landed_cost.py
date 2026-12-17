"""landed_cost · pricing 플랫폼 연동 테스트 — 네트워크 없이 돈다.

실행: cd scraper && python -m unittest test_landed_cost -v
"""
import unittest
from unittest import mock

import landed_cost as LC
import pricing
from filter_engine import Deal


def make(**kw):
    base = dict(platform_id="amazon_us", category="apparel_shoes", base_price_foreign=100.0, currency="USD",
                card_fx_rate=1400.0, customs_usd_fx_rate=1400.0, foreign_to_usd_rate=1.0)
    base.update(kw)
    return LC.DealInput(**base)


class BarbourScenario(unittest.TestCase):
    """제안 템플릿의 바버 예시를 엔진으로 다시 계산 — 템플릿 손계산(85,780원)은 운임 과세를 빠뜨려 틀렸다."""

    def setUp(self):
        self.a = LC.calculate_landed_cost(make(
            platform_id="endclothing", base_price_foreign=240.0, currency="GBP", card_fx_rate=1780.0,
            customs_usd_fx_rate=1380.0, foreign_to_usd_rate=1.27, domestic_lowest_krw=620000,
            promo_discount_rate=0.20, is_eu_uk_origin_brand=True))

    def test_breakdown(self):
        b = self.a["breakdown"]
        self.assertEqual(b["checkout_paid_krw"], 341760)
        self.assertEqual(b["shipping_krw"], 22000)          # $243.84 < 무료배송 $250
        self.assertEqual(b["estimated_customs_tax_krw"], 87115)
        self.assertEqual(b["total_landed_krw"], 450875)
        self.assertEqual(self.a["comparison"]["savings_rate_pct"], 27.3)
        self.assertTrue(self.a["is_hot_deal"])

    def test_fta(self):
        self.assertEqual(self.a["fta_saving_krw"], 51265)

    def test_receipt(self):
        txt = LC.render_receipt("바버 비데일 왁스 자켓", self.a)
        self.assertIn("450,875원", txt)
        self.assertIn("51,265원", txt)
        self.assertIn("27.3% 절약", txt)


class Rules(unittest.TestCase):
    def test_proxy_shipping_not_zeroed_by_us_free_shipping(self):
        a = LC.calculate_landed_cost(make(base_price_foreign=100.0))   # 아마존 무료배송 $49 넘어도
        self.assertEqual(a["breakdown"]["shipping_krw"], 18000)
        self.assertTrue(a["is_duty_free"])
        self.assertEqual(a["breakdown"]["total_landed_krw"], 140000 + 18000)

    def test_wireless_us_threshold_150(self):
        a = LC.calculate_landed_cost(make(category="electronics_audio", base_price_foreign=180.0, is_wireless=True))
        self.assertFalse(a["is_duty_free"])
        self.assertEqual(a["breakdown"]["estimated_customs_tax_krw"], round((180 * 1400 + 18000) * 0.10))
        b = LC.calculate_landed_cost(make(category="electronics_audio", base_price_foreign=180.0))
        self.assertTrue(b["is_duty_free"])

    def test_cosmetics_forced_general_clearance(self):
        a = LC.calculate_landed_cost(make(platform_id="fwrd", category="cosmetics_perfume_health",
                                          base_price_foreign=180.0))
        self.assertFalse(a["is_duty_free"])

    def test_promo_not_applied_unless_given(self):
        a = LC.calculate_landed_cost(make(platform_id="cultizm", currency="EUR", base_price_foreign=100.0,
                                          foreign_to_usd_rate=1.08))
        self.assertEqual(a["breakdown"]["discounted_price_foreign"], 100.0)

    def test_auto_cart_discount_opt_in(self):
        off = LC.calculate_landed_cost(make(platform_id="slamjam", currency="EUR", foreign_to_usd_rate=1.08))
        on = LC.calculate_landed_cost(make(platform_id="slamjam", currency="EUR", foreign_to_usd_rate=1.08,
                                           apply_auto_cart_discount=True))
        self.assertEqual(off["breakdown"]["discounted_price_foreign"], 100.0)
        self.assertEqual(on["breakdown"]["discounted_price_foreign"], 75.0)

    def test_ddp_checkout(self):
        a = LC.calculate_landed_cost(make(platform_id="cettire", base_price_foreign=500.0))
        self.assertEqual(a["breakdown"]["checkout_paid_krw"], round(500 * 1.18 * 1400))
        self.assertEqual(a["breakdown"]["shipping_krw"], 0)
        self.assertEqual(a["breakdown"]["estimated_customs_tax_krw"], 0)

    def test_free_shipping_compared_in_usd_not_foreign_amount(self):
        # 원화 표시가 200,000 은 'KRW 200000 >= 300' 이 아니라 약 $145 → 유료배송
        a = LC.calculate_landed_cost(make(platform_id="cettire", currency="KRW", base_price_foreign=200000,
                                          card_fx_rate=1.0, customs_usd_fx_rate=1380.0,
                                          foreign_to_usd_rate=1 / 1380.0))
        self.assertEqual(a["breakdown"]["shipping_krw"], 35000)

    def test_luxury_excise(self):
        a = LC.calculate_landed_cost(make(platform_id="endclothing", category="luxury_bag_watch", currency="GBP",
                                          base_price_foreign=2000.0, card_fx_rate=1780.0,
                                          customs_usd_fx_rate=1380.0, foreign_to_usd_rate=1.27))
        taxable = 2000 * 1.27 * 1380
        duty = taxable * 0.08
        ex = (taxable + duty - 2_000_000) * 0.20 * 1.30
        self.assertEqual(a["breakdown"]["estimated_customs_tax_krw"], round(duty + ex + (taxable + duty + ex) * 0.10))

    def test_near_threshold_warning(self):
        a = LC.calculate_landed_cost(make(base_price_foreign=195.0))
        self.assertTrue(any("면세 한도 임박" in w for w in a["warnings"]))

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            LC.calculate_landed_cost(make(platform_id="nope"))
        with self.assertRaises(ValueError):
            LC.calculate_landed_cost(make(category="nope"))
        with self.assertRaises(ValueError):
            LC.calculate_landed_cost(make(base_price_foreign=-1))

    def test_platform_for_url(self):
        self.assertEqual(LC.platform_for_url("https://sport.woot.com/offers/x"), "woot")
        self.assertEqual(LC.platform_for_url("https://www.amazon.com/dp/B0"), "amazon_us")
        self.assertEqual(LC.platform_for_url("https://a.co/d/abc"), "amazon_us")
        self.assertIsNone(LC.platform_for_url("https://notamazon.com/x"))
        self.assertIsNone(LC.platform_for_url(""))

    def test_rules_file_consistent(self):
        for pid, r in LC.load_rules().items():
            self.assertIn(r["tax_model"], ("DDP_INCLUDED", "DDP_CHECKOUT", "DDP_CALCULATED", "DDU"), pid)
            for key in ("name", "domains", "tier", "origin_region", "duty_free_threshold_usd",
                        "direct_shipping", "free_shipping_threshold_usd", "base_shipping_krw", "fta_eligible"):
                self.assertIn(key, r, f"{pid}.{key}")


class PricingIntegration(unittest.TestCase):
    def setUp(self):
        p1 = mock.patch.object(pricing, "usd_krw", return_value=1400.0)
        p2 = mock.patch.object(pricing, "_usd_rate_table", return_value={"KRW": 1400.0, "EUR": 0.9, "GBP": 0.8})
        p1.start(); p2.start()
        self.addCleanup(mock.patch.stopall)

    def test_fx_krw_cross_rate(self):
        self.assertAlmostEqual(pricing.fx_krw("EUR"), 1400 / 0.9)
        self.assertEqual(pricing.fx_krw("KRW"), 1.0)
        self.assertEqual(pricing.to_krw(10, "USD"), 14000)

    def test_platform_deal_keeps_krw_effective_meaning(self):
        d = Deal(source="t", source_tier="T1", url="https://www.macys.com/shop/p/1", title="Polo shirt", category="premium_fashion",
                 price_current=100.0)
        pricing.enrich([d])
        self.assertEqual(d.krw_effective, 140000.0)               # 배대지 운임 제외(기존 정의)
        self.assertEqual(d.signals["landed"]["ship_krw"], 18000)  # 운임은 signals 에
        self.assertEqual(d.signals["landed"]["platform"], "macys")

    def test_direct_shipping_included(self):
        d = Deal(source="t", source_tier="T1", url="https://www.endclothing.com/kr/x", title="Barbour jacket",
                 category="premium_fashion", price_current=100.0, currency="GBP")
        pricing.enrich([d])
        self.assertEqual(d.krw_effective, round(100 * 1400 / 0.8) + 22000)

    def test_unknown_site_uses_legacy_formula(self):
        d = Deal(source="t", source_tier="T1", url="https://www.zappos.com/p/1", title="Shoe", category="premium_fashion",
                 price_current=100.0)
        pricing.enrich([d])
        self.assertEqual(d.krw_effective, pricing.landed_cost_krw(100.0, "premium_fashion", title=" Shoe"))
        self.assertNotIn("landed", d.signals)

    def test_engine_error_falls_back_never_crashes(self):
        d = Deal(source="t", source_tier="T1", url="https://www.macys.com/p/1", title="x", category="premium_fashion",
                 price_current=100.0)
        d.signals = None
        with mock.patch("landed_cost.calculate_landed_cost", side_effect=TypeError("bad rule")):
            pricing.enrich([d])
        self.assertEqual(d.krw_effective, pricing.landed_cost_krw(100.0, "premium_fashion", title=" x"))

    def test_signals_none_is_initialized(self):
        d = Deal(source="t", source_tier="T1", url="https://www.macys.com/p/1", title="x", category="premium_fashion",
                 price_current=100.0)
        d.signals = None
        pricing.enrich([d])
        self.assertEqual(d.signals["landed"]["platform"], "macys")

    def test_fx_table_failure_is_cached(self):
        mock.patch.stopall()
        pricing._usd_table_cache.update(rates=None, at=0.0, failed_at=0.0)
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")) as u:
            self.assertIsNone(pricing._usd_rate_table())
            self.assertIsNone(pricing._usd_rate_table())
        self.assertEqual(u.call_count, 1)
        pricing._usd_table_cache.update(failed_at=0.0)


class Estimate(unittest.TestCase):
    """landed_cost.estimate — 몰테일 무게 요금표로 총액 범위(설계 1-3)."""

    def setUp(self):
        import json, os, tempfile
        self.dir = tempfile.mkdtemp()
        self.rate = os.path.join(self.dir, "rate.json")
        self.weight = os.path.join(self.dir, "weight.json")
        with open(self.rate, "w", encoding="utf-8") as f:
            json.dump({"effective_date": "2026-12-01", "brackets": [
                {"max_lb": 10, "fee_usd": 30}, {"max_lb": 1, "fee_usd": 10}, {"max_lb": 20, "fee_usd": 50}]}, f)
        with open(self.weight, "w", encoding="utf-8") as f:
            json.dump({"apparel_shoes": {"min_lb": 1, "max_lb": 9}, "_unknown": {"min_lb": 1, "max_lb": 15}}, f)
        LC.load_rate_table.cache_clear(); LC.load_category_weight.cache_clear()
        self.addCleanup(LC.load_rate_table.cache_clear); self.addCleanup(LC.load_category_weight.cache_clear)

    def est(self, **kw):
        base = dict(source="t", source_tier="T1", url="https://www.zappos.com/p/1", title="Polo shirt",
                    category="premium_fashion", price_current=100.0)
        opts = {k: kw.pop(k) for k in ("price_usd_range", "list_clearance_excluded") if k in kw}
        base.update(kw)
        return LC.estimate(Deal(**base), 1400.0, rate_path=self.rate, weight_path=self.weight, **opts)

    def test_range_from_category_weight(self):
        e = self.est()
        self.assertEqual((e["total_krw_min"], e["total_krw_max"]), (140000 + 10 * 1400, 140000 + 30 * 1400))
        self.assertEqual((e["cost_basis"], e["duty_free_status"], e["fit_tags"]), ("category_default", "under", []))
        self.assertEqual(e["rate_version"], "malltail_us_air@2026-12-01")

    def test_bracket_boundary_and_listing_weight(self):
        d = Deal(source="t", source_tier="T1", url="https://www.zappos.com/p/1", title="x", category="premium_fashion",
                 price_current=100.0)
        d.weight_lb = 10.0
        e = LC.estimate(d, 1400.0, rate_path=self.rate, weight_path=self.weight)
        self.assertEqual(e["total_krw_min"], e["total_krw_max"])
        self.assertEqual(e["total_krw_min"], 140000 + 30 * 1400)     # 10lb 는 10lb 구간
        self.assertEqual(e["cost_basis"], "listing_weight")

    def test_unknown_category_widest_range(self):
        e = self.est(category="nope")
        self.assertEqual(e["total_krw_max"], 140000 + 50 * 1400)    # _unknown 15lb → 20lb 구간
        self.assertIn("category_unknown", e["fit_tags"])
        e = self.est(category="electronics")                         # 분류는 알지만 무게표에 없음 → _unknown 범위, 태그 없음
        self.assertEqual(e["total_krw_max"], 140000 + 50 * 1400)
        self.assertNotIn("category_unknown", e["fit_tags"])
        self.assertIn("category_unknown", self.est(category="etc")["fit_tags"])

    def test_duty_free_status_and_near(self):
        self.assertEqual(self.est(price_current=250.0)["duty_free_status"], "over")
        self.assertEqual(self.est(price_usd_range=(180.0, 220.0))["duty_free_status"], "straddle")
        self.assertIn("duty_free_near", self.est(price_current=190.0)["fit_tags"])
        self.assertEqual(self.est(price_current=160.0, list_clearance_excluded=True)["duty_free_status"], "over")
        self.assertEqual(self.est(price_current=160.0, title="Bluetooth speaker")["duty_free_status"], "over")

    def test_skips_non_proxy_paths(self):
        self.assertIsNone(self.est(currency="GBP"))
        self.assertIsNone(self.est(url="https://www.fwrd.com/p/1"))          # 직배송
        self.assertIsNone(self.est(url="https://www.cettire.com/p/1"))       # DDP
        self.assertIsNotNone(self.est(url="https://www.macys.com/p/1"))      # 배대지 경유 플랫폼

    def test_missing_or_empty_table(self):
        import json, os
        with self.assertRaises(LC.RateTableMissing):
            LC.estimate(Deal(source="t", source_tier="T1", url="u", title="x", price_current=1.0), 1400.0,
                        rate_path=os.path.join(self.dir, "none.json"), weight_path=self.weight)
        empty = os.path.join(self.dir, "empty.json")
        with open(empty, "w", encoding="utf-8") as f:
            json.dump({"brackets": []}, f)
        with self.assertRaises(LC.RateTableMissing):
            LC.estimate(Deal(source="t", source_tier="T1", url="u", title="x", price_current=1.0), 1400.0,
                        rate_path=empty, weight_path=self.weight)

    def test_too_heavy_is_cost_error(self):
        d = Deal(source="t", source_tier="T1", url="u", title="x", category="premium_fashion", price_current=1.0)
        d.weight_lb = 99.0
        with self.assertRaises(LC.CostError):
            LC.estimate(d, 1400.0, rate_path=self.rate, weight_path=self.weight)


class PricingTotals(unittest.TestCase):
    """pricing.enrich 가 새 필드만 채우고 기존 krw_effective 는 바꾸지 않는다(JUDGE_V2=0 그림자 모드)."""

    def setUp(self):
        mock.patch.object(pricing, "usd_krw", return_value=1400.0).start()
        self.addCleanup(mock.patch.stopall)

    def deal(self, **kw):
        base = dict(source="t", source_tier="T1", url="https://www.zappos.com/p/1", title="Shoe",
                    category="premium_fashion", price_current=100.0)
        base.update(kw)
        return Deal(**base)

    def test_fields_filled_krw_effective_unchanged(self):
        e = {"total_krw_min": 1.0, "total_krw_max": 2.0, "cost_basis": "category_default", "duty_free_status": "under",
             "rate_version": "v", "fit_tags": ["duty_free_near"]}
        d = self.deal()
        with mock.patch("landed_cost.estimate", return_value=e):
            pricing.enrich([d])
        self.assertEqual((d.total_krw_min, d.total_krw_max, d.cost_basis), (1.0, 2.0, "category_default"))
        self.assertEqual(d.fit_tags, ["duty_free_near"])
        self.assertEqual(d.krw_effective, pricing.landed_cost_krw(100.0, "premium_fashion", title=" Shoe"))
        self.assertTrue(d.checked_at)

    def test_cost_error_marks_deal_and_continues(self):
        a, b = self.deal(), self.deal(url="https://www.zappos.com/p/2")
        with mock.patch("landed_cost.estimate", side_effect=[LC.CostError("heavy"), None]):
            pricing.enrich([a, b])
        self.assertEqual((a.reject_code, b.reject_code), ("cost_error", ""))

    def test_missing_table_leaves_fields_empty(self):
        d = self.deal()
        with mock.patch("landed_cost.estimate", side_effect=LC.RateTableMissing("empty")):
            pricing.enrich([d])
        self.assertIsNone(d.total_krw_max)
        self.assertEqual(d.reject_code, "")

    def test_platform_path_single_value(self):
        d = self.deal(url="https://www.endclothing.com/kr/x", currency="GBP")
        with mock.patch.object(pricing, "_usd_rate_table", return_value={"KRW": 1400.0, "GBP": 0.8}):
            pricing.enrich([d])
        self.assertEqual(d.cost_basis, "platform")
        self.assertEqual(d.total_krw_min, d.total_krw_max)
        self.assertEqual(d.total_krw_max, d.signals["landed"]["total_krw"])

    def test_fx_date(self):
        mock.patch.stopall()
        pricing._fx_cache.update(rate=1400.0, at=0.0, fallback=True)
        self.assertEqual(pricing.fx_date(), "fallback")
        pricing._fx_cache.update(rate=1400.0, at=86400.0, fallback=False)
        self.assertEqual(pricing.fx_date(), "1970-01-02")
        pricing._fx_cache.update(rate=None, at=0.0, fallback=False)


if __name__ == "__main__":
    unittest.main()

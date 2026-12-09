"""유럽 수집기(END.·SSENSE·제휴피드 통화)와 SSENSE 세금 모델 테스트 — 네트워크 없이 돈다.

실행: cd scraper && python -m unittest test_eu_sources -v
"""
import unittest

import landed_cost as LC
import sources_feed
import sources_shopify
import sources_ssense

# SSENSE 세일 페이지 구조를 줄인 표본(2026-12-09 실제 페이지 모양): JSON-LD + 이스케이프된 Next.js 가격 데이터
SSENSE_HTML = (
    '<a href="/en-kr/men/product/marni/x/111"><script type="application/ld+json">'
    '{"@context":"https://schema.org","@type":"Product","productID":"111","name":"Navy Loafers &amp; Co",'
    '"brand":{"@type":"Brand","name":"Marni"},"offers":{"@type":"Offer","price":462,"priceCurrency":"USD",'
    '"availability":"https://schema.org/InStock","url":"https://www.ssense.com/en-kr/men/product/marni/x/111"},'
    '"image":"https://img.ssensemedia.com/a.jpg"}</script></a>'
    '<script type="application/ld+json">{"@type":"Product","productID":"222","name":"Small Off",'
    '"brand":{"name":"B"},"offers":{"availability":"https://schema.org/InStock","url":"https://www.ssense.com/p/222"}}</script>'
    '<script type="application/ld+json">{"@type":"Product","productID":"333","name":"Sold Out",'
    '"brand":{"name":"C"},"offers":{"availability":"https://schema.org/OutOfStock","url":"https://www.ssense.com/p/333"}}</script>'
    r'<script>self.__next_f.push([1,"{\"productId\":\"111\",\"productName\":\"Navy\",\"brandId\":\"386\",'
    r'\"allCategoryIds\":[\"4\",\"235\"],\"gender\":\"men\",\"finalPrice\":462,\"regularPrice\":1430,\"currency\":\"USD\"},'
    r'{\"productId\":\"222\",\"finalPrice\":90,\"regularPrice\":100,\"currency\":\"USD\"},'
    r'{\"productId\":\"333\",\"finalPrice\":10,\"regularPrice\":100,\"currency\":\"USD\"}"])</script>'
)


class Ssense(unittest.TestCase):
    def test_parse_sale_page(self):
        ds = sources_ssense.parse_sale_page(SSENSE_HTML)
        self.assertEqual(len(ds), 1)                       # 10% 할인·품절 제외
        d = ds[0]
        self.assertEqual((d.price_current, d.price_list, d.currency), (462.0, 1430.0, "USD"))
        self.assertEqual(d.brand, "Marni")
        self.assertEqual(d.title, "Navy Loafers & Co")
        self.assertEqual(LC.platform_for_url(d.url), "ssense_kr")

    def test_ddp_calculated_tax(self):
        a = LC.calculate_landed_cost(LC.DealInput(
            platform_id="ssense_kr", category="apparel_shoes", base_price_foreign=500.0, currency="USD",
            card_fx_rate=1400.0, customs_usd_fx_rate=1400.0, foreign_to_usd_rate=1.0))
        b = a["breakdown"]
        self.assertEqual(b["shipping_krw"], 40000)          # 세일 상품은 무료배송 기준 없음
        taxable = 500 * 1400 + 40000
        duty = taxable * 0.13
        self.assertEqual(b["estimated_customs_tax_krw"], round(duty + (taxable + duty) * 0.10))
        self.assertTrue(a["tax_payment_timing"].startswith("결제창"))
        self.assertIn("결제 시 함께 납부", LC.render_receipt("t", a))
        cheap = LC.calculate_landed_cost(LC.DealInput(
            platform_id="ssense_kr", category="apparel_shoes", base_price_foreign=120.0, currency="USD",
            card_fx_rate=1400.0, customs_usd_fx_rate=1400.0, foreign_to_usd_rate=1.0))
        self.assertEqual(cheap["breakdown"]["estimated_customs_tax_krw"], 0)   # 면세한도 이하는 0원


class EndShopify(unittest.TestCase):
    def test_to_deal_gbp_vendor_category(self):
        p = {"title": "adidas Spezial ZX 7300", "handle": "adidas-zx", "vendor": "adidas",
             "tags": ["cat_high:Footwear", "Sale - Up to 60% off"],
             "variants": [{"price": "72.00", "compare_at_price": "120.00", "available": True}], "images": []}
        d = sources_shopify._to_deal(p, "END.", "www.endclothing.com")
        self.assertEqual((d.currency, d.brand, d.category), ("GBP", "adidas", "premium_fashion"))
        self.assertEqual(LC.platform_for_url(d.url), "endclothing")

    def test_shop_simon_unchanged(self):
        p = {"title": "Bag", "handle": "bag", "vendor": "Shop Simon", "tags": ["brand_Coach Outlet"],
             "variants": [{"price": "50", "compare_at_price": "100"}]}
        d = sources_shopify._to_deal(p, "Shop Simon", "shop.simon.com")
        self.assertEqual((d.currency, d.brand), ("USD", "Coach"))


class FeedCurrency(unittest.TestCase):
    def test_currency_sources(self):
        self.assertEqual(sources_feed._currency({"currency": "eur"}, {}), "EUR")
        self.assertEqual(sources_feed._currency({"price": "120.00 GBP"}, {}), "GBP")
        self.assertEqual(sources_feed._currency({"price": "120"}, {"currency": "AUD"}), "AUD")
        self.assertEqual(sources_feed._currency({"price": "120"}, {}), "USD")

    def test_affiliate_link_resolves_platform(self):
        u = ("https://click.linksynergy.com/deeplink?id=x&mid=1&murl="
             "https%3A%2F%2Fwww.cettire.com%2Fproducts%2Fbag-123")
        self.assertEqual(LC.platform_for_url(u), "cettire")


if __name__ == "__main__":
    unittest.main()

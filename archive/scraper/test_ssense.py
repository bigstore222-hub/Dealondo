"""보관된 SSENSE 세일 페이지 파서 테스트(2026-12 archive). 되살릴 때 scraper/ 로 함께 옮긴다."""
import unittest

import landed_cost as LC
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

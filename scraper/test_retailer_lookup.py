import os
import sqlite3
import unittest
from types import SimpleNamespace as N
from unittest import mock

import retailer_lookup as R


def deal(**kw):
    d = dict(title="Sony 65\" Bravia K-65XR8B 4K OLED TV at Best Buy", brand="Sony", category="electronics", model_code="",
             price_current=1299.0, signals={})
    d.update(kw)
    return N(**d)


BB = {"products": [{"name": "Sony - 65\" BRAVIA", "modelNumber": "K-65XR8B", "salePrice": 1199.99, "url": "https://www.bestbuy.com/site/x/6.p"}]}
EB = {"itemSummaries": [{"title": "NEW Sony K-65XR8B OLED", "price": {"value": "1250.00"}, "itemWebUrl": "https://www.ebay.com/itm/1"},
                        {"title": "Sony K-65XR8B (for parts)", "price": {"value": "200.00"}, "itemWebUrl": "https://www.ebay.com/itm/2"}]}


class RetailerTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        R.new_run()
        R._token.update(v="", exp=0.0)
        self.env = mock.patch.dict(os.environ, {"BESTBUY_API_KEY": "k", "EBAY_CLIENT_ID": "i", "EBAY_CLIENT_SECRET": "s"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_bestbuy_match_and_cache(self):
        calls = []
        http = lambda url, **kw: calls.append(url) or BB
        r = R.lookup(self.c, deal(), http)
        self.assertEqual(r["url"], "https://www.bestbuy.com/site/x/6.p")
        self.assertIn("modelNumber", calls[0])
        self.assertIsNotNone(R.lookup(self.c, deal(), http))
        self.assertEqual(len(calls), 1)                                      # 두 번째는 캐시

    def test_rejects_price_mismatch_and_caches_negative(self):
        http = mock.Mock(return_value=BB)
        self.assertIsNone(R.lookup(self.c, deal(price_current=399.0), http))    # 399 vs 1200 → 다른 상품
        self.assertIsNone(R.lookup(self.c, deal(price_current=399.0), http))
        self.assertEqual(http.call_count, 1)

    def test_no_key_no_store_or_has_direct_means_no_call(self):
        http = mock.Mock(return_value=BB)
        with mock.patch.dict(os.environ, {"BESTBUY_API_KEY": ""}):
            self.assertIsNone(R.lookup(self.c, deal(), http))
        self.assertIsNone(R.lookup(self.c, deal(title="Sony K-65XR8B OLED TV"), http))                # 판매처 모름
        self.assertIsNone(R.lookup(self.c, deal(signals={"direct_url": "https://x"}), http))          # 이미 있음
        self.assertIsNone(R.lookup(self.c, deal(category="clothing"), http))                          # 모델코드 없음
        http.assert_not_called()

    def test_ebay_filters_new_and_price(self):
        def http(url, headers=None, data=None, **kw):
            return {"access_token": "t", "expires_in": 7200} if "oauth2/token" in url else EB
        r = R.lookup(self.c, deal(title="Sony K-65XR8B 65\" OLED on eBay"), http)
        self.assertEqual(r["url"], "https://www.ebay.com/itm/1")               # 부품용 $200 은 가격대에서 탈락

    def test_run_budget(self):
        calls = []
        prov = lambda code, price, http: calls.append(code) or None
        ds = [deal(), deal(title="Sony K-65XR9B 4K OLED TV at Best Buy")]
        with mock.patch.object(R, "MAX_PER_RUN", 1), mock.patch.object(R, "PROVIDERS", {"bestbuy.com": prov}):
            R.apply(self.c, ds)
        self.assertEqual(len(calls), 1)                                      # 회차 상한

    def test_apply_sets_direct_url(self):
        d = deal()
        with mock.patch.object(R, "PROVIDERS", {"bestbuy.com": lambda code, price, http: {"url": "https://www.bestbuy.com/p", "price": 1200.0, "title": "t"}}):
            self.assertEqual(R.apply(self.c, [d]), 1)
        self.assertEqual((d.signals["direct_url"], d.signals["direct_src"]), ("https://www.bestbuy.com/p", "api"))


if __name__ == "__main__":
    unittest.main()

import unittest

from product_id import product_id


class ProductIdTest(unittest.TestCase):
    def test_asin_forms(self):
        for u in ("https://www.amazon.com/dp/B0CN9VK1C6?tag=x", "https://amazon.com/gp/product/B0CN9VK1C6/",
                  "https://www.amazon.co.jp/Some-Name/dp/B0CN9VK1C6/ref=sr_1"):
            self.assertEqual(product_id(url=u), "amz:B0CN9VK1C6")

    def test_direct_url_wins_over_aggregator_post(self):
        self.assertEqual(product_id(url="https://slickdeals.net/f/20396868", title="x",
                                    direct_url="https://www.amazon.com/dp/B0H6GX9QQ6"), "amz:B0H6GX9QQ6")

    def test_walmart(self):
        self.assertEqual(product_id(url="https://www.walmart.com/ip/seort/1043811414"), "wmt:1043811414")

    def test_real_model_codes(self):
        for t, c in (("27\" AOC Q27G3XMN 1440p Gaming Monitor", "Q27G3XMN"), ("LG S6FTR 5.1-Ch Soundbar", "S6FTR"),
                     ("85\" LG QNED73B Smart TV", "QNED73B"), ("Dell 15 DC15255 15.6-inch Laptop", "DC15255")):
            self.assertTrue(product_id(title=t).endswith(":" + c), t)

    def test_no_false_codes(self):
        for t in ("Anker 100W 3-Port GaN Charger", "MacBook Air M5 10-Core 16GB RAM 512GB SSD",
                  "Coleman 4-Person Tent", "Whitmor 3-Tier Rolling Cart", "42-in-1 Screwdriver Set",
                  "Adidas Women's 3-Stripes Shorts", "Wrapping Paper 17x33ft", "Milwaukee Pliers Set (2-Piece)"):
            self.assertIsNone(product_id(title=t), t)

    def test_aggregator_post_url_not_clustered(self):
        self.assertIsNone(product_id(url="https://slickdeals.net/f/20473848", title="plain title"))
        self.assertIsNone(product_id(url="https://www.dealnews.com/Some-Deal/22434395.html?iref=rss"))

    def test_store_url_hash_strips_tracking(self):
        a = product_id(url="https://www.zappos.com/p/foo/product/123?utm_source=a")
        b = product_id(url="https://zappos.com/p/foo/product/123?ref=b#x")
        self.assertTrue(a.startswith("url:"))
        self.assertEqual(a, b)


class StoreAndLinkTest(unittest.TestCase):
    def test_store_hint(self):
        from product_id import store_hint
        self.assertEqual(store_hint("Marmot Jacket Deals at REI: Up to 51% off"), "rei.com")
        self.assertEqual(store_hint("Kids Tablet for $130 + free shipping w/ Prime"), "amazon.com")
        self.assertEqual(store_hint("Logitech Mouse at Amazon.com"), "amazon.com")
        self.assertEqual(store_hint("Plain title with no store"), "")

    def test_cross_aggregator_link(self):
        import sqlite3
        from types import SimpleNamespace as N
        import store
        con = sqlite3.connect(":memory:")
        con.executescript(store.SCHEMA)
        sd = N(source="slickdeals:amazon.com", title="LG S6FTR 5.1 Soundbar", url="https://slickdeals.net/f/1",
               price_current=219.0, brand="LG", signals={"sd_store": "Amazon", "direct_url": "https://www.amazon.com/dp/B0AAAAAAAA"})
        dn = N(source="dealnews", title="LG S6FTR 5.1-Ch Home Theater Soundbar for $250 at Amazon",
               url="https://www.dealnews.com/x/1.html", price_current=250.0, brand="LG", signals={})
        other = N(source="dealnews", title="LG S6FTR Soundbar at Best Buy", url="https://www.dealnews.com/x/2.html",
                  price_current=240.0, brand="LG", signals={})
        store.record_prices(con, [dn, other])
        self.assertTrue(con.execute("SELECT product_id FROM product_map WHERE url LIKE '%/1.html'").fetchone()[0].startswith("model:"))
        store.record_prices(con, [sd])
        pids = dict(con.execute("SELECT substr(url,-6), product_id FROM product_map"))
        self.assertEqual(pids["1.html"], "amz:B0AAAAAAAA")       # 같은 판매처·모델 → 이어짐
        self.assertTrue(pids["2.html"].startswith("model:"))     # 다른 판매처는 건드리지 않음


if __name__ == "__main__":
    unittest.main()

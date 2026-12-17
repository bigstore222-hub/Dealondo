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


class ProductLevelHistoryTest(unittest.TestCase):
    def _con(self):
        import sqlite3
        import deal_log
        import store
        con = sqlite3.connect(":memory:")
        con.executescript(store.SCHEMA)
        deal_log.ensure(con)
        return con

    def test_siblings_and_badge_use_whole_product(self):
        from datetime import datetime, timezone, timedelta
        import deal_log
        con = self._con()
        now = datetime(2026, 12, 20, 3, 0, tzinfo=timezone.utc)
        for k, days, n, pmin in (("a", 30, 5, 50.0), ("b", 3, 2, 40.0)):
            first = (now - timedelta(days=days)).isoformat()
            con.execute("INSERT INTO deal_log(deal_key, first_seen, last_seen, seen_count, price_min, price_max) "
                        "VALUES (?,?,?,?,?,?)", (k, first, now.isoformat(), n, pmin, 60.0))
            con.execute("INSERT INTO deal_obs(deal_key, at, price, origin) VALUES (?,?,?,'live')", (k, first, pmin))
            con.execute("INSERT INTO product_map(deal_key, product_id, store_domain) VALUES (?, 'amz:B0AAAAAAAA', 'amazon.com')", (k,))
        # b 만 보면 3일·2회라 '이력 부족'이지만 a 와 한 상품이라 30일·7회, 최저 40
        b, n = deal_log.badge_for(con, "b", 40.0, now=now)
        self.assertTrue(b.startswith("관측 최저"), b)
        self.assertEqual(n, 7)

    def test_model_keys_only_same_store(self):
        con = self._con()
        for k, dom in (("a", "amazon.com"), ("b", "amazon.com"), ("c", "bestbuy.com")):
            con.execute("INSERT INTO product_map(deal_key, product_id, store_domain) VALUES (?, 'model:LG:S6FTR', ?)", (k, dom))
        import product_id
        self.assertEqual(sorted(product_id.sibling_keys(con, "a")), ["a", "b"])
        self.assertEqual(product_id.sibling_keys(con, "zzz"), ["zzz"])


class KrPriceGenericTest(unittest.TestCase):
    def _deal(self, title, cat):
        from types import SimpleNamespace as N
        return N(title=title, brand="", category=cat, model_code="")

    def test_generic_code_only_for_electronics_and_home(self):
        import kr_price
        self.assertEqual(kr_price.resolve_model_code(self._deal("Vizio V4K55M-08 50'' 4K HDR Smart TV", "electronics")),
                         ("V4K55M-08", "title_generic"))
        self.assertEqual(kr_price.resolve_model_code(self._deal("Vizio V4K55M-08 50'' 4K HDR Smart TV", "")), (None, ""))
        self.assertEqual(kr_price.resolve_model_code(self._deal("Nike shirt", "electronics")), (None, ""))

    def test_units_and_cpus_are_not_codes(self):
        from product_id import model_code
        for t in ("Cowsar 60RPM Juicer", "WorkPro 3000PSI Sprayer", "Vagkri 2800CFM Cooler", "Filtrete 16x25x1 Filters",
                  "Dell Intel Core i5-1355U Laptop", "Rash Guard UPF50+", "4K HDR10+ Smart TV", "Cabinet 20x26-inch", "Lens 12-60mm"):
            self.assertIsNone(model_code(t), t)

    def test_gap_does_not_sleep(self):
        import time
        import kr_price
        kr_price._last.clear()
        self.assertTrue(kr_price._gap("danawa"))
        t0 = time.time()
        self.assertFalse(kr_price._gap("danawa"))          # 간격 안 찼으면 기다리지 않고 건너뜀
        self.assertLess(time.time() - t0, 1)
        kr_price._last.clear()


if __name__ == "__main__":
    unittest.main()

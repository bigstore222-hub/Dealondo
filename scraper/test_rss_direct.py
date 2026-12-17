import unittest

import sources

AMZ_CONTENT = ('<div>Amazon.com has NBA 2K27 for $24.99.<br /><a href="https://slickdeals.net/click?sdfib=1&amp;u3=abc" '
               'data-aps-asin="B0H9Z71PJK" data-aps-asc-tag="slickdeals09-20" rel="nofollow">https://www.amazon.com/dp/B0H9Z71PJK?th=1</a></div>')


class RssDirectTest(unittest.TestCase):
    def test_asin_attr(self):
        self.assertEqual(sources.rss_direct_url("", AMZ_CONTENT), "https://www.amazon.com/dp/B0H9Z71PJK")

    def test_anchor_text_store_url(self):
        c = '<a href="https://slickdeals.net/click?x=1">https://www.lowes.com/pd/Foo/123456?cm=1</a>'
        self.assertEqual(sources.rss_direct_url("", c), "https://www.lowes.com/pd/Foo/123456?cm=1")

    def test_desc_bare_url_and_skip_slickdeals(self):
        d = "Sam's Club has it. See https://slickdeals.net/f/1 and https://www.samsclub.com/p/x/P1."
        self.assertEqual(sources.rss_direct_url(d, ""), "https://www.samsclub.com/p/x/P1")

    def test_none(self):
        self.assertEqual(sources.rss_direct_url("no links here", "<div>text</div>"), "")

    def test_item_gets_signals(self):
        d = sources.parse_slickdeals_item("$24.99: NBA 2K27 at Amazon", "https://slickdeals.net/f/20547327-x?utm=1",
                                          "Amazon.com has NBA 2K27 for $24.99.", AMZ_CONTENT, frontpage=False)
        self.assertEqual(d.signals["direct_url"], "https://www.amazon.com/dp/B0H9Z71PJK")
        self.assertEqual(d.signals["asin"], "B0H9Z71PJK")


if __name__ == "__main__":
    unittest.main()


class TruncatedTest(unittest.TestCase):
    def test_truncated_anchor_text_skipped(self):
        c = '<a href="https://slickdeals.net/click?x=1">https://www.lowes.com/pd/Bosch-Bu...1000578257</a>'
        self.assertEqual(sources.rss_direct_url("", c), "")
        d = "Lowe's has it https://www.lowes.com/pd/Bosch-Bulldog/1000578257"
        self.assertEqual(sources.rss_direct_url(d, c), "https://www.lowes.com/pd/Bosch-Bulldog/1000578257")

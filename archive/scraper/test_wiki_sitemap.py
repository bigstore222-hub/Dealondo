"""wiki sitemap 나이별 changefreq/priority 테스트 — 네트워크 없이 돈다.

실행: cd scraper && python -m unittest test_wiki_sitemap -v
"""
import unittest
from datetime import datetime, timedelta, timezone

import wiki_build as W

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


class SitemapTest(unittest.TestCase):
    def test_tier_by_age(self):
        self.assertEqual(W.sitemap_tier(NOW - timedelta(days=1), NOW), ("hourly", "0.8"))
        self.assertEqual(W.sitemap_tier(NOW - timedelta(days=3), NOW), ("hourly", "0.8"))
        self.assertEqual(W.sitemap_tier(NOW - timedelta(days=10), NOW), ("daily", "0.6"))
        self.assertEqual(W.sitemap_tier(NOW - timedelta(days=30), NOW), ("weekly", "0.4"))
        self.assertEqual(W.sitemap_tier(None, NOW), ("weekly", "0.4"))

    def test_last_activity_takes_latest_of_deals_and_comments(self):
        data = {
            "deals": [{"store_id": 1, "brand_id": 2, "posted_at": "2026-12-01T00:00:00+00:00"},
                      {"store_id": 1, "brand_id": None, "posted_at": None}],
            "comments": [{"store_id": 1, "brand_id": None, "created_at": "2026-12-05T00:00:00Z"}],
        }
        last = W.last_activity(data)
        self.assertEqual(last[("store_id", 1)].day, 5)
        self.assertEqual(last[("brand_id", 2)].day, 1)
        self.assertNotIn(("brand_id", None), last)

    def test_xml(self):
        xml = W.sitemap_xml([("https://x.test/wiki/index.html", NOW - timedelta(days=1), "1.0"),
                             ("https://x.test/wiki/a&b.html", None, None)], NOW)
        self.assertIn("<lastmod>2026-12-08</lastmod><changefreq>hourly</changefreq><priority>1.0</priority>", xml)
        self.assertIn("a&amp;b.html</loc><changefreq>weekly</changefreq><priority>0.4</priority>", xml)


if __name__ == "__main__":
    unittest.main()

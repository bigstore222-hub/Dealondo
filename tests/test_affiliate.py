"""affiliate.wrap / strip_foreign: 남의 제휴 흔적을 벗기고 딜온도 링크만 남기는지 검사. 실행: python tests/test_affiliate.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scraper"))
os.environ["RADAR_AMAZON_TAG"] = "dealondo-20"
os.environ["RADAR_SKIMLINKS_ID"] = "123X456"
import affiliate  # noqa: E402

CJ = ("https://www.anrdoezrs.net/click-111-222?url=https%3A%2F%2Fwww.macys.com%2Fshop%2Fp%3FID%3D5%26cjevent%3Dabc")


def test_cj_wrapper_removed():
    assert affiliate.strip_foreign(CJ) == "https://www.macys.com/shop/p?ID=5"
    out = affiliate.wrap(CJ)
    assert "cjevent" not in out and "anrdoezrs" not in out and out.startswith("https://go.skimresources.com/")


def test_foreign_amazon_tag_replaced():
    assert affiliate.wrap("https://www.amazon.com/dp/B0X?tag=other-20&th=1") == "https://www.amazon.com/dp/B0X?th=1&tag=dealondo-20"
    assert affiliate.wrap("https://www.amazon.com/dp/B0X").endswith("?tag=dealondo-20")


def test_utm_removed_params_kept():
    assert affiliate.strip_foreign("https://www.nike.com/t/shoe?utm_source=x&size=9") == "https://www.nike.com/t/shoe?size=9"


def test_no_double_wrap_of_skimlinks():
    out = affiliate.wrap("https://go.skimresources.com/?id=999X1&url=https%3A%2F%2Fwww.nike.com%2Fa")
    assert out.count("skimresources") == 1 and "999X1" not in out


def test_amazon_tag_removed_without_own_tag():
    u = "https://www.amazon.com/dp/B0X?tag=other-20&linkCode=ll1&th=1"
    assert affiliate.strip_foreign(u) == "https://www.amazon.com/dp/B0X?th=1"
    assert affiliate.strip_foreign("https://shop.com/p?tag=red") == "https://shop.com/p?tag=red"


def test_impact_params_and_awin_wrapper_removed():
    assert affiliate.strip_foreign("https://www.nordstromrack.com/s/x/1?irgwc=1&clickid=a&color=2") == "https://www.nordstromrack.com/s/x/1?color=2"
    u = "https://www.awin1.com/cread.php?awinaffid=2&ued=https%3A%2F%2Fshop.com%2Fp%2F1"
    assert affiliate.strip_foreign(u) == "https://shop.com/p/1"


def test_expand_only_touches_short_links():
    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def geturl(self): return "https://www.amazon.com/dp/B0X?tag=other-20"

    real, calls = affiliate.netguard.urlopen, []
    affiliate.netguard.urlopen = lambda req, timeout: calls.append(req.full_url) or Resp()
    try:
        assert affiliate.expand("https://www.nike.com/a") == "https://www.nike.com/a" and not calls
        assert affiliate.expand("https://amzn.to/abc") == "https://www.amazon.com/dp/B0X?tag=other-20"
    finally:
        affiliate.netguard.urlopen = real


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)

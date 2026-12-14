import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scraper"))
import curate  # noqa: E402


def _deals(n, **kw):
    return [dict(title=f"item{i} widget", brand="", score=60, **kw) for i in range(n)]


def test_unbranded_deals_get_their_own_cap():
    """브랜드 빈칸은 한 브랜드가 아니다 — 6건(etc)·1건(unknown)이 아니라 40건까지(12/14)."""
    for tier in ("", "unknown"):
        assert len(curate.cap_per_brand(_deals(50, brand_tier=tier))) == 40


def test_unbranded_cap_keeps_highest_scores_and_named_brands_unchanged():
    deals = _deals(45)
    deals[-1]["score"] = 90
    named = [dict(title=f"shoe{i}", brand="Nike", brand_tier="known", score=60) for i in range(9)]
    out = curate.cap_per_brand(deals + named)
    assert deals[-1] in out
    assert sum(d["brand"] == "Nike" for d in out) == curate.BRAND_CAP["known"]

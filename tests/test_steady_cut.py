"""딜보드 STEADY 기준 점수. 실행: python -m pytest tests/test_steady_cut.py -q"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import curate  # noqa: E402


def _row(name, score, urgency="STEADY", **signals):
    return {"title": name, "score": score, "urgency": urgency, "signals": signals}


def test_drop_low_steady():
    rows = [_row("low", 59), _row("edge", 60), _row("hot-urgency", 50, "HOT"), _row("pick", 0, editor_pick=True),
            _row("board", 52, sd_hot=True), _row("no-score", None)]
    assert [r["title"] for r in curate.drop_low_steady(rows)] == ["edge", "hot-urgency", "pick", "board"]

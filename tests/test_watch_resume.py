"""시간 예산에 걸려도 뒤쪽 사이트가 다음 회차에 차례를 받는지(2027-01-02)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import sources  # noqa: E402
import store  # noqa: E402
import watchlist  # noqa: E402


def _sites(names):
    return [watchlist.Site("T4", d, d, 0, "YES") for d in names]


def _run(monkeypatch, tmp_path, names, per_round):
    """한 회차에 per_round 곳만 돌 시간이 있는 상황. 실제로 방문한 도메인을 돌려준다."""
    clock, seen = [0.0], []

    def fetch(url, timeout=12):
        seen.append(url.split("//")[1].split("/")[0].removeprefix("www."))
        clock[0] += 10
        return "<html></html>"

    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "radar.db"))
    monkeypatch.setattr("time.time", lambda: clock[0])
    monkeypatch.setattr(watchlist, "crawlable", lambda: _sites(names))
    monkeypatch.setattr(sources, "FETCH_BUDGET_SEC", per_round * 10 - 5)
    monkeypatch.setattr(sources, "check_robots", lambda u: True)
    monkeypatch.setattr(sources, "_http_get", fetch)
    monkeypatch.setattr(sources, "renderer", None)
    monkeypatch.setattr(sources, "generic_sale_parser", lambda h, s: [{"url": "u", "title": "t", "price_current": 1}])
    sources.fetch_watchlist(tiers=("T4",))
    return seen


def test_next_round_continues(monkeypatch, tmp_path):
    names = ["a.com", "b.com", "c.com", "d.com", "e.com"]
    rounds = [_run(monkeypatch, tmp_path, names, 2) for _ in range(3)]
    assert rounds == [["a.com", "b.com"], ["c.com", "d.com"], ["e.com", "a.com"]]


def test_unknown_cursor_starts_from_top():
    assert [s.domain for s in sources._resume_after(_sites(["a.com", "b.com"]), "gone.com")] == ["a.com", "b.com"]

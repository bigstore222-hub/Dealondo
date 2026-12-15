import pytest
import threads_api as T


def test_board_link_is_never_published():
    with pytest.raises(T.ThreadsError, match="딜보드"):
        T.publish_post("u", "t", "계산기 https://bigstore222-hub.github.io/Dealondo/calc.html")


def test_instagram_has_no_profile_or_board_guide():
    import datetime as dt
    import ig_post as P
    pick = ({"brand": "Coach"}, {"brand": "코치", "now": 50.0, "pct": 60, "krw_now": 70000})
    for text in (P.end_body(), P.caption([pick], dt.datetime(2026, 12, 15, 21))):
        assert "프로필" not in text and "딜보드" not in text

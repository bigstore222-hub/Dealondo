import pytest
import threads_api as T


def test_board_link_is_never_published():
    with pytest.raises(T.ThreadsError, match="딜보드"):
        T.publish_post("u", "t", "계산기 https://bigstore222-hub.github.io/Dealondo/calc.html")


def test_instagram_has_no_profile_or_board_guide():
    import datetime as dt
    import ig_post as P
    now = dt.datetime(2026, 12, 28, 21, tzinfo=P.KST)
    for it in P.items():
        text = P.caption(it, now) + str(P.slides(it))
        assert not any(w in text for w in P.BANNED), it["id"]

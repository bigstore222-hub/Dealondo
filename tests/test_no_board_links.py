import pytest
import threads_api as T


def test_board_link_is_never_published():
    with pytest.raises(T.ThreadsError, match="딜보드"):
        T.publish_post("u", "t", "계산기 https://bigstore222-hub.github.io/Dealondo/calc.html")

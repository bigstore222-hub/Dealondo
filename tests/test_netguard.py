import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scraper"))
import netguard  # noqa: E402


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "http://127.0.0.1/", "http://192.168.0.1/",
                                 "http://10.0.0.5:8080/", "http://169.254.169.254/", "http://[::1]/",
                                 "http://[::ffff:127.0.0.1]/", "http://2130706433/", "http://localhost/"])
def test_blocks_non_public(url):
    assert netguard.is_public(url) is False


def test_allows_public_ip():
    netguard.check_url("https://93.184.216.34/p")


def test_redirect_to_internal_is_blocked():
    with pytest.raises(netguard.Blocked):
        netguard._Redirect().redirect_request(None, None, 302, "x", {}, "http://192.168.0.1/")


def test_size_limit():
    assert netguard.read_limited(io.BytesIO(b"a" * 10), 10) == b"a" * 10
    with pytest.raises(netguard.TooLarge):
        netguard.read_limited(io.BytesIO(b"a" * 11), 10)

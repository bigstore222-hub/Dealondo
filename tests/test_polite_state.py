"""polite.py 상태 파일 공유·robots.txt 판정 검사. 실행: python -m pytest tests/test_polite_state.py"""
import io, json, os, sys, urllib.error
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import pytest
import polite


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("RADAR_DB", str(tmp_path / "radar.db"))
    monkeypatch.setattr(polite, "_state", None)
    monkeypatch.setattr(polite, "_stamp_seen", None)
    monkeypatch.setattr(polite, "_robots", {})
    return tmp_path


def _other_process_marks_blocked(url, status=429):
    """다른 프로세스가 같은 상태 파일에 백오프를 쓴 것을 흉내: 이 프로세스의 메모리를 건드리지 않고 파일만 바꾼다."""
    p = polite._state_path()
    try:
        with open(p, encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        st = {"backoff": {}, "cond": {}}
    st["backoff"][polite._bkey(url)] = {"n": 1, "until": polite.time.time() + 3600, "status": status, "at": "x"}
    with open(p, "w", encoding="utf-8") as f:
        json.dump(st, f)


def test_backoff_written_by_other_process_is_seen():
    polite._load()                                    # 이 프로세스가 먼저 상태를 읽어 둔다
    _other_process_marks_blocked("https://a.com/x")
    assert polite.backing_off("https://a.com/x") > 0


def test_own_save_does_not_erase_other_process_backoff():
    polite._load()
    _other_process_marks_blocked("https://a.com/x")
    polite._mark_blocked("https://b.com/y", 403)      # 이 프로세스의 쓰기가 a.com 기록을 지우면 안 된다
    assert polite.backing_off("https://a.com/x") > 0
    assert polite.backing_off("https://b.com/y") > 0


def test_clear_block_persists():
    polite._mark_blocked("https://a.com/x", 429)
    polite._clear_block("https://a.com/x")
    polite._state = None; polite._stamp_seen = None   # 새 프로세스처럼 다시 읽기
    assert polite.backing_off("https://a.com/x") == 0


def _robots_response(monkeypatch, outcome):
    """outcome: 본문 문자열이면 200, 정수면 HTTPError, 예외 인스턴스면 그대로 발생."""
    def fake(req, timeout=0):
        if isinstance(outcome, int):
            raise urllib.error.HTTPError(req.full_url, outcome, "x", {}, io.BytesIO(b""))
        if isinstance(outcome, Exception):
            raise outcome
        class R(io.BytesIO):
            def __enter__(s): return s
            def __exit__(s, *a): return False
        return R(outcome.encode())
    monkeypatch.setattr(polite.urllib.request, "urlopen", fake)


def test_robots_missing_file_allows(monkeypatch):
    _robots_response(monkeypatch, 404)
    assert polite.allowed("https://a.com/p") is True


@pytest.mark.parametrize("code", [401, 403, 429, 500, 503])
def test_robots_forbidden_or_server_error_blocks(monkeypatch, code):
    _robots_response(monkeypatch, code)
    assert polite.allowed("https://a.com/p") is False


def test_robots_network_error_blocks_then_recovers_after_ttl(monkeypatch):
    _robots_response(monkeypatch, OSError("down"))
    assert polite.allowed("https://a.com/p") is False
    _robots_response(monkeypatch, "User-agent: *\nAllow: /\n")
    assert polite.allowed("https://a.com/p") is False                      # 15분 안에는 다시 묻지 않는다
    host, (rp, until) = next(iter(polite._robots.items()))
    polite._robots[host] = (rp, 0)                                         # 만료
    assert polite.allowed("https://a.com/p") is True


def test_robots_rules_are_applied(monkeypatch):
    _robots_response(monkeypatch, "User-agent: *\nDisallow: /private\n")
    assert polite.allowed("https://a.com/ok") is True
    assert polite.allowed("https://a.com/private/x") is False


def test_robots_success_cached_24h(monkeypatch):
    _robots_response(monkeypatch, "User-agent: *\nAllow: /\n")
    polite.allowed("https://a.com/p")
    _, until = polite._robots["a.com"]
    assert 23 * 3600 < until - polite.time.time() <= 24 * 3600

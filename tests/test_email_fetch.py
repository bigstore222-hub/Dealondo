"""sources_email._fetch_account: 메일 한 통 해석 실패가 나머지를 막지 않고, 오류 종류가 상태에 남는다."""
import email
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import sources_email as SE  # noqa: E402


class FakeIMAP:
    def __init__(self, host, fail_search=False):
        self.fail_search = fail_search
    def login(self, u, p): pass
    def select(self, *a, **k): pass
    def search(self, *a):
        if self.fail_search:
            raise OSError("boom")
        return "OK", [b"1 2"]
    def fetch(self, i, what): return "OK", [(b"x", b"Subject: s" + i + b"\r\n\r\nbody")]
    def logout(self): pass


def test_bad_message_does_not_stop_batch(monkeypatch):
    seen = []
    def parse(msg):
        seen.append(msg["Subject"])
        if msg["Subject"] == "s1":
            raise ValueError("bad mail")
        return None
    monkeypatch.setattr(SE.imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(SE, "parse_message", parse)
    deals, n, state = SE._fetch_account("gmail", "h", "u", "p", 2, 10)
    assert seen == ["s1", "s2"] and n == 2 and state == "해석 오류 ValueError"


def test_read_error_keeps_type(monkeypatch):
    monkeypatch.setattr(SE.imaplib, "IMAP4_SSL", lambda h: FakeIMAP(h, fail_search=True))
    assert SE._fetch_account("gmail", "h", "u", "p", 2, 10)[2] == "읽기 오류 OSError"


def test_parse_message_runs_on_known_sender():
    # 2026-12 회귀: SENDER_MAP·할인 정규식 정의가 지워져 메일마다 NameError 가 났다
    msg = email.message_from_string(
        "From: Macy's <deals@email.macys.com>\nSubject: Extra 20% off sale, up to 60% off\n\n"
        "Shop now https://www.macys.com/sale $80 -> $40\n")
    SE.parse_message(msg)   # 예외 없이 끝나야 한다

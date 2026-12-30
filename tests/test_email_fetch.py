"""sources_email._fetch_account: 메일 한 통 해석 실패가 나머지를 막지 않고, 오류 종류가 상태에 남는다."""
import email
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import sources_email as SE  # noqa: E402


class FakeIMAP:
    FROM = {}                      # 메일 번호 → From 헤더
    def __init__(self, host, fail_search=False, timeout=None):
        self.fail_search = fail_search
        self.fetched = []
    def login(self, u, p): pass
    def select(self, *a, **k): pass
    def search(self, *a):
        if self.fail_search:
            raise OSError("boom")
        return "OK", [b"1 2"]
    def fetch(self, ids, what):
        self.fetched.append((ids, what))
        out = []
        for i in ids.split(b","):
            frm = self.FROM.get(i, b"x@unknown.example")
            out += [(i + b" (BODY[] {1}", b"From: " + frm + b"\r\nSubject: s" + i + b"\r\n\r\nbody"), b")"]
        return "OK", out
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


def test_only_known_senders_get_full_body(monkeypatch):
    # 12/12: 200통 본문을 한 통씩 받다 Gmail TimeoutError — 헤더는 한 번에, 본문은 아는 발신자만
    made = []
    def imap(h, timeout=None):
        made.append(FakeIMAP(h, timeout=timeout)); return made[-1]
    monkeypatch.setattr(FakeIMAP, "FROM", {b"1": b"Macy's <deals@email.macys.com>",
                                           b"2": b"Macy's <deals@email.macys.com>"})
    monkeypatch.setattr(FakeIMAP, "search", lambda self, *a: ("OK", [b"1 2 3"]))
    monkeypatch.setattr(SE.imaplib, "IMAP4_SSL", imap)
    monkeypatch.setattr(SE, "_save_codes", lambda *a: None)
    SE._fetch_account("gmail", "h", "u", "p", 2, 10)
    assert made[0].fetched[0][0] == b"1,2,3" and "HEADER" in made[0].fetched[0][1]
    assert made[0].fetched[1:] == [(b"1,2", "(BODY.PEEK[])")]


def test_read_error_keeps_type(monkeypatch):
    monkeypatch.setattr(SE.imaplib, "IMAP4_SSL", lambda h, timeout=None: FakeIMAP(h, fail_search=True))
    assert SE._fetch_account("gmail", "h", "u", "p", 2, 10)[2] == "읽기 오류 OSError"


def test_parse_message_runs_on_known_sender():
    # 2026-12 회귀: SENDER_MAP·할인 정규식 정의가 지워져 메일마다 NameError 가 났다
    msg = email.message_from_string(
        "From: Macy's <deals@email.macys.com>\nSubject: Extra 20% off sale, up to 60% off\n\n"
        "Shop now https://www.macys.com/sale $80 -> $40\n")
    SE.parse_message(msg)   # 예외 없이 끝나야 한다


def test_fetch_records_config_problems(monkeypatch):
    logged = []
    monkeypatch.setattr(SE, "_log_run", lambda con, n, ok, k, err="": logged.append((n, ok, err)))
    monkeypatch.setattr(SE, "_fetch_account", lambda *a: ([], 0, "정상"))
    monkeypatch.setenv("RADAR_IMAP_ACCOUNTS", "gmail,naver")
    monkeypatch.setenv("RADAR_IMAP_GMAIL_USER", "u"); monkeypatch.setenv("RADAR_IMAP_GMAIL_PASS", "p")
    monkeypatch.delenv("RADAR_IMAP_NAVER_USER", raising=False); monkeypatch.delenv("RADAR_IMAP_NAVER_PASS", raising=False)
    SE.fetch_email_deals()
    assert ("naver", False, "USER/PASS 미설정") in logged
    assert "naver:USER/PASS 미설정" in SE.STATUS["newsletter"]["state"]
    monkeypatch.setenv("RADAR_IMAP_ACCOUNTS", "")
    monkeypatch.setenv("RADAR_IMAP_USER", "u"); monkeypatch.setenv("RADAR_IMAP_PASS", "p")
    SE.fetch_email_deals()
    assert "목록없음" in SE.STATUS["newsletter"]["state"]
    monkeypatch.setenv("\ufeffRADAR_IMAP_ACCOUNTS", "gmail,naver")
    SE.fetch_email_deals()
    assert "'\\ufeffRADAR_IMAP_ACCOUNTS'" in SE.STATUS["imap_env_names"]
    assert not any("p" == n.strip("'") for n in SE.STATUS["imap_env_names"])   # 값은 싣지 않는다


def _mail(frm, subj):
    return email.message_from_string(f"From: {frm}\nSubject: {subj}\n\nhttps://example.com\n")


def test_naver_subscriptions_are_known_senders():
    for frm in ["BestSecret <news@mail.bestsecret.com>", "Shoe Palace <hello@email.shoepalace.com>",
                "Nordstrom Rack <x@eml.nordstromrack.com>", "Nordstrom <x@e.nordstrom.com>",
                "Jomashop <deals@jomashop.com>", "Saks <x@e.saks.com>", "Ashford <x@email.ashford.com>", "Eddie Bauer <x@e.eddiebauer.com>"]:
        assert SE._sender_domain(_mail(frm, "s")), frm


def test_ignored_promo_senders_are_counted_but_not_personal_mail():
    SE.IGNORED.clear()
    SE.parse_message(_mail("Shop <x@news.unknownshop.com>", "Up to 70% off everything"))
    SE.parse_message(_mail("Friend <me@naver.com>", "점심 약속"))
    assert SE.IGNORED == {"news.unknownshop.com": 1}


def test_sd_alert_bodies_fetched_in_one_command(monkeypatch):
    # 메일을 한 통씩 받으면 Gmail 응답이 느릴 때 수 분이 걸려 핫딜 알림이 늦는다
    made = []
    def imap(h, timeout=None):
        made.append(FakeIMAP(h, timeout=timeout)); return made[-1]
    seen = []
    def parse(msg):
        seen.append(msg["Subject"])
        if msg["Subject"] == "s2":
            raise ValueError("bad mail")
        return None
    monkeypatch.setattr(SE.imaplib, "IMAP4_SSL", imap)
    monkeypatch.setattr(SE, "imap_accounts", lambda: [("gmail", "h", "u", "p")])
    monkeypatch.setattr(SE, "parse_slickdeals_alert", parse)
    monkeypatch.setattr(SE, "parse_slickdeals_more", lambda m: [])
    SE.fetch_slickdeals_alert_deals()
    assert made[0].fetched == [(b"1,2", "(BODY.PEEK[])")]
    assert seen == ["s2", "s1"]      # 최신부터, 한 통 실패해도 나머지는 읽는다


def test_sd_alert_prefers_dedicated_account(monkeypatch):
    made = []
    class Rec(FakeIMAP):
        def login(self, u, p): made.append(u)
    monkeypatch.setattr(SE.imaplib, "IMAP4_SSL", lambda h, timeout=None: Rec(h))
    monkeypatch.setattr(SE, "imap_accounts", lambda: [("gmail", "h", "nas@x", "p")])
    monkeypatch.setattr(SE, "parse_slickdeals_alert", lambda m: None)
    monkeypatch.setattr(SE, "parse_slickdeals_more", lambda m: [])
    monkeypatch.setenv("RADAR_IMAP_SD_USER", "me@x"); monkeypatch.setenv("RADAR_IMAP_SD_PASS", "pw")
    SE.fetch_slickdeals_alert_deals()
    monkeypatch.delenv("RADAR_IMAP_SD_USER")
    SE.fetch_slickdeals_alert_deals()
    assert made == ["me@x", "nas@x"]


def test_sale_notice_without_price_is_not_a_deal(monkeypatch):
    # 2026-12-31: "get 50% off" 메일이 $100 -> $50 상품으로 딜보드에 올라갔다
    msg = _mail("Amazon <x@amazon.com>", "limited time offer - get 50% off on your business purchases")
    d = SE.parse_message(msg)
    assert d.price_current is None and d.price_list is None
    priced = email.message_from_string("From: x@macys.com\nSubject: 50% off\n\n$80 -> $40\n")
    assert SE.parse_message(priced).price_current == 40

    saved = []
    monkeypatch.setattr(SE, "_save_codes", lambda d, m: saved.append(d.source))

    class M(FakeIMAP):
        def fetch(self, ids, what):
            return "OK", [(b"1 (x", msg.as_bytes())]

    monkeypatch.setattr(SE.imaplib, "IMAP4_SSL", lambda h, timeout=None: M(h))
    assert SE._fetch_account("gmail", "h", "u", "p", 2, 10)[0] == []
    assert saved == ["amazon.com"]          # 코드 저장은 그대로

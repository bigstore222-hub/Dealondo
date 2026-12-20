"""5단계: 수집처 감시(scheduler.check_health·health_banner·_collect)와 품질 점검 도구(review_sample·audit_data --shadow)."""
import csv, json, os, sqlite3, sys, tempfile
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import scheduler, store, deal_log  # noqa: E402
import review_sample, audit_data  # noqa: E402

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def db():
    c = sqlite3.connect(":memory:"); c.executescript(store.SCHEMA)
    return c


def runs(c, src, seq, start=NOW - timedelta(hours=1)):
    """seq: [(ok, n)] 오래된 것부터."""
    for i, (ok, n) in enumerate(seq):
        t = (start + timedelta(minutes=i)).isoformat(timespec="seconds")
        c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES (?,?,?,?,?)", (src, t, ok, n, "" if ok else "HTTPError 503"))


def test_fail_and_zero_streaks_with_dedupe():
    c = db()
    runs(c, "dealnews", [(0, 0)] * 3)
    runs(c, "woot_api", [(1, 0)] * 3)
    runs(c, "email:naver", [(1, 0)] * 3)          # 메일은 0건이 정상
    runs(c, "laptop:macys_sale", [(1, 0)] * 3)    # 노트북: 열렸는데 0건 → 추출 고장
    runs(c, "techbargains", [(0, 0), (0, 0), (1, 5)])  # 마지막이 성공 → 문제 아님
    runs(c, "old_src", [(0, 0)] * 3, start=NOW - timedelta(days=3))   # 24시간 밖 = 비활성
    sent = []
    keys = scheduler.check_health(c, NOW, send=sent.append)
    assert keys == ["fail:dealnews", "zero:laptop:macys_sale", "zero:woot_api"] and "503" in sent[0]
    assert "--probe" in sent[1] and "--probe" not in sent[2]
    assert scheduler.check_health(c, NOW + timedelta(hours=1), send=sent.append) == []      # 6시간 안 재알림 없음
    assert scheduler.check_health(c, NOW + timedelta(hours=7), send=sent.append) == keys   # 지나면 다시


def test_laptop_heartbeat_stale():
    c, d = db(), tempfile.mkdtemp()
    hb = os.path.join(d, "_heartbeat"); os.makedirs(hb)
    for name, age in (("old", 200), ("new", 10)):
        p = os.path.join(hb, f"{name}.json")
        with open(p, "w") as f:
            json.dump({"host": name, "laptop_time": "x"}, f)
        t = (NOW - timedelta(minutes=age)).timestamp(); os.utime(p, (t, t))
    probs = scheduler.health_problems(c, NOW, inbox=d)
    assert [k for k, _ in probs] == ["laptop:old"]


def test_banner_ratio():
    c = db()
    assert scheduler.health_banner(c, NOW) == ""
    runs(c, "a", [(1, 3)]); runs(c, "b", [(0, 0)] * 3); runs(c, "c", [(0, 0)] * 3)
    assert "1곳만" in scheduler.health_banner(c, NOW)
    runs(c, "b", [(1, 1)], start=NOW - timedelta(minutes=10))
    assert scheduler.health_banner(c, NOW) == ""          # 2/3 성공


def test_collect_logs_success_and_failure():
    c = db()
    assert scheduler._collect(c, "T1", "x", "X", lambda: [1, 2]) == [1, 2]
    def boom(): raise RuntimeError("down")
    assert scheduler._collect(c, "T1", "y", "Y", boom) == []
    scheduler._collect(c, "T1", "z", "Z", lambda: [], log=False)
    assert c.execute("SELECT source, ok, n_deals FROM source_run ORDER BY source").fetchall() == [("x", 1, 2), ("y", 0, 0)]


def _deal_db():
    c = sqlite3.connect(":memory:"); deal_log.ensure(c)
    seen = (NOW - timedelta(days=1)).isoformat(timespec="seconds")
    rows = [(f"p{i}", 1, "B", "", "published") for i in range(45)]
    rows += [(f"r{i}", 0, "", code, "scored") for i, code in enumerate(["fit_reject"] * 2 + ["ab_fail"] * 20 + ["cost_unavailable"] * 2)]
    for k, v2, why, code, stage in rows:
        c.execute("INSERT INTO deal_log(deal_key, title, first_seen, last_seen, stage, v2_publish, pass_reason, reject_code, rules_version) "
                  "VALUES (?,?,?,?,?,?,?,?,'judge@test')", (k, k, seen, seen, stage, v2, why, code))
    return c


def test_review_sample_and_score():
    rows = review_sample.sample(_deal_db(), NOW, seed=1)
    assert sum(r["engine_publish"] for r in rows) == 40 and len(rows) == 50
    rej = [r["reject_code"] for r in rows if not r["engine_publish"]]
    assert rej.count("fit_reject") == 2 and rej.count("cost_unavailable") == 2     # 사유별로 고르게
    p = os.path.join(tempfile.mkdtemp(), "s.csv")
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=review_sample.COLS); w.writeheader()
        for i, r in enumerate(rows):
            r["keep"] = str(r["engine_publish"] if i >= 5 else 1 - r["engine_publish"])   # 5건 불일치
            w.writerow(r)
    res = review_sample.score([p])
    assert res["total"] == 50 and res["agree"] == 45
    assert not review_sample._outside_repo(review_sample.ROOT) and review_sample._outside_repo(tempfile.gettempdir())


def test_audit_shadow():
    res = audit_data.shadow(_deal_db(), NOW)
    assert res["total"] == 69 and res["grid"][(True, True)] == 45 and res["grid"][(False, False)] == 24


def test_source_summary_last_run_short_error():
    c = db()
    runs(c, "email:naver", [(1, 3), (0, 0)])
    runs(c, "old", [(1, 1)], start=NOW - timedelta(days=3))
    c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES ('x', ?, 0, 0, 'URLError: <urlopen error https://secret.example/path?k=v>')",
              (NOW.isoformat(timespec="seconds"),))
    s = scheduler.source_summary(c, NOW)
    assert set(s) == {"email:naver", "x"} and s["email:naver"]["ok"] is False and s["x"]["err"] == "URLError"


def test_sd_alert_silent_for_a_day():
    # 12/13: 알림 메일이 열흘 넘게 0건이었는데 '정상'으로만 남아 핫딜을 놓쳤다
    def keys(c):
        return [k for k, _ in scheduler.health_problems(c, NOW, inbox=tempfile.mkdtemp())]
    def run(c, hours_ago, n):
        c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES ('email:sd_alert',?,1,?,'')",
                  ((NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds"), n))
    c = db()
    for h in (24, 12, 0):
        run(c, h, 0)
    assert "sd-alert:silent" in keys(c)
    run(c, 6, 3)
    assert "sd-alert:silent" not in keys(c)
    c = db()                       # 방금 켠 직후에는 조용히
    run(c, 1, 0)
    assert "sd-alert:silent" not in keys(c)


def test_sd_mail_deal_sent_at_night_and_once(monkeypatch):
    # 새벽(KST 0~8시)은 미국 낮 — 내가 건 알림 메일 딜을 8시까지 미루면 품절된다. 같은 딜이 RSS 로도 오면 1번만.
    from types import SimpleNamespace as NS
    import alert_gate, curate, membership
    def deal(url, source, method):
        return NS(url=url, source=source, collection_method=method, urgency="HOT", title=url)
    rss = deal("https://slickdeals.net/f/1", "slickdeals", "rss")
    mail = deal("https://slickdeals.net/f/1", "slickdeals:amazon.com", "email")
    other = deal("https://x.example/2", "macys.com", "email")          # 뉴스레터는 지금처럼 슬롯 대기
    sent = []
    monkeypatch.setattr(curate, "curate", lambda ds: ds)
    monkeypatch.setattr("dataclasses.asdict", lambda x: {"url": x.url})
    monkeypatch.setattr(alert_gate, "select", lambda fresh, *a: fresh)
    monkeypatch.setattr(alert_gate, "sent_today", lambda con: 0)
    monkeypatch.setattr(alert_gate, "flush_digest", lambda *a: 0)
    monkeypatch.setattr(membership, "publish", lambda ds, con: sent.extend(ds))
    monkeypatch.setattr(store, "mark_notified", lambda con, ds: None)
    monkeypatch.setattr(scheduler, "in_publish_slot", lambda now=None: False)
    pending = scheduler.dispatch([rss, mail, other], db(), [])
    assert [d.url for d in sent] == [rss.url]
    assert [d.url for d in pending] == [other.url]


def test_watchlist_t1_zero_is_expected():
    c = db()
    runs(c, "watchlist:T1", [(1, 0)] * 3)
    assert scheduler.health_problems(c, NOW) == []


def test_idle_zero_run_is_not_parser_break():
    """페이지는 정상 파싱했지만 신규 글이 없어 0건(error='idle…')이면 '구조 변경' 경보를 내지 않는다. 파싱 0건이면 그대로 경보."""
    c = db()
    for i in range(3):
        t = (NOW - timedelta(minutes=10 - i)).isoformat(timespec="seconds")
        c.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES (?,?,?,?,?)", ("jp", t, 1, 0, "idle: 파싱 36건·신규 0"))
    runs(c, "other", [(1, 0)] * 3)
    assert [k for k, _ in scheduler.health_problems(c, NOW)] == ["zero:other"]


def test_collect_marks_idle_only_when_parsed():
    c = db()
    scheduler._collect(c, "T2", "jp", "일본", lambda: [], idle=lambda: 36)
    scheduler._collect(c, "T2", "jp2", "일본", lambda: [], idle=lambda: 0)
    got = dict(c.execute("SELECT source, error FROM source_run").fetchall())
    assert got["jp"].startswith("idle") and got["jp2"] == ""

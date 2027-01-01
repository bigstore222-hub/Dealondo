"""노트북 수집 결과 입구(sources.fetch_inbox_deals)·메일 계정 목록 검사. 실행: python -m pytest tests/test_sd_inbox.py -q"""
import gzip, json, os, sqlite3, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import sources, store  # noqa: E402

SITES = {"sites": [{"name": "m", "url": "https://www.macys.com/x", "domain": "macys.com"}]}


def env():
    d = tempfile.mkdtemp()
    sites = os.path.join(d, "sites.json")
    with open(sites, "w", encoding="utf-8") as f:
        json.dump(SITES, f)
    inbox = os.path.join(d, "inbox"); os.makedirs(inbox)
    c = sqlite3.connect(":memory:"); c.executescript(store.SCHEMA)
    return inbox, sites, c


def put(inbox, name, doc):
    p = os.path.join(inbox, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(doc if isinstance(doc, str) else json.dumps(doc))
    return p


def good(**kw):
    it = {"title": "Polo shirt", "url": "https://www.macys.com/shop/product/1", "price_usd": 19.99,
          "list_price_usd": 60.0, "store": "Macy's", **kw}
    return {"source": "macys_sale", "collected_at": "2026-12-10T10:00:00+09:00", "status": "ok", "items": [it]}


def test_good_file_to_done_and_deal():
    inbox, sites, c = env()
    put(inbox, "a.json", good(model_code="ABC-1"))
    ds = sources.fetch_inbox_deals(c, inbox, sites)
    assert len(ds) == 1 and ds[0].source == "laptop:macys_sale" and ds[0].price_list == 60.0
    assert (ds[0].model_code, ds[0].model_code_source) == ("ABC-1", "jsonld")
    assert os.listdir(os.path.join(inbox, "done")) == ["a.json"] and not os.path.exists(os.path.join(inbox, "a.json"))
    assert c.execute("SELECT source, ok, n_deals FROM source_run").fetchone() == ("laptop:macys_sale", 1, 1)


def test_tmp_and_subfolders_ignored():
    inbox, sites, c = env()
    put(inbox, "b.json.tmp", good())
    os.makedirs(os.path.join(inbox, "_heartbeat"))
    put(os.path.join(inbox, "_heartbeat"), "lap.json", {"host": "lap", "laptop_time": "2026-12-10T10:00:00+09:00"})
    assert sources.fetch_inbox_deals(c, inbox, sites) == []
    assert os.path.exists(os.path.join(inbox, "b.json.tmp"))
    hb = sources.laptop_heartbeats(inbox)
    assert hb["lap"]["laptop_time"] == "2026-12-10T10:00:00+09:00" and hb["lap"]["mtime"]


def test_bad_files_to_bad():
    cases = {
        "big.json": "x" * (sources.INBOX_MAX_BYTES + 1),
        "dom.json": good(url="https://evil.example.com/p"),
        "look.json": good(url="https://macys.com.evil.io/p"),
        "http.json": good(url="http://www.macys.com/p"),
        "miss.json": {"source": "m", "collected_at": "x", "status": "ok", "items": [{"title": "t", "url": "https://macys.com/p"}]},
        "type.json": good(price_usd="19.99"),
        "long.json": good(title="t" * 301),
        "status.json": {**good(), "status": "weird"},
        "many.json": {**good(), "items": good()["items"] * (sources.INBOX_MAX_ITEMS + 1)},
        "notjson.json": "{",
    }
    inbox, sites, c = env()
    for n, doc in cases.items():
        put(inbox, n, doc)
    assert sources.fetch_inbox_deals(c, inbox, sites) == []
    assert sorted(os.listdir(os.path.join(inbox, "bad"))) == sorted(cases)


def test_blocked_status_logged():
    inbox, sites, c = env()
    put(inbox, "blk.json", {"source": "macys_sale", "collected_at": "x", "status": "blocked", "items": []})
    assert sources.fetch_inbox_deals(c, inbox, sites) == []
    assert c.execute("SELECT source, ok, error FROM source_run").fetchone() == ("laptop:macys_sale", 0, "blocked")


def test_done_purged_after_14_days():
    inbox, sites, c = env()
    done = os.path.join(inbox, "done"); os.makedirs(done)
    old = put(done, "old.json", "{}")
    put(done, "new.json", "{}")
    t = time.time() - 15 * 86400
    os.utime(old, (t, t))
    sources.fetch_inbox_deals(c, inbox, sites)
    assert os.listdir(done) == ["new.json"]


def test_html_gz_path_unchanged():
    inbox, sites, c = env()
    with gzip.open(os.path.join(inbox, "123.html.gz"), "wt", encoding="utf-8") as f:
        f.write("<html></html>")
    sources.fetch_inbox_deals(c, inbox, sites)
    assert os.path.exists(os.path.join(inbox, "123.html.gz"))            # .json 입구는 html.gz 를 건드리지 않는다
    old = sources.SD_IMPORT_DIR
    try:
        sources.SD_IMPORT_DIR = inbox
        c.execute("CREATE TABLE IF NOT EXISTS sd_meta (thread TEXT PRIMARY KEY, meta TEXT, fetched_at TEXT)")
        sources.import_sd_inbox(c)
    finally:
        sources.SD_IMPORT_DIR = old
    assert not os.path.exists(os.path.join(inbox, "123.html.gz"))        # 기존 경로는 예전처럼 읽고 지운다


def test_rss_duplicate_dropped():
    import scheduler, deal_log
    from filter_engine import Deal
    c = sqlite3.connect(":memory:"); c.executescript(store.SCHEMA); deal_log.ensure(c)
    mk = lambda src, url: Deal(source=src, source_tier="T1", url=url, title="t", price_current=1.0)
    rss = mk("slickdeals:amazon", "https://slickdeals.net/f/1")
    c.execute("INSERT INTO deal_log(deal_key, source) VALUES (?, 'slickdeals:x')",
              (store.deal_key(mk("x", "https://slickdeals.net/f/2")),))
    inbox = [mk("laptop:sd", "https://slickdeals.net/f/1"), mk("laptop:sd", "https://slickdeals.net/f/2"),
             mk("laptop:sd", "https://slickdeals.net/f/3")]
    kept = scheduler._drop_rss_duplicates(c, [rss], inbox)
    assert [d.url for d in kept] == ["https://slickdeals.net/f/3"]


def test_imap_accounts():
    import sources_email as E
    keys = ["RADAR_IMAP_ACCOUNTS", "RADAR_IMAP_USER", "RADAR_IMAP_PASS", "RADAR_IMAP_NAVER_USER", "RADAR_IMAP_NAVER_PASS"]
    saved = {k: os.environ.pop(k, None) for k in keys}
    try:
        os.environ.update(RADAR_IMAP_USER="g", RADAR_IMAP_PASS="p")
        assert [a[0] for a in E.imap_accounts()] == ["gmail"]                    # 예전 설정 = gmail 하나
        os.environ.update(RADAR_IMAP_ACCOUNTS="gmail,naver", RADAR_IMAP_NAVER_USER="n", RADAR_IMAP_NAVER_PASS="q")
        assert [(a[0], a[1]) for a in E.imap_accounts()] == [("gmail", E.IMAP_HOST), ("naver", "imap.naver.com")]
        del os.environ["RADAR_IMAP_NAVER_PASS"]
        assert [a[0] for a in E.imap_accounts()] == ["gmail"]                    # 비밀번호 빠진 계정은 뺀다
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f(); print("ok", k)


def test_rss_duplicate_fills_price_and_revives_low_score():
    import scheduler, deal_log
    from filter_engine import Deal
    c = sqlite3.connect(":memory:"); c.executescript(store.SCHEMA); deal_log.ensure(c)
    mk = lambda src, n, price=10.0, lp=None: Deal(source=src, source_tier="T1", url=f"https://slickdeals.net/f/{n}",
                                                  title="t", price_current=price, price_list=lp)
    rss = [mk("slickdeals:a", 1), mk("slickdeals:a", 2, lp=30.0), mk("slickdeals:a", 3, price=50.0)]
    # 4=50점 미만, 5=이미 50점 이상, 6=규칙으로 제외, 7=판정 기록 없음
    for n, hard, score in ((4, 1, 47), (5, 1, 50), (6, 0, 0), (7, None, None)):
        c.execute("INSERT INTO deal_log(deal_key, source, hard_pass, score_max) VALUES (?, 'slickdeals:x', ?, ?)",
                  (store.deal_key(mk("x", n)), hard, score))
    inbox = [mk("laptop:sd", n, lp=20.0) for n in (1, 2, 3, 4, 5, 6, 7)]
    kept = scheduler._drop_rss_duplicates(c, rss, inbox)
    assert [d.price_list for d in rss] == [20.0, 30.0, None]      # 비어 있을 때만, 판매가보다 높은 정가만
    assert [d.url[-1] for d in kept] == ["4"]                     # 게시된 적 없고 규칙에도 안 걸린 글만 다시 채점


def test_inbox_report_says_what_happened_to_each_item(tmp_path):
    import json, scheduler, deal_log
    from filter_engine import Deal
    c = sqlite3.connect(":memory:"); c.executescript(store.SCHEMA); deal_log.ensure(c)
    mk = lambda src, n: Deal(source=src, source_tier="T1", url=f"https://slickdeals.net/f/{n}", title=f"t{n}",
                             price_current=10.0)
    c.execute("INSERT INTO deal_log(deal_key, source, hard_pass, score_max) VALUES (?, 'slickdeals:x', 1, 60)",
              (store.deal_key(mk("x", 2)),))
    report = []
    kept = scheduler._drop_rss_duplicates(c, [mk("slickdeals:a", 1)],
                                          [mk("laptop:slickdeals_hot", n) for n in range(1, 7)], report)
    assert [d.url[-1] for d in kept] == ["3", "4", "5", "6"]
    for d, (score, hard, why) in zip(kept, [(70, True, ""), (40, True, ""), (0, False, "H13: 회원 전용")]):
        d.score, d.passed_hard_filter, d.reject_reason = score, hard, why
    scheduler._write_inbox_report(report, kept[:3], str(tmp_path))
    items = json.loads((tmp_path / "_report" / "slickdeals_hot.json").read_text(encoding="utf-8"))["items"]
    assert [i["result"] for i in items] == ["중복", "중복", "게시", "점수 미달", "규칙 제외", "처리에서 빠짐"]
    scheduler._write_inbox_report([], kept, str(tmp_path / "none"))          # 기록할 것이 없으면 아무것도 안 만든다
    assert not (tmp_path / "none").exists()


def test_hot_forum_deals_skip_brand_cap_and_keep_flag():
    import scheduler, curate, deal_log
    from filter_engine import Deal
    c = sqlite3.connect(":memory:"); c.executescript(store.SCHEMA); deal_log.ensure(c)
    mk = lambda src, n: Deal(source=src, source_tier="T1", url=f"https://slickdeals.net/f/{n}", title=f"t{n}",
                             price_current=10.0)
    rss = mk("slickdeals:a", 2)
    inbox = [mk("laptop:slickdeals_front", 1), mk("laptop:slickdeals_hot", 1), mk("laptop:slickdeals_hot", 2),
             mk("laptop:slickdeals_front", 3)]
    kept = scheduler._drop_rss_duplicates(c, [rss], inbox)
    assert [bool((d.signals or {}).get("sd_hot")) for d in kept] == [True, True, False]
    assert rss.signals["sd_hot"]

    rows = [{"score": 90 - i, "brand": ""} for i in range(3)] + [{"score": 52, "brand": "", "signals": {"sd_hot": True}}]
    assert [r["score"] for r in curate.cap_per_brand(rows, caps={"": 6})] == [90, 89, 88, 52]
    old_cap, curate.UNBRANDED_CAP = curate.UNBRANDED_CAP, 2
    try:
        assert [r["score"] for r in curate.cap_per_brand(rows)] == [90, 89, 52]
    finally:
        curate.UNBRANDED_CAP = old_cap

    row = {"url": "https://slickdeals.net/f/9", "title": "x", "source": "laptop:slickdeals_front", "signals": {}}
    fresh = {scheduler._deal_id(row): dict(row)}
    scheduler._carry_hot_flag(fresh, [dict(row, signals={"sd_hot": True})])
    assert fresh[scheduler._deal_id(row)]["signals"] == {"sd_hot": True}

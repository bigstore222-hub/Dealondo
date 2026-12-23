import datetime as dt
import json

import ig_api
import ig_metrics as M
import ig_post as P
import shorts as S

MON = dt.datetime(2026, 12, 28, 21, tzinfo=P.KST)


def test_library_size_and_fields():
    lib = json.loads(P.LIBRARY.read_text(encoding="utf-8"))["topics"]
    rows = [r for g in lib.values() for r in g]
    assert len(rows) >= 140 and len({r[0] for r in rows}) == len(rows)
    for r in rows:
        assert len(r) == 8 and all(r), r[0]
        assert max(len(x) for x in r[0].split("/")) <= 14, r[0]
        assert max(map(len, r[2::2])) <= 28 and max(map(len, r[3::2])) <= 36, r[0]
    ids = [it["id"] for it in P.items()]
    assert len(ids) == len(set(ids)) >= 154
    assert all(2 <= len(P.slides(it)) <= 10 for it in P.items())


def test_posts_only_mon_wed_fri_once_a_day(monkeypatch):
    for k in ("IG_ACCESS_TOKEN", "IG_USER_ID"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("IG_POSTS", "1")
    assert P.due({}, MON)
    assert not P.due({}, MON + dt.timedelta(days=1))
    assert not P.due({"ig": {"days": {"2026-12-28": {"result": "게시"}}}}, MON)


def test_choose_rotates_topics_then_reuses_oldest():
    lib = P.items()
    assert lib[0]["topic"] != lib[1]["topic"]
    days = {(MON - dt.timedelta(days=len(lib) - i)).date().isoformat(): {"result": "게시", "item": it["id"]}
            for i, it in enumerate(lib)}
    assert P.choose({}, MON)["id"] == lib[0]["id"]
    assert P.choose({"ig": {"days": days}}, MON)["id"] == lib[0]["id"]
    days.pop(min(days))
    assert P.choose({"ig": {"days": days}}, MON)["id"] == lib[0]["id"]


def test_reel_hook_shows_only_card_numbers():
    fields = {"BRAND": "어그", "WAS": "$165", "NOW": "$60.28"}
    page = S.hook_page(fields, "https://x/y.jpg")
    assert "$165" in page and "$60.28" in page


def test_metrics_include_reels(monkeypatch, tmp_path):
    monkeypatch.setattr(M, "FILE", tmp_path / "m.json")
    monkeypatch.setattr(M, "creds", lambda: ("t", "u"))
    monkeypatch.setattr(ig_api, "recent_media", lambda u, t: [
        {"id": "1", "timestamp": "2026-12-23T01:30:00+0000", "permalink": "p", "media_product_type": "REELS"}])
    monkeypatch.setattr(ig_api, "media_insights", lambda i, t: {"reach": 7, "views": 9})
    monkeypatch.setattr(ig_api, "account_info", lambda u, t: {"followers_count": 2})
    M.collect({})
    rec = M.load()["posts"]["1"]
    assert rec["kind"] == "릴스" and rec["last"]["views"] == 9

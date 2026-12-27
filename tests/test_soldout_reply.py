"""품절 후속 답글(scraper/soldout.py) — 네트워크 없이 돈다."""
import datetime as dt
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scraper"))
import soldout as SO  # noqa: E402
import tg_inbox as TI  # noqa: E402

URL = "https://www.zappos.com/p/ugg-slipper/product/123"


def _iso(hours_ago: float = 0) -> str:
    return (dt.datetime.now(SO.KST) - dt.timedelta(hours=hours_ago)).isoformat(timespec="seconds")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """게시 기록·radar.db 를 임시 폴더에 만들고, 보낸 텔레그램·스레드 호출을 모은다."""
    status, db = tmp_path / "status.json", tmp_path / "radar.db"
    board = tmp_path / "deals.json"
    board.write_text('{"deals": []}', encoding="utf-8")
    monkeypatch.setattr(SO.TD.TP, "STATUS_JSON", status)
    monkeypatch.setattr(SO.TD, "BOARD", board)
    monkeypatch.setenv("SOLDOUT_DB", str(db))
    sent, posted = [], []

    def tg(method, **kw):
        sent.append((method, kw))
        return {"message_id": len(sent)}

    monkeypatch.setattr(SO.T, "publish_post", lambda uid, token, text, **kw: posted.append((text, kw)) or "r1")
    monkeypatch.setattr(SO, "_check", lambda url: SO.SOLD_OUT)

    def posts(*rows):
        status.write_text(json.dumps({"deals": list(rows)}), encoding="utf-8")

    def watch(url, state):
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE IF NOT EXISTS deal_watch (url TEXT, status TEXT)")
        con.execute("INSERT INTO deal_watch VALUES (?,?)", (url, state))
        con.commit()
        con.close()

    return type("E", (), dict(tg=staticmethod(tg), sent=sent, posted=posted,
                              posts=staticmethod(posts), watch=staticmethod(watch)))


def _row(**kw):
    return {"at": _iso(), "url": URL, "result": "게시 완료", "media_id": "M1", **kw}


def test_due_matches_normalized_url_and_asks_once(env):
    env.posts(_row())
    env.watch("https://zappos.com/p/ugg-slipper/product/123/?color=1", "sold_out")
    st = {}
    assert SO.ask(st, "111", env.tg) == 1
    assert SO.ask(st, "111", env.tg) == 0
    assert len(env.sent) == 1 and env.posted == []          # 묻기만 하고 게시하지 않는다


@pytest.mark.parametrize("change", [{"at": "2020-01-01T00:00:00+09:00"}, {"media_id": ""}, {"result": "실패"}])
def test_due_skips_old_unidentified_and_failed(env, change):
    env.posts(_row(**change))
    env.watch(URL, "sold_out")
    assert SO.due({}) == []


def test_no_db_or_available_is_silent(env):
    env.posts(_row())
    assert SO.due({}) == []
    assert not Path(os.environ["SOLDOUT_DB"]).exists()      # 없는 DB 를 새로 만들지 않는다
    env.watch(URL, "available")
    assert SO.due({}) == []


def test_telegram_failure_asks_again(env):
    env.posts(_row())
    env.watch(URL, "ended")
    st = {}
    assert SO.ask(st, "111", lambda *a, **k: None) == 0
    assert SO.ask(st, "111", env.tg) == 1


def test_press_replies_once_under_original_post(env):
    st = {}
    key = SO.register(st, "M1", URL)
    for _ in range(2):
        SO.press(st, "so", key, "111", env.tg, lambda s: None, dry=False)
    assert len(env.posted) == 1
    text, kw = env.posted[0]
    assert kw["reply_to"] == "M1" and "품절됐어요" in text and "http" not in text
    assert "ugg slipper" in text


def test_press_blocks_available_dry_and_skip(env, monkeypatch):
    st = {}
    key = SO.register(st, "M1", URL)
    SO.press(st, "so", key, "111", env.tg, lambda s: None, dry=True)
    monkeypatch.setattr(SO, "_check", lambda url: SO.AVAILABLE)
    SO.press(st, "so", key, "111", env.tg, lambda s: None, dry=False)
    SO.press(st, "sox", key, "111", env.tg, lambda s: None, dry=False)
    assert env.posted == [] and st["soldout"][key]["status"] == "skipped"


def test_publish_failure_can_retry(env, monkeypatch):
    def boom(*a, **k):
        raise SO.T.ThreadsError("x")
    st = {}
    key = SO.register(st, "M1", URL)
    ok = SO.T.publish_post
    monkeypatch.setattr(SO.T, "publish_post", boom)
    SO.press(st, "so", key, "111", env.tg, lambda s: None, dry=False)
    assert st["soldout"][key]["status"] == "asked"
    monkeypatch.setattr(SO.T, "publish_post", ok)
    SO.press(st, "so", key, "111", env.tg, lambda s: None, dry=False)
    assert st["soldout"][key]["status"] == "replied"


def test_button_from_stranger_is_ignored(env, monkeypatch):
    monkeypatch.setattr(TI, "ALLOWED", {"111"})
    st = {"drafts": {}}
    key = SO.register(st, "M1", URL)
    update = {"update_id": 1, "callback_query": {"id": "c", "from": {"id": 999}, "data": f"so:{key}",
                                                 "message": {"message_id": 1, "chat": {"id": 999}}}}
    TI.handle(st, update, False)
    assert env.posted == []
    assert TI._own_button(update, st)


def test_owner_button_reaches_reply(env, monkeypatch):
    monkeypatch.setattr(TI, "ALLOWED", {"111"})
    monkeypatch.setattr(TI, "tg_safe", env.tg)
    monkeypatch.setattr(TI, "save_state", lambda s: None)
    st = {"drafts": {}}
    key = SO.register(st, "M1", URL)
    TI.handle(st, {"update_id": 1, "callback_query": {"id": "c", "from": {"id": 111}, "data": f"so:{key}",
                                                      "message": {"message_id": 1, "chat": {"id": 111}}}}, False)
    assert len(env.posted) == 1


def test_record_keeps_media_id(env):
    env.posts()
    SO.TD.record(URL, "게시 완료", "note", media_id="M9")
    assert json.loads(SO.TD.TP.STATUS_JSON.read_text(encoding="utf-8"))["deals"][0]["media_id"] == "M9"


def test_old_entries_are_pruned():
    st = {"soldout": {"a": {"created": _iso(24 * 8)}, "b": {"created": _iso()}}}
    SO.prune(st)
    assert list(st["soldout"]) == ["b"]

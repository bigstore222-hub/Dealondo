"""
soldout.py — 스레드에 올린 딜이 품절·종료되면, 운영자가 버튼을 눌러 원글에 "품절" 답글을 단다 (2026-12-28)

  자동: 수집 컨테이너의 deal_watch 가 radar.db 에 확정한 품절을 읽어 텔레그램으로 묻는다(여기선 요청하지 않는다).
  수동: 게시 완료 메시지의 [품절 답글] 버튼 — 품절을 판정할 수 없는 판매처(Nordstrom Rack 등)용.

답글은 버튼을 눌렀을 때만 올라간다. 상태는 threads/inbox.json 의 "soldout" 에 둔다.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

import threads_api as T
import threads_deal as TD
from watch_adapters import AVAILABLE, ENDED, SOLD_OUT, UNKNOWN

KST = TD.KST
WINDOW_H = 72      # 접수 딜이 딜보드(=감시 대상)에 남는 시간 (scheduler.PICK_HOURS)
KEEP_DAYS = 7


def prune(st: dict) -> None:
    cut = dt.datetime.now(KST) - dt.timedelta(days=KEEP_DAYS)
    st["soldout"] = {k: v for k, v in st.get("soldout", {}).items()
                     if dt.datetime.fromisoformat(v["created"]) > cut}


def _key(media_id: str, url: str) -> str:
    return hashlib.sha1(f"{media_id}|{TD.norm(url)}".encode()).hexdigest()[:8]


def _name(st: dict, url: str) -> tuple[str, list]:
    """(답글에 넣을 상품명, 감시 상태를 찾을 URL 들)."""
    pick = (st.get("board_picks") or {}).get(TD.norm(url)) or {}
    d = pick.get("deal")
    if not d:
        try:
            d = TD.find_deal(url)
        except Exception:
            d = None
    d = d or {}
    title = (d.get("title_kr") or d.get("title") or "").strip()
    brand = (d.get("brand") or "").strip()
    if brand and brand.lower() not in title.lower():
        title = f"{brand} {title}".strip()
    if not title:
        parts = [p for p in urlparse(url).path.split("/") if re.search(r"[a-zA-Z]{3}", p)]
        title = max(parts, key=len).replace("-", " ") if parts else urlparse(url).netloc
    return title[:80], [u for u in (url, d.get("url"), d.get("buy_url")) if u]


def register(st: dict, media_id: str, url: str, at: str = "") -> str:
    """게시물 하나의 상품 하나를 등록하고 버튼 id 를 돌려준다. 이미 있으면 그대로."""
    key = _key(media_id, url)
    st.setdefault("soldout", {}).setdefault(key, {
        "media_id": media_id, "url": url, "name": _name(st, url)[0], "status": "offered",
        "created": at or dt.datetime.now(KST).isoformat(timespec="seconds")})
    return key


def buttons(st: dict, media_id: str, urls: list) -> dict:
    keys = [register(st, media_id, u) for u in urls]
    return {"inline_keyboard": [[{"text": "품절 답글" if len(keys) == 1 else f"품절 답글: {st['soldout'][k]['name'][:30]}",
                                  "callback_data": f"so:{k}"}] for k in keys]}


def _ended_urls() -> set:
    """radar.db 에서 품절·종료로 확정된 URL(정규화). DB 가 없거나 못 읽으면 빈 집합."""
    path = os.environ.get("SOLDOUT_DB", "/data/radar.db")   # RADAR_DB 는 접수 쪽 다른 DB 동작을 바꿔서 쓰지 않는다
    if not Path(path).is_file():
        return set()
    try:
        con = sqlite3.connect(path, timeout=5)
        try:
            rows = con.execute("SELECT url FROM deal_watch WHERE status IN (?,?)", (SOLD_OUT, ENDED)).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        print("[품절 확인] DB 읽기 실패:", e)
        return set()
    return {TD.norm(u) for (u,) in rows if u}


def due(st: dict) -> list[tuple[str, str, str]]:
    """아직 묻지 않은 품절 (media_id, url, 게시 시각) 목록."""
    ended = _ended_urls()
    if not ended:
        return []
    try:
        posts = json.loads(TD.TP.STATUS_JSON.read_text(encoding="utf-8")).get("deals", [])
    except Exception:
        return []
    cut = dt.datetime.now(KST) - dt.timedelta(hours=WINDOW_H)
    out = []
    for x in posts:
        mid, url = x.get("media_id"), x.get("url")
        if x.get("result") != "게시 완료" or not mid or not url or dt.datetime.fromisoformat(x["at"]) < cut:
            continue
        if (st.get("soldout", {}).get(_key(mid, url)) or {}).get("status", "offered") != "offered":
            continue
        if any(TD.norm(u) in ended for u in _name(st, url)[1]):
            out.append((mid, url, x["at"]))
    return out


def ask(st: dict, chat: str, tg) -> int:
    """품절로 확인된 게시물을 운영자에게 묻는다. 텔레그램 전송에 성공한 것만 '물어봄'으로 남긴다."""
    n = 0
    for mid, url, at in due(st):
        key = register(st, mid, url, at)
        it = st["soldout"][key]
        kb = {"inline_keyboard": [[{"text": "품절 답글 달기", "callback_data": f"so:{key}"},
                                   {"text": "넘기기", "callback_data": f"sox:{key}"}]]}
        if tg("sendMessage", chat_id=chat, disable_web_page_preview=True, reply_markup=kb,
              text=f"🚫 스레드에 올린 상품이 품절·종료로 확인됐어요.\n{it['name']}\n{url}"):
            it["status"] = "asked"
            n += 1
    return n


def reply_text(name: str, status: str, now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(KST)
    return f"{now:%m/%d %H:%M} 확인: {name} {'판매가 끝났어요' if status == ENDED else '품절됐어요'}."


def _check(url: str) -> str:
    try:
        import deal_watch
        return deal_watch.check(url)["status"]
    except Exception as e:
        print("[품절 확인] 재확인 실패:", repr(e))
        return UNKNOWN


def press(st: dict, act: str, key: str, chat: str, tg, save, dry: bool) -> None:
    """버튼 처리(so: 답글, sox: 넘기기). 결과는 텔레그램 메시지로 알린다."""
    it = st.get("soldout", {}).get(key)
    if not it or it["status"] in ("replied", "posting"):
        tg("sendMessage", chat_id=chat, text="이미 처리했거나 기록이 지워진 버튼이에요.")
        return
    if act == "sox":
        it["status"] = "skipped"
        return
    status = _check(it["url"])
    if status == AVAILABLE:
        tg("sendMessage", chat_id=chat, disable_web_page_preview=True,
           text=f"지금은 구매 가능으로 읽혀서 답글을 달지 않았어요.\n{it['name']}\n{it['url']}")
        return
    text = reply_text(it["name"], status)
    if dry:
        tg("sendMessage", chat_id=chat, text="🧪 (dry-run) 품절 답글\n" + text)
        return
    it["status"] = "posting"
    save(st)                       # 게시 중 중단돼도 같은 답글이 두 번 올라가지 않게 먼저 남긴다
    token = re.sub(r"\s", "", os.environ.get("THREADS_ACCESS_TOKEN") or "")
    uid = re.sub(r"\s", "", os.environ.get("THREADS_USER_ID") or "")
    try:
        T.publish_post(uid, token, text, reply_to=it["media_id"])
    except Exception as e:
        it["status"] = "asked"
        tg("sendMessage", chat_id=chat, text=f"❌ 품절 답글 실패\n{type(e).__name__}: {str(e)[:200]}",
           reply_markup={"inline_keyboard": [[{"text": "다시 시도", "callback_data": f"so:{key}"}]]})
        return
    it["status"] = "replied"
    tg("sendMessage", chat_id=chat, text="✅ 품절 답글을 달았어요\n" + text)

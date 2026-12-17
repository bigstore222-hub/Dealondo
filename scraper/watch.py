"""
watch.py — 목표가 알림(워치리스트) 무료 베타. 텔레그램 봇 명령 + 딜보드 매칭.

  /watch 소니 헤드폰 300000   → 제목·브랜드에 '소니'와 '헤드폰'이 모두 있고 체감가(원)가 300,000 이하인 딜이 보드에 뜨면 알린다
  /watchlist                   → 내 조건 보기      /unwatch 3 → 3번 조건 삭제      /stop → 내 조건·기록 전부 삭제

별도 봇 토큰(WATCH_BOT_TOKEN)을 쓴다. 운영용 tg_inbox 봇과 분리 — 이 봇은 SNS 게시 권한이 없다. 토큰이 없으면 아무것도 안 한다.
NAS 루프가 10분마다 부르는 `scheduler.py --health` 끝에서 maybe_run() 이 돈다(명령 반영은 최대 10분 늦다).
저장하는 것: 대화 id·조건(검색어·상한가)·보낸 기록뿐. /stop 으로 전부 지울 수 있다.
"""
from __future__ import annotations

import html
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEALS_JSON = Path(__file__).resolve().parents[1] / "deals.json"
BASE = "https://bigstore222-hub.github.io/Dealondo/"
MAX_RULES_PER_CHAT = 10
MAX_QUERY_LEN = 60
MAX_ALERTS_PER_RULE = 3             # 한 번에 조건 하나당 보내는 딜 수
REALERT_DROP = 0.05                  # 같은 딜은 마지막 알림가보다 5% 이상 내려가야 다시 알린다

HELP = ("🔔 딜온도 목표가 알림 (무료 베타)\n"
        "/watch 검색어 상한가 — 예) /watch 소니 헤드폰 300000\n"
        "  상한가는 관부가세·배대지비 포함 예상 체감가(원)예요.\n"
        "/watchlist — 내 조건 보기\n/unwatch 번호 — 조건 삭제\n/stop — 내 조건·기록 전부 삭제\n"
        "저장하는 건 대화 ID와 조건뿐이에요. 알림은 최대 10분 늦을 수 있어요.")


def ensure(con) -> None:
    con.executescript("""
    CREATE TABLE IF NOT EXISTS watch_rules (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,
        query TEXT NOT NULL, max_krw INTEGER NOT NULL, created_at TEXT);
    CREATE INDEX IF NOT EXISTS idx_watch_chat ON watch_rules(chat_id);
    CREATE TABLE IF NOT EXISTS watch_sent (rule_id INTEGER, deal_id TEXT, price REAL, sent_at TEXT,
        PRIMARY KEY (rule_id, deal_id));
    CREATE TABLE IF NOT EXISTS watch_state (k TEXT PRIMARY KEY, v TEXT);""")


# ── 명령 ─────────────────────────────────────────────────────────────────────
_WATCH = re.compile(r"^/watch(?:@\w+)?\s+(.+?)\s+([\d,]{4,10})\s*(?:원)?\s*$", re.S)


def reply_for(con, chat: str, text: str) -> str:
    """받은 메시지 한 건을 처리하고 답장 문구를 돌려준다. 명령이 아니면 ''."""
    ensure(con)
    t = (text or "").strip()
    cmd = t.split()[0].split("@")[0].lower() if t.startswith("/") else ""
    if cmd in ("/start", "/help"):
        return HELP
    if cmd == "/watch":
        m = _WATCH.match(t)
        if not m:
            return "형식이 달라요. 예) /watch 소니 헤드폰 300000"
        q, max_krw = re.sub(r"\s+", " ", m.group(1)).strip(), int(m.group(2).replace(",", ""))
        if not q or len(q) > MAX_QUERY_LEN:
            return f"검색어는 1~{MAX_QUERY_LEN}자로 보내 주세요."
        if con.execute("SELECT COUNT(*) FROM watch_rules WHERE chat_id=?", (chat,)).fetchone()[0] >= MAX_RULES_PER_CHAT:
            return f"조건은 최대 {MAX_RULES_PER_CHAT}개예요. /unwatch 번호 로 지워 주세요."
        cur = con.execute("INSERT INTO watch_rules(chat_id, query, max_krw, created_at) VALUES (?,?,?,?)",
                          (chat, q, max_krw, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        con.commit()
        return f"✅ #{cur.lastrowid} '{q}' 체감가 {max_krw:,}원 이하로 내려오면 알려 드려요."
    if cmd == "/watchlist":
        rows = con.execute("SELECT id, query, max_krw FROM watch_rules WHERE chat_id=? ORDER BY id", (chat,)).fetchall()
        return "\n".join(f"#{i} {q} ≤ {m:,}원" for i, q, m in rows) if rows else "등록한 조건이 없어요. /watch 로 추가해 보세요."
    if cmd == "/unwatch":
        arg = t.split()[1].lstrip("#") if len(t.split()) > 1 else ""
        if not arg.isdigit():
            return "예) /unwatch 3"
        n = con.execute("DELETE FROM watch_rules WHERE id=? AND chat_id=?", (int(arg), chat)).rowcount
        con.execute("DELETE FROM watch_sent WHERE rule_id=? AND NOT EXISTS (SELECT 1 FROM watch_rules WHERE id=?)",
                    (int(arg), int(arg)))
        con.commit()
        return "삭제했어요." if n else "그 번호의 조건이 없어요."
    if cmd == "/stop":
        con.execute("DELETE FROM watch_sent WHERE rule_id IN (SELECT id FROM watch_rules WHERE chat_id=?)", (chat,))
        con.execute("DELETE FROM watch_rules WHERE chat_id=?", (chat,))
        con.commit()
        return "내 조건과 기록을 모두 지웠어요. 다시 쓰려면 /watch 로 추가하세요."
    return ""


# ── 매칭 ─────────────────────────────────────────────────────────────────────
def _price(d: dict):
    return d.get("total_krw_max") or d.get("krw_effective")


def matches(query: str, max_krw: int, d: dict) -> bool:
    p = _price(d)
    if not p or p > max_krw or d.get("stock_status") == "out_of_stock":
        return False
    hay = f"{d.get('title_kr') or ''} {d.get('title') or ''} {d.get('brand') or ''}".lower()
    return all(tok in hay for tok in query.lower().split())


def _line(d: dict) -> str:
    link = f"{BASE}deal.html?id={d['id']}" if d.get("id") else d.get("url", "")
    return f"• {html.escape((d.get('title_kr') or d.get('title') or '')[:50])} — {int(_price(d)):,}원\n  {link}"


def run_matches(con, deals: list, send) -> int:
    """조건마다 새로 맞는 딜(또는 알림가보다 5% 이상 내려간 딜)을 보낸다. 보낸 딜 수."""
    ensure(con)
    n, now = 0, datetime.now(timezone.utc).isoformat(timespec="seconds")
    for rid, chat, q, mx in con.execute("SELECT id, chat_id, query, max_krw FROM watch_rules").fetchall():
        hits = []
        for d in deals:
            if not isinstance(d, dict) or not d.get("id") or not matches(q, mx, d):
                continue
            prev = con.execute("SELECT price FROM watch_sent WHERE rule_id=? AND deal_id=?", (rid, d["id"])).fetchone()
            if prev is None or _price(d) <= prev[0] * (1 - REALERT_DROP):
                hits.append(d)
        hits = sorted(hits, key=_price)[:MAX_ALERTS_PER_RULE]
        if not hits:
            continue
        text = f"🔔 '{html.escape(q)}' 체감가 {mx:,}원 이하 딜\n" + "\n".join(_line(d) for d in hits) + f"\n(조건 #{rid} · /unwatch {rid})"
        if send(chat, text) is False:
            continue                                     # 못 보냈으면 기록하지 않아 다음 회차에 다시
        for d in hits:
            con.execute("INSERT OR REPLACE INTO watch_sent(rule_id, deal_id, price, sent_at) VALUES (?,?,?,?)",
                        (rid, d["id"], _price(d), now))
        n += len(hits)
    con.commit()
    return n


# ── 텔레그램 ─────────────────────────────────────────────────────────────────
def _api(token: str, method: str, timeout: int = 20, **params):
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data),
                                timeout=timeout) as r:
        return json.loads(r.read()).get("result")


def maybe_run(con, token: str | None = None, path: Path = DEALS_JSON, api=None) -> dict:
    """명령 처리 → 매칭 알림. 토큰이 없으면 {} (꺼짐)."""
    token = token or os.environ.get("WATCH_BOT_TOKEN", "").strip()
    if not token:
        return {}
    ensure(con)
    api = api or (lambda method, **p: _api(token, method, **p))

    def send(chat, text):
        try:
            api("sendMessage", chat_id=chat, text=text, parse_mode="HTML", disable_web_page_preview="true")
        except Exception as e:
            print(f"[워치] 전송 실패 {str(chat)[-4:]}: {type(e).__name__}")
            return False
        return True

    off = con.execute("SELECT v FROM watch_state WHERE k='offset'").fetchone()
    try:
        updates = api("getUpdates", offset=int(off[0]) if off else 0, timeout=0) or []
    except Exception as e:
        print(f"[워치] 업데이트 읽기 실패: {type(e).__name__}")
        updates = []
    cmds = 0
    for u in updates:
        msg = u.get("message") or {}
        chat = str((msg.get("chat") or {}).get("id") or "")
        if chat and (msg.get("chat") or {}).get("type") == "private":      # 개인 대화만(그룹·채널 명령은 무시)
            r = reply_for(con, chat, msg.get("text") or "")
            if r:
                send(chat, html.escape(r))
                cmds += 1
        con.execute("INSERT OR REPLACE INTO watch_state(k, v) VALUES ('offset', ?)", (str(u["update_id"] + 1),))
    con.commit()
    try:
        deals = json.loads(path.read_text(encoding="utf-8")).get("deals") or []
    except (OSError, ValueError):
        deals = []
    return {"commands": cmds, "alerts": run_matches(con, deals, send)}

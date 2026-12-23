"""
ig_post.py — 인스타그램 '직구 상식' 캐러셀 자동 게시 (월·수·금 1회)

12/24 개편: '딜 5개 모음'·움직이는 표지는 중단. 딜은 릴스(shorts.py)가 맡고, 여기서는 저장해 둘 상식만 올린다.
  - 글감: data/ig_library.json(인스타 전용) + data/info_library.json 의 상시 카드 글
  - 구성: 표지 1장 → 항목마다 1장 → 저장 안내 1장 (1080×1350 JPEG)
  - 순서: 안 올린 것 먼저(묶음을 돌아가며). 다 올리면 가장 오래전에 올린 것부터
  - 금지: 링크·딜보드·프로필 안내(사용자 지시)

시간: 월·수·금 21:00~22:30 KST (tg_inbox.run_scheduled 가 2분마다 확인)
켜기: IG_POSTS=1 + IG_ACCESS_TOKEN + IG_USER_ID (하나라도 없으면 아무것도 안 함)
미리보기: python ig_post.py --preview [--item ID]  → threads/ig/preview/*.jpg (게시하지 않음)
"""
from __future__ import annotations
import argparse, datetime as dt, html, json, os, re, sys
from itertools import zip_longest
from pathlib import Path

import info_posts as IP

ROOT = Path(__file__).resolve().parent.parent
LIBRARY = ROOT / "data" / "ig_library.json"
OUT_DIR = ROOT / "threads" / "ig"
KST = dt.timezone(dt.timedelta(hours=9))
DAYS = (0, 2, 4)                  # 월·수·금
SLOT = (dt.time(21, 0), dt.time(22, 30))
TAGS = "#미국직구 #해외직구 #직구꿀팁 #직구초보 #딜온도"
BANNED = ("http", "딜보드", "프로필")


def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def enabled() -> bool:
    return (os.environ.get("IG_POSTS", "0") == "1" and bool(os.environ.get("IG_ACCESS_TOKEN"))
            and bool(os.environ.get("IG_USER_ID")))


def ig_state(st: dict) -> dict:
    s = st.setdefault("ig", {})
    s.setdefault("days", {})       # "2026-12-28": {"result": "게시"|"실패", "item":…, "id":…, "link":…}
    return s


def due(st: dict, now: dt.datetime | None = None) -> bool:
    now = now or now_kst()
    if not enabled() or now.weekday() not in DAYS or not (SLOT[0] <= now.time() < SLOT[1]):
        return False
    day = ig_state(st)["days"].get(now.date().isoformat())
    return not day or day.get("result") == "실패" and day.get("tries", 0) < 2


# ── 글감 ──────────────────────────────────────────────────────────────────
def _plain(head: str) -> str:
    return re.sub(r"<[^>]+>", "", head.replace("<br>", " "))


def items() -> list[dict]:
    """묶음을 한 개씩 돌아가며 늘어놓은 글감 목록."""
    groups = []
    lib = json.loads(LIBRARY.read_text(encoding="utf-8"))["topics"]
    for n, (topic, rows) in enumerate(lib.items(), 1):
        group = []
        for head, sub, *cells in rows:
            lines = [html.escape(x, quote=False) for x in head.split("/")]
            lines[-1] = f"<em>{lines[-1]}</em>"
            group.append({"id": f"IG{n}-{head.replace('/', ' ')}", "topic": topic, "text": "",
                          "card": {"kicker": f"직구 상식 · {topic}", "head": "<br>".join(lines), "sub": sub,
                                   "rows": [list(p) for p in zip(cells[::2], cells[1::2])]}})
        groups.append(group)
    groups.append([{"id": x["id"], "topic": "직구 상식", "text": x.get("text") or "", "card": x["card"]}
                   for x in IP.load_library()
                   if x.get("evergreen") and x.get("card", {}).get("rows") and not IP.bf_card(x.get("image"))])
    out = [it for row in zip_longest(*groups) for it in row if it]
    return [it for it in out
            if not any(w in it["text"] + json.dumps(it["card"], ensure_ascii=False) for w in BANNED)]


def choose(st: dict, now: dt.datetime | None = None) -> dict | None:
    used = {v["item"]: day for day, v in sorted(ig_state(st)["days"].items())
            if v.get("result") == "게시" and v.get("item")}
    lib = items()
    if not lib:
        return None
    return next((it for it in lib if it["id"] not in used), None) or min(lib, key=lambda it: used[it["id"]])


def slides(it: dict) -> list[dict]:
    c = it["card"]
    rows = c["rows"][:8]                       # 표지·마무리 포함 최대 10장
    out = [{"kicker": c.get("kicker"), "head": c["head"], "sub": c.get("sub"), "note": "옆으로 넘겨 보세요 →"}]
    for i, row in enumerate(rows, 1):
        out.append({"kicker": f"{i} / {len(rows)}", "head": html.escape(row[0], quote=False),
                    "sub": row[1] if len(row) > 1 else "", "note": c.get("note"), "big": True})
    out.append({"kicker": "딜온도", "head": "저장해 두고<br><em>결제 전에</em><br>다시 보기",
                "sub": "필요한 분께 공유해 주세요.", "note": "규정은 바뀔 수 있어요. 결제 전에 한 번 더 확인하세요."})
    return out


def caption(it: dict, now: dt.datetime) -> str:
    if it["text"]:
        body = IP.season_text(it["text"], now)
    else:
        c = it["card"]
        body = "\n".join([f"{_plain(c['head'])} — {c.get('sub', '')}", ""]
                         + [f"{i}. {t}: {s}" for i, (t, s) in enumerate(c["rows"], 1)])
    return f"{body}\n\n저장해 두고, 필요한 분께 공유해 주세요.\n\n{TAGS}"[:2200]


def build(it: dict, now: dt.datetime, out_dir: Path, stem: str) -> list[Path]:
    paths = []
    for i, card in enumerate(slides(it), 1):
        path = out_dir / f"{stem}_{i:02d}.jpg"       # 인스타 API 는 JPEG 만 받는다
        IP.render_card(card, path)
        paths.append(path)
    return paths


# ── 게시 ──────────────────────────────────────────────────────────────────
def run(st: dict, send, dry: bool = False, now: dt.datetime | None = None) -> str | None:
    now = now or now_kst()
    if not due(st, now):
        return None
    import ig_api as IG
    import threads_deal as TD
    days = ig_state(st)["days"]
    key = now.date().isoformat()
    try:
        it = choose(st, now)
        if not it:
            return "인스타: 글감이 없어 건너뜀"
        paths = build(it, now, OUT_DIR / now.strftime("%Y%m"), f"ig{now:%Y%m%d}")
        if dry:
            return f"인스타(시험): {it['id']} 카드 {len(paths)}장 — {paths[0].parent}"
        uid, tok = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
        mid = IG.post_carousel(uid, tok, TD.publish_images(paths), caption(it, now))
        link = IG.permalink(mid, tok)
        days[key] = {"result": "게시", "item": it["id"], "id": mid, "link": link,
                     "at": now.isoformat(timespec="seconds")}
        send(f"📸 인스타 상식 캐러셀 게시 완료 ({len(paths)}장)\n{link}")
        return f"인스타: 게시 {mid}"
    except Exception as e:
        days[key] = {"result": "실패", "why": str(e)[:300], "tries": days.get(key, {}).get("tries", 0) + 1}
        send(f"⚠️ 인스타 게시 실패: {str(e)[:300]}")
        return f"인스타: 실패 {e!r}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true", help="카드만 만들어 본다(게시 안 함)")
    ap.add_argument("--item", help="글감 ID 일부(미리보기용)")
    a = ap.parse_args()
    if not a.preview:
        ap.print_help()
        return 0
    now = now_kst()
    it = next((x for x in items() if a.item in x["id"]), None) if a.item else choose({}, now)
    if not it:
        print("글감을 찾지 못했어요.")
        return 1
    print("\n".join(str(p) for p in build(it, now, OUT_DIR / "preview", "preview")))
    print("\n--- 캡션 ---\n" + caption(it, now))
    return 0


if __name__ == "__main__":
    sys.exit(main())

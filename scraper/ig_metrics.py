"""
ig_metrics.py — 인스타 '오늘의 직구 판정' 성과 기록 + 토큰 만료 대비 (2026-12-01)

기록 파일: threads/ig_metrics.json
  posts[media_id] = {at, link, deals, last:{age_h, reach, saved, shares, likes, comments, total_interactions},
                     v24(올린 지 22시간 이후 첫 측정값)}
  followers = [{d: 날짜, n: 팔로워 수}]  — 하루 하나
  token     = {checked: 날짜, ok, expires_at(유닉스초, 0=만료 없음), warned: [보낸 경고 키]}

실행: tg_inbox.run_scheduled 가 3시간마다 collect(), 하루 한 번 check_token().
     스레드 일일·주간 리포트 끝에 daily_lines()/weekly_lines() 를 덧붙인다.
조건: IG_ACCESS_TOKEN·IG_USER_ID 가 있을 때만 (IG_POSTS 와 무관 — 게시를 꺼도 성과는 잰다)

토큰 만료 대비
  - Unified Login 토큰은 만료 기간이 대시보드 설정에 따라 다르다 → debug_token 으로 만료 시각을 읽는다.
  - 만료 10일·3일·1일 전에 텔레그램으로 한 번씩 알림. 이미 무효(오류 190 등)면 하루 한 번 알림.
  - debug_token 이 안 되면 저장소 변수 IG_TOKEN_EXPIRES=YYYY-MM-DD 를 대신 쓴다(발급 화면에 보이는 날짜).
"""
from __future__ import annotations
import datetime as dt, json, os, statistics, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "threads" / "ig_metrics.json"
KST = dt.timezone(dt.timedelta(hours=9))
EVERY_H = float(os.environ.get("IG_METRICS_EVERY_H", "3"))
WARN_DAYS = (10, 3, 1)
FIELDS = ("views", "reach", "saved", "shares", "likes", "comments", "total_interactions")
FIX_HINT = "재발급: 인스타설정.md 2단계(앱 dealondo2 → API setup with Unified login → 토큰 생성) → GitHub Secrets 의 IG_ACCESS_TOKEN 교체"


def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def creds() -> tuple[str, str]:
    return (os.environ.get("IG_ACCESS_TOKEN") or "").strip(), (os.environ.get("IG_USER_ID") or "").strip()


def on() -> bool:
    t, u = creds()
    return bool(t and u)


def load() -> dict:
    try:
        m = json.loads(FILE.read_text(encoding="utf-8"))
    except Exception:
        m = {}
    m.setdefault("posts", {})
    m.setdefault("followers", [])
    m.setdefault("token", {})
    return m


def save(m: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")


def _ts(s: str) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(s)
        return t if t.tzinfo else t.replace(tzinfo=KST)
    except Exception:
        return None


def due(m: dict | None = None, now: dt.datetime | None = None) -> bool:
    if not on():
        return False
    t = _ts((m or load()).get("at", ""))
    return not t or ((now or now_kst()) - t).total_seconds() >= EVERY_H * 3600


# ── 성과 수집 ─────────────────────────────────────────────────────────────
def collect(st: dict) -> str:
    """계정의 최근 게시물(릴스·캐러셀)을 잰다. 릴스는 shorts.py 가 올려 st 에 없으므로 계정에서 직접 읽는다."""
    import ig_api as IG
    token, uid = creds()
    m, now = load(), now_kst()
    m["at"] = now.isoformat(timespec="seconds")
    err, n = "", 0
    try:
        media = IG.recent_media(uid, token)
    except IG.IGError as e:
        media, err = [], str(e)[:200]
    for v in media:
        at = _ts(v.get("timestamp", ""))
        if not at:
            continue
        at = at.astimezone(KST)
        age = (now - at).total_seconds() / 3600
        rec = m["posts"].setdefault(v["id"], {"at": at.isoformat(timespec="seconds"), "link": v.get("permalink", "")})
        rec["kind"] = "릴스" if v.get("media_product_type") == "REELS" else "캐러셀"
        if age > 24 * 8 and rec.get("last"):
            continue                                  # 8일 넘은 게시물은 그만 잰다
        try:
            ins = IG.media_insights(v["id"], token)
        except IG.IGError as e:
            err = str(e)[:200]
            continue
        snap = {"age_h": round(age, 1), **{k: int(ins.get(k) or 0) for k in FIELDS}}
        rec["last"] = snap
        if not rec.get("v24") and age >= 22:
            rec["v24"] = snap
        n += 1
    f = None
    try:
        f = int(IG.account_info(uid, token).get("followers_count"))
        d = now.strftime("%Y-%m-%d")
        if m["followers"] and m["followers"][-1]["d"] == d:
            m["followers"][-1]["n"] = f
        else:
            m["followers"].append({"d": d, "n": f})
    except Exception as e:
        err = err or str(e)[:200]
    m["error"] = err
    save(m)
    msg = f"[인스타 성과] 게시물 {n}개 측정 · 팔로워 {f if f is not None else '?'}" + (f" · 오류 {err}" if err else "")
    print(msg)
    return msg


# ── 토큰 만료 대비 ────────────────────────────────────────────────────────
def check_token(send, now: dt.datetime | None = None) -> str | None:
    """하루 한 번. 무효면 매일, 만료 임박이면 10·3·1일 전에 한 번씩 텔레그램 알림."""
    if not on():
        return None
    import ig_api as IG
    now = now or now_kst()
    today = now.strftime("%Y-%m-%d")
    m = load()
    tk = m["token"]
    if tk.get("checked") == today:
        return None
    token, uid = creds()
    tk["checked"] = today
    warned = set(tk.get("warned") or [])
    out = None
    try:
        IG.account_info(uid, token)                   # 실제로 쓸 수 있는지
        tk["ok"] = True
        info = IG.token_info(token)
        exp = info.get("expires_at")
        if exp is None and os.environ.get("IG_TOKEN_EXPIRES"):
            try:
                exp = int(dt.datetime.fromisoformat(os.environ["IG_TOKEN_EXPIRES"]).replace(tzinfo=KST).timestamp())
            except ValueError:
                exp = None
        if exp is not None:
            tk["expires_at"] = int(exp)
        if exp:                                       # 0 이면 만료 없음
            left = (dt.datetime.fromtimestamp(int(exp), KST) - now).total_seconds() / 86400
            for d in WARN_DAYS:
                key = f"D-{d}:{exp}"
                if left <= d and key not in warned:
                    send(f"⏰ 인스타 토큰이 약 {max(left, 0):.0f}일 뒤 "
                         f"({dt.datetime.fromtimestamp(int(exp), KST):%m/%d}) 만료돼요.\n{FIX_HINT}")
                    warned.add(key)
                    out = f"만료 {left:.1f}일 전 알림"
                    break
    except IG.IGError as e:
        tk["ok"] = False
        tk["error"] = str(e)[:200]
        send(f"⚠️ 인스타 토큰을 쓸 수 없어요(만료·권한 해제 가능성). 오늘 인스타 게시·성과 수집이 멈춰요.\n"
             f"오류: {str(e)[:200]}\n{FIX_HINT}")
        out = "토큰 무효 알림"
    tk["warned"] = sorted(warned)[-12:]
    save(m)
    return out


# ── 리포트 문구 ───────────────────────────────────────────────────────────
def _val(r: dict, k: str) -> int:
    return int(((r.get("v24") or r.get("last")) or {}).get(k) or 0)


def _rows(m: dict, a: dt.datetime, b: dt.datetime) -> list[tuple[str, dict, dt.datetime]]:
    out = []
    for mid, r in m["posts"].items():
        at = _ts(r.get("at", ""))
        if at and a <= at < b and r.get("last"):
            out.append((mid, r, at))
    return sorted(out, key=lambda x: x[2])


def _fol_line(m: dict, a: str | None = None) -> str:
    f = m["followers"]
    if not f:
        return ""
    cur = f[-1]
    base = next((x for x in f if a and x["d"] >= a), None) if a else \
        next((x for x in reversed(f[:-1]) if x["d"] < cur["d"]), None)
    return f"팔로워 {cur['n']}" + (f" ({cur['n'] - base['n']:+d})" if base and base is not cur else "")


def _status_line(m: dict) -> str:
    tk = m.get("token") or {}
    if tk.get("ok") is False:
        return "⚠️ 토큰 사용 불가 — " + FIX_HINT
    exp = tk.get("expires_at")
    if exp:
        return f"토큰 만료 예정 {dt.datetime.fromtimestamp(int(exp), KST):%Y-%m-%d}"
    if exp == 0:
        return "토큰 만료 없음"
    return ""


def daily_lines(now: dt.datetime | None = None) -> list[str]:
    if not on():
        return []
    now = now or now_kst()
    m = load()
    today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    L = ["", "📸 인스타"]
    rows = _rows(m, today0 - dt.timedelta(days=2), today0)
    if not rows:
        L.append("최근 이틀 게시물 성과가 아직 없어요.")
    for mid, r, at in rows[-4:]:
        s = r.get("v24") or r["last"]
        reach = s.get("reach") or 0
        ss = (s.get("saved") or 0) + (s.get("shares") or 0)
        L.append(f"{at:%m/%d} {r.get('kind', '캐러셀')}: 조회 {s.get('views', 0)} · 도달 {reach} · 저장 {s.get('saved', 0)} · 공유 {s.get('shares', 0)} · "
                 f"좋아요 {s.get('likes', 0)}" + (f" · 저장+공유율 {ss / reach * 100:.1f}%" if reach else "")
                 + ("" if r.get("v24") else " (24시간 전)"))
    for x in (_fol_line(m), _status_line(m), f"⚠️ 마지막 측정 오류: {m['error'][:120]}" if m.get("error") else ""):
        if x:
            L.append(x)
    return L


def weekly_lines(now: dt.datetime | None = None, days: int = 7) -> list[str]:
    if not on():
        return []
    now = now or now_kst()
    m = load()
    end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - dt.timedelta(days=days)
    rows = _rows(m, start, end)
    L = ["", f"📸 인스타 주간 ({start:%m/%d}~{end - dt.timedelta(days=1):%m/%d})"]
    if not rows:
        return L + ["이번 주 측정된 게시물이 없어요."]
    reach = [_val(r, "reach") for _, r, _ in rows]
    tot = {k: sum(_val(r, k) for _, r, _ in rows) for k in ("saved", "shares", "likes", "comments")}
    L.append(f"게시물 {len(rows)}개 · 도달 합계 {sum(reach):,} · 중간값 {statistics.median(reach):g}")
    rate = (tot["saved"] + tot["shares"]) / sum(reach) * 100 if sum(reach) else 0
    L.append(f"저장 {tot['saved']} · 공유 {tot['shares']} · 좋아요 {tot['likes']} · 댓글 {tot['comments']}"
             f" · 저장+공유율 {rate:.1f}%")
    for kind in ("릴스", "캐러셀"):
        xs = [_val(r, "reach") for _, r, _ in rows if r.get("kind", "캐러셀") == kind]
        if xs:
            L.append(f"{kind} {len(xs)}개 · 도달 중간값 {statistics.median(xs):g}")
    best = max(rows, key=lambda x: _val(x[1], "reach"))
    L.append(f"최고 도달 {best[2]:%m/%d} {_val(best[1], 'reach')} — {best[1].get('link', '')}")
    L.append(_fol_line(m, start.strftime("%Y-%m-%d")) or "")
    L.append("4주 판단 기준: 릴스 도달 중간값 100↑ 또는 팔로워 20↑ 이면 계속")
    st = _status_line(m)
    if st:
        L.append(st)
    return L[:1] + [x for x in L[1:] if x]


def push() -> None:
    if not (os.environ.get("GITHUB_ACTIONS") or os.environ.get("DEALONDO_NAS") == "1"):
        return
    subprocess.run(["bash", str(ROOT / ".github/scripts/push_files.sh"),
                    f"인스타 성과 기록 {now_kst():%m-%d %H:%M}", FILE.relative_to(ROOT).as_posix()],
                   cwd=ROOT, check=False)

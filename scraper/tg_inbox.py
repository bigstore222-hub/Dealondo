"""
tg_inbox.py — 텔레그램으로 상품 링크를 보내면 스레드 글을 써서 미리보기를 보내고,
               [✅ 스레드에 올리기]를 누르면 바로 @deal_ondo 에 게시한다.

사용법 (딜온도 텔레그램 봇과의 대화창에서)
  · 상품 페이지 주소를 보낸다                      → 글·카드 미리보기가 온다
  · 딜온도 알림 메시지를 전달(forward)하거나,
    알림에 답장으로 아무 말이나 보낸다             → 그 알림의 상품으로 미리보기
  · 미리보기에서 ✅ 누르면 게시, ❌ 누르면 취소
  · 미리보기 글에 답장으로
      "19.99 495"   → 판매가·정가를 고쳐서 다시 미리보기
      그 밖의 글     → 그 글을 본문으로 바꿔서 다시 미리보기

가격을 읽는 순서
  1) 딜온도 딜보드(deals.json)에 잡힌 상품 → 한국 도착가·국내 최저가까지 그대로
  2) 보낸 메시지(전달한 알림)에 적힌 가격 "$19.99 $495"
  3) 상품 페이지(Shopify 공개 JSON, 페이지 속 구조화 데이터)
  셋 다 안 되면 "가격을 답장으로 알려주세요"라고 묻는다(그 답장 한 줄로 미리보기가 온다).

실행
  python tg_inbox.py --peek               새 메시지가 있는지만 확인 (GitHub 출력 has_work)
  python tg_inbox.py --serve --minutes 9  메시지 처리. 승인 대기 중이면 그동안 계속 기다린다
  python tg_inbox.py --serve --dry-run    스레드에 올리지 않고 미리보기까지만

보안: TELEGRAM_CHAT_ID(딜온도 알림을 받는 본인 대화) 또는 TELEGRAM_OWNER_ID 에서 온 것만 처리한다.
"""
from __future__ import annotations
import argparse, datetime as dt, hashlib, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request, uuid
from pathlib import Path

import threads_api as T
import threads_post as TP
import soldout as SO
import threads_deal as TD
import product_page as PP

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "threads" / "inbox.json"
KST = dt.timezone(dt.timedelta(hours=9))
DRAFT_TTL_H = 48
IDLE_SEC = 75            # 승인 대기 중인 미리보기가 없으면 이만큼 조용할 때 종료

TOKEN = re.sub(r"\s", "", os.environ.get("TELEGRAM_BOT_TOKEN") or "")
ALLOWED = {re.sub(r"\s", "", os.environ.get(k) or "") for k in ("TELEGRAM_CHAT_ID", "TELEGRAM_OWNER_ID")} - {""}
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
PRICE_RE = re.compile(r"\$\s?([\d,]+(?:\.\d{1,2})?)")
YEN_RE = re.compile(r"[¥￥]\s?([\d,]+)|([\d,]+)\s?(?:엔|円)(?![가-힣])")
NUMS_ONLY = re.compile(r"^\s*\$?\s*([\d,]+(?:\.\d{1,2})?)\s*(?:[/→>\-~ ,]+\s*\$?\s*([\d,]+(?:\.\d{1,2})?))?\s*$")
HELP = ("딜온도 스레드 접수함이에요.\n\n"
        "· 상품 페이지 주소를 보내면 글을 써서 스레드에 바로 올려요(승인 없이).\n"
        "· 딜온도 알림을 전달하거나, 알림에 답장으로 아무 말이나 보내도 돼요.\n"
        "· 24시간 안에 이미 올린 상품은 다시 올리지 않아요.\n"
        "· 가격을 못 읽었거나 품질 경고가 있으면 미리보기로 물어봐요(✅ 게시 / ❌ 취소).\n"
        "· 미리보기에 답장으로 \"19.99 495\" → 판매가·정가 수정, 다른 글 → 본문 교체.")


# ── 텔레그램 ────────────────────────────────────────────────────────────────
class TgError(RuntimeError):
    pass


def tg(method: str, timeout: int = 20, **params):
    body = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{method}", body,
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            j = json.loads(r.read())
    except urllib.error.HTTPError as e:
        j = json.loads(e.read() or b"{}")
    if not j.get("ok"):
        raise TgError(f"{method}: {j.get('error_code')} {j.get('description')}")
    return j["result"]


def tg_safe(method: str, **params):
    try:
        return tg(method, **params)
    except Exception as e:
        print("  [텔레그램]", e)
        return None


def send_photo(chat: str, path: Path, caption: str = "", reply_to: int | None = None):
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in (("chat_id", chat), ("caption", caption), ("reply_to_message_id", reply_to)):
        if v not in (None, ""):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="{path.name}"\r\n'
                 f'Content-Type: image/png\r\n\r\n'.encode() + path.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/sendPhoto", b"".join(parts),
                                 {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["result"]


def _get_updates(offset: int | None, wait: int) -> list:
    body = {"timeout": wait, "allowed_updates": ["message", "callback_query"]}
    if offset is not None:
        body["offset"] = offset
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/getUpdates", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=wait + 20) as r:
            j = json.loads(r.read())
    except urllib.error.HTTPError as e:
        j = json.loads(e.read() or b"{}")
    if not j.get("ok"):
        # 409 = 웹훅이 걸려 있거나 다른 곳에서 동시에 받는 중
        raise TgError(f"getUpdates: {j.get('error_code')} {j.get('description')}")
    return j["result"]


def chat_of(u: dict) -> str:
    if "callback_query" in u:
        return str(((u["callback_query"].get("message") or {}).get("chat") or {}).get("id", ""))
    return str(((u.get("message") or {}).get("chat") or {}).get("id", ""))


# ── 상태 파일 (threads/inbox.json — 워크플로가 커밋해 다음 실행으로 넘긴다) ────────────
def load_state() -> dict:
    try:
        st = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    st.setdefault("drafts", {})
    st.setdefault("done_updates", [])
    cut = dt.datetime.now(KST) - dt.timedelta(hours=DRAFT_TTL_H)
    st["drafts"] = {k: v for k, v in st["drafts"].items() if dt.datetime.fromisoformat(v["created"]) > cut}
    st["done_updates"] = st["done_updates"][-200:]
    SO.prune(st)
    return st


BOARD_PICK_KEEP_H = 24 * 7


def _sync_board_picks(st: dict) -> None:
    """접수한 딜을 딜보드용으로 따로 남긴다(2026-12-01).
    drafts 는 48시간 뒤 지워지므로, 딜보드(scheduler.write_board)가 읽을 board_picks 에 7일 보관한다.
    ❌ 로 취소한 딜은 뺀다."""
    bp = st.setdefault("board_picks", {})
    for v in st.get("drafts", {}).values():
        dl = v.get("deal")
        if not isinstance(dl, dict) or not dl.get("url"):
            continue
        key = TD.norm(v.get("url") or dl["url"])
        if v.get("status") == "canceled":
            bp.pop(key, None)
            continue
        prev = bp.get(key)
        bp[key] = {"created": (prev or {}).get("created") or v.get("created"), "url": v.get("url"), "deal": dl}
    cut = dt.datetime.now(KST) - dt.timedelta(hours=BOARD_PICK_KEEP_H)
    for k in [k for k, v in bp.items() if dt.datetime.fromisoformat(v["created"]) <= cut]:
        bp.pop(k, None)


def save_state(st: dict) -> None:
    try:
        _sync_board_picks(st)
    except Exception as e:
        print(f"[딜보드 픽] 기록 오류: {type(e).__name__}: {e}")
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


# ── 메시지에서 상품 정보 뽑기 ──────────────────────────────────────────────────
def _u16(text: str, off: int, ln: int) -> str:
    b = text.encode("utf-16-le")
    return b[off * 2:(off + ln) * 2].decode("utf-16-le", "ignore")


def urls_in(msg: dict) -> list[str]:
    text = msg.get("text") or msg.get("caption") or ""
    out = []
    for e in (msg.get("entities") or msg.get("caption_entities") or []):
        if e.get("type") == "text_link" and e.get("url"):
            out.append(e["url"])
        elif e.get("type") == "url":
            out.append(_u16(text, e["offset"], e["length"]))
    out += URL_RE.findall(text)
    seen, res = set(), []
    for u in out:
        u = u.rstrip(".,")
        if not u.lower().startswith("http"):
            u = "https://" + u
        if u not in seen and "t.me/" not in u and "threads.com" not in u:
            p = urllib.parse.urlparse(u)
            if p.path.strip("/") == "" and not p.query:      # 알림 머리줄의 'nordstromrack.com' 같은 몰 주소는 상품이 아님
                continue
            seen.add(u); res.append(u)
    return res


def parse_alert(msg: dict) -> dict:
    """딜온도 알림(또는 아무 메시지)에 적힌 상품명·가격을 읽는다."""
    text = msg.get("text") or msg.get("caption") or ""
    out: dict = {}
    at = (msg.get("forward_origin") or {}).get("date") or msg.get("forward_date") or msg.get("date")
    if at:
        out["at"] = at
    money_ln = next((ln for ln in text.splitlines() if ln.strip().startswith("💰")), "")   # 딜온도 알림의 가격줄 우선
    nums = [PP._num(x) for x in PRICE_RE.findall(money_ln or text)]
    nums = [x for x in nums if x]
    if not nums:
        # 일본 딜 알림·메시지(12/04): '💰 ¥6,282 ¥8,000' / '6282엔' 형식
        nums = [PP._num(a or b) for a, b in YEN_RE.findall(money_ln or text)]
        nums = [x for x in nums if x]
    if nums:
        out["price_current"] = nums[0]
        if len(nums) > 1 and nums[1] > nums[0]:
            out["price_list"] = nums[1]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()] if nums else []   # 가격이 적힌 알림일 때만
    tag_line = re.compile(r"^\s*(💰|🎟|❄|🎁|📉|⏰|⚡|🏠|📊)|프론트페이지|Hot Deals \d|레딧 과거")
    pick_ = ""
    for ln in lines:
        if URL_RE.search(ln) or "점" in ln and "·" in ln or "보러가기" in ln or tag_line.search(ln):
            continue                     # 머리줄(점수)·가격줄·태그줄(🏠 프론트페이지 등)은 상품명이 아니다
        t = re.sub(r"^[⭐🔷⚠️\s]+", "", ln).strip()
        if "$" in t:                     # 슬릭딜 제목처럼 가격이 섞인 상품명 → 가격만 걷어내고 쓴다
            t = re.sub(r"\$\s?[\d,]+(?:\.\d{1,2})?\+?", "", t)
            t = re.sub(r"\s{2,}", " ", re.sub(r"\s+(for|at|w/|with|\+)\s*$", "", t)).strip(" -–·,:")
            if len(t) >= 6 and not pick_:
                pick_ = t
            continue
        if len(t) >= 6:
            out["title"] = t
            break
    if "title" not in out and pick_:
        out["title"] = pick_
    for e in (msg.get("entities") or []):
        if e.get("type") == "bold":
            b = _u16(text, e["offset"], e["length"]).strip()
            if out.get("title", "").startswith(b) and not re.search(r"HOT|FLASH|STEADY|\$|%", b):
                out["brand"] = b
                break
    return out


def split_brand(title: str) -> tuple[str, str]:
    import brands
    brand, rest = brands.lead_brand(title)
    # 별칭만 잘라내면 'Lauren Mens …' 처럼 브랜드 조각이 남는다 → 남은 조각까지 걷어낸다(12/04)
    return (brand, brands.clean_title(rest, brand)) if brand else ("", title)


# ── 초안 만들기 ───────────────────────────────────────────────────────────────
def build_deal(url: str, hint: dict) -> tuple[dict | None, list[str], dt.datetime]:
    """딜 dict(threads_deal 형식), 주의 문구 목록, 확인 시각"""
    notes: list[str] = []
    now = dt.datetime.now(KST)
    d = TD.find_deal(url)
    if d:
        d = dict(d)
        seen = dt.datetime.fromisoformat(d.get("last_seen") or d.get("detected_at")).astimezone(KST)
        live = PP.read(url) if not hint.get("typed") else {}
        if live.get("price_current"):
            if abs(live["price_current"] - d["price_current"]) > 0.01:
                notes.append(f"가격이 바뀌었어요: {TD.money(d['price_current'])} → {TD.money(live['price_current'])} (상품 페이지 기준)")
                d["price_current"] = live["price_current"]
                if live.get("price_list"):
                    d["price_list"] = live["price_list"]
                _recalc(d)
            seen = now
        else:
            age = (now - seen).total_seconds() / 3600
            if age > TD.MAX_AGE_H:
                notes.append(f"딜보드에서 마지막으로 확인된 지 {age:.0f}시간 지났어요. 품절·가격 변동 여부를 확인하세요.")
        if hint.get("typed"):
            d["price_current"] = hint["price_current"]
            d["price_list"] = hint.get("price_list") or d.get("price_list")
            _recalc(d)
            seen = now
            notes.append("직접 알려주신 가격으로 썼어요.")
        return d, notes, seen

    page = {} if hint.get("price_current") and hint.get("title") else PP.read(url)
    # 12/04: 알림 메시지에 가격·상품명이 다 있으면 상품 페이지를 아예 안 열어서 사진이 늘 비었다
    #        (메이시스·노드스트롬랙 픽 16건이 사진 없이 딜보드에 올라감) → 사진만 따로 읽어 온다.
    #        가격·상품명은 알림 값을 그대로 쓴다. 자동 접속을 막는 사이트는 막힌 그대로 둔다.
    if not page and not hint.get("image"):
        try:
            pg = PP.read(url)
            for k in ("image", "gender"):
                if pg.get(k) and not hint.get(k):
                    hint[k] = pg[k]
        except Exception as e:
            print(f"[접수] 사진 읽기 실패 {type(e).__name__}: {e}")
    title = hint.get("title") or page.get("title") or ""
    brand = hint.get("brand") or page.get("brand") or ""
    if title and not brand:
        brand, rest = split_brand(title)
        if brand:
            title = rest
    elif brand and title.lower().startswith(brand.lower()):
        title = title[len(brand):].lstrip(" -·,").strip()
    price = hint.get("price_current") or page.get("price_current")
    if not price or not title:
        # 가격만 물어보면 되도록, 읽어낸 상품명·사진은 남겨 둔다(답장이 오면 다시 열지 않는다)
        if title:
            hint["title"] = f"{brand} {title}".strip()
        for k in ("image", "gender"):
            if page.get(k):
                hint[k] = page[k]
        if page.get("blocked"):
            msg = "이 사이트는 자동 접속을 막아서 가격을 읽을 수 없어요."
        else:
            msg = page.get("error") or "상품명·가격을 찾지 못했어요"
        return None, [msg], now
    if (page.get("currency") or "USD").upper() not in ("USD", "JPY") and not hint.get("price_current"):
        notes.append(f"통화가 {page.get('currency')}예요. 가격을 확인하세요.")
    if page.get("in_stock") is False:
        notes.append("상품 페이지에 품절로 나와요.")
    if hint.get("typed"):
        notes.append("직접 알려주신 가격으로 썼어요.")
    elif hint.get("price_current") and not page:
        notes.append("알림 메시지에 적힌 가격으로 썼어요. 지금 가격인지 확인하세요.")
        if hint.get("at"):
            now = dt.datetime.fromtimestamp(hint["at"], KST)
    if not (hint.get("price_list") or page.get("price_list")):
        notes.append("정가를 찾지 못해 할인율이 빠졌어요. 답장으로 \"판매가 정가\"를 보내면 넣어드려요.")
    dom = PP.domain(url)
    import affiliate
    if affiliate.is_short(url):
        notes.append("짧은 링크를 풀지 못했어요. 남의 수익링크일 수 있으니 상품 페이지 주소를 다시 보내주세요.")
    key = re.sub(r"[^a-z0-9]", "", (brand or "").lower())
    store = TD.STORES.get(dom) or (brand if key and key in dom.replace(".", "") else dom.split(".")[0].capitalize())
    import jp
    if jp.jp_domain(url):
        store = jp.store_kr(url)
    d = {"url": url, "source": dom, "store_name": store, "title": title, "brand": brand,
         "category": PP.category_of(f"{brand} {title}"),
         "price_current": price, "price_list": hint.get("price_list") or page.get("price_list"),
         "image": page.get("image") or hint.get("image"), "gender": page.get("gender") or hint.get("gender")}
    if jp.jp_domain(url):
        # 상품 페이지·직접 입력 가격은 일본 표시가(소비세 포함) → 직배송 계산 때 ÷1.1
        d.update(country="JP", currency="JPY", signals={"country": "JP", "jp_tax_included": True})
    try:
        import affiliate
        d["buy_url"] = affiliate.wrap(url, dom)
    except Exception:
        d["buy_url"] = url
    _recalc(d)
    return d, notes, now


def _recalc(d: dict) -> None:
    import pricing
    p, w = d.get("price_current"), d.get("price_list")
    for k in ("total_krw_min", "total_krw_max", "cost_basis"):   # 가격이 바뀌면 예전 도착 총액은 틀린 값
        d.pop(k, None)
    d["discount_pct"] = round((1 - p / w) * 100) if p and w and w > p else None
    if TD.country(d) == "JP":
        # 일본 딜(12/04): 엔 가격 → 한국 도착가(소비세 제외·직배송비·$150 면세). 
        import jp
        d["country"], d["currency"] = "JP", "JPY"
        sig = d.get("signals") if isinstance(d.get("signals"), dict) else {}
        if p:
            try:
                d["krw_effective"] = jp.landed(p, d.get("url") or "", tax_included=bool(sig.get("jp_tax_included", True)),
                                               category=d.get("category") or "etc")["krw"]
            except Exception:
                pass
        return
    try:
        d["krw_effective"] = pricing.landed_cost_krw(p, d.get("category") or "etc")
    except Exception:
        pass


def preview_text(dr: dict) -> str:
    d = dr["deal"]
    parts = ["📝 스레드 미리보기", "", dr["text"], "", "── 첫 답글 ──", dr["reply"]]
    warn = list(dr.get("notes") or [])
    kr, krw = d.get("kr_lowest_price"), d.get("total_krw_max") or d.get("krw_effective")
    if kr and krw and kr <= krw:
        warn.append(f"국내 최저가(₩{int(kr):,})가 직구 예상가(₩{int(krw):,})보다 싸요. 올릴지 다시 생각해보세요.")
    if warn:
        parts += ["", *("⚠️ " + w for w in warn)]
    tag = TD.topic_tag()
    if dr.get("angle"):
        parts += ["", f"소개 방식: {ANGLE_KR.get(dr['angle'], dr['angle'])}"
                  + (f" · 문형: {dr['hook']}" if dr.get("hook") else "")]
    parts += ["", (f"주제 태그 #{tag} · " if tag else "") + f"본문 {len(dr['text'])}/500자 · 답장으로 \"19.99 495\" → 가격 수정, 다른 글 → 본문 교체",
              "✅ 를 누르면 바로 올려요." if GAP_H <= 0 and DAY_MAX <= 0 and not QUIET else
              (f"✅ 를 누르면 바로 올려요. 오늘 딜 글이 {DAY_MAX}개를 넘으면 한 번 더 물어봐요."
               if GAP_H <= 0 and not QUIET else
               "✅ 를 누르면 바로 올려요. 단, 딜 글 간격·하루 상한 안이면 순서를 기다렸다 올라가요.")]
    return "\n".join(parts)[:4000]


# 말투 이름(deal_writer.VOICES)은 그대로 보여준다. 아래는 그 밖의 글 종류.
ANGLE_KR = {"roundup": "모아보기", "jp": "일본직구"}


# 딜 글 간격·하루 상한·쉬는 시간 — 11/6 새벽 20분 동안 같은 형식 6개가 올라가 노출이 0에 가까웠다
# 사용자 결정(11/6): 간격·상한·쉬는 시간 없이 ✅ 누르면 바로 올린다(핫딜은 속도가 생명).
# 다시 켜고 싶으면 환경변수로: THREADS_DEAL_GAP_H=2, THREADS_DEAL_DAY_MAX=3, THREADS_DEAL_QUIET=1-8
# 11/25 사용자 결정: 하루 상한 5개(threads_deal.DAY_MAX). 넘으면 올리지 않고 '⚡ 한도 넘겨서 올리기' 버튼으로 묻는다.
GAP_H = float(os.environ.get("THREADS_DEAL_GAP_H", "0"))
DAY_MAX = TD.DAY_MAX                                                 # 0 = 상한 없음
_q = (os.environ.get("THREADS_DEAL_QUIET") or "").split("-")
QUIET = (int(_q[0]), int(_q[1])) if len(_q) == 2 and all(x.strip().isdigit() for x in _q) else None


# 사용자 결정(11/18): 텔레그램으로 보낸 링크는 승인 없이 바로 게시. (추천 딜은 봇이 고른 것이라 ✅ 승인 유지)
# 끄려면 THREADS_AUTO_POST=0
AUTO_POST = (os.environ.get("THREADS_AUTO_POST") or "1").strip() not in ("0", "off", "false")
DUP_HOURS = float(os.environ.get("THREADS_DUP_HOURS", "24"))
DRY = {"v": False}


def recent_dup(*urls: str) -> dict | None:
    """같은 상품을 DUP_HOURS 안에 이미 올렸으면 그 기록을 돌려준다."""
    keys = {TD.norm(u) for u in urls if u}
    keys.discard("")
    cut = dt.datetime.now(KST) - dt.timedelta(hours=DUP_HOURS)
    for x in TD.recent_posts(50):
        try:
            at = dt.datetime.fromisoformat(x["at"])
        except Exception:
            continue
        if at >= cut and TD.norm(x.get("url", "")) in keys:
            return x
    return None


def _posted_times() -> list[tuple[dt.datetime, str]]:
    out = []
    for x in TD.recent_posts(50):
        try:
            out.append((dt.datetime.fromisoformat(x["at"]), x.get("link") or x.get("url")))
        except Exception:
            pass
    return out


def next_slot(now: dt.datetime | None = None) -> dt.datetime:
    """지금 올려도 되면 now, 아니면 올려도 되는 가장 빠른 시각."""
    now = now or dt.datetime.now(KST)
    posts = _posted_times()
    t = now
    if posts:
        t = max(t, max(p[0] for p in posts) + dt.timedelta(hours=GAP_H))
    if GAP_H <= 0 and DAY_MAX <= 0 and not QUIET:
        return now                                   # 제한 없음 → 바로
    if GAP_H <= 0:
        t = now
    wake = QUIET[1] if QUIET else 0
    for _ in range(10):
        if QUIET and QUIET[0] <= t.hour < QUIET[1]:
            t = t.replace(hour=QUIET[1], minute=0, second=0, microsecond=0)
        same_day = {link for at, link in posts if at.astimezone(KST).date() == t.date()}
        if DAY_MAX <= 0 or len(same_day) < DAY_MAX:
            return t
        t = (t + dt.timedelta(days=1)).replace(hour=wake, minute=0, second=0, microsecond=0)
    return t


def queued_keyboard(did: str):
    return {"inline_keyboard": [[{"text": "⚡ 지금 바로 올리기", "callback_data": f"now:{did}"},
                                 {"text": "❌ 취소", "callback_data": f"cancel:{did}"}]]}


def approve(st: dict, did: str, chat: str, dry: bool) -> None:
    """✅ — 간격·상한·쉬는 시간 안이면 바로, 아니면 순서를 잡아 대기(그사이 승인된 딜은 모아보기로 묶는다)."""
    dr = st["drafts"][did]
    slot = next_slot()
    # 간격·쉬는 시간을 안 쓰면 늦출 이유는 하루 상한뿐 → 다음 날로 미루지 않고 publish() 가 상한을 물어본다
    if slot <= dt.datetime.now(KST) + dt.timedelta(minutes=1) or (GAP_H <= 0 and not QUIET):
        publish(st, did, chat, dry)
        return
    dr["status"] = "queued"
    dr["post_after"] = slot.isoformat(timespec="minutes")
    tg_safe("editMessageReplyMarkup", chat_id=chat, message_id=dr["msg"], reply_markup=queued_keyboard(did))
    tg_safe("sendMessage", chat_id=chat, reply_to_message_id=dr["msg"],
            text=f"⏰ {slot:%m/%d %H:%M}에 올릴게요.\n딜 글은 {GAP_H:g}시간 간격·하루 {DAY_MAX}개까지, 새벽(1~8시)엔 쉬어요. "
                 "그사이 승인한 딜이 더 있으면 '모아보기' 글 하나로 묶어서 올려요.\n급하면 ⚡ 지금 바로 올리기를 누르세요.")


def due_queue(st: dict) -> list[str]:
    now = dt.datetime.now(KST)
    return [k for k, v in st.get("drafts", {}).items()
            if v.get("status") == "queued" and v.get("post_after")
            and dt.datetime.fromisoformat(v["post_after"]) <= now]


def process_queue(st: dict, dry: bool) -> None:
    """올릴 시각이 된 대기 딜을 올린다. 2개 이상이면 모아보기 글 하나로."""
    due = due_queue(st)
    if not due:
        return
    chat = re.sub(r"\s", "", os.environ.get("TELEGRAM_CHAT_ID") or "") or next(iter(ALLOWED))
    fresh, stale = [], []
    for k in due:
        made = dt.datetime.fromisoformat(st["drafts"][k]["created"])
        (stale if (dt.datetime.now(KST) - made).total_seconds() > 36 * 3600 else fresh).append(k)
    for k in stale:
        st["drafts"][k]["status"] = "expired"
        retire(chat, st["drafts"][k], "⌛ 승인한 지 오래돼 가격이 바뀌었을 수 있어 올리지 않았어요. 필요하면 링크를 다시 보내주세요.")
    if len(fresh) == 1:
        publish(st, fresh[0], chat, dry)
    elif len(fresh) >= 2:
        publish_roundup(st, fresh[:5], chat, dry)
        for k in fresh[5:]:                       # 5개 넘으면 다음 순서로
            st["drafts"][k]["post_after"] = next_slot().isoformat(timespec="minutes")
    save_state(st)


def publish_roundup(st: dict, ids: list[str], chat: str, dry: bool) -> None:
    import deal_writer as W
    ids = [k for k in ids if not recent_dup(st["drafts"][k].get("url"), (st["drafts"][k].get("deal") or {}).get("url"))]
    if not ids:
        return
    if len(ids) == 1:
        publish(st, ids[0], chat, dry)
        return
    drs = [st["drafts"][k] for k in ids]
    for dr in drs:
        dr["status"] = "posting"
    save_state(st)
    comp = W.roundup([dr["deal"] for dr in drs], TD.board_fx())
    if dry:
        for dr in drs:
            dr["status"] = "dry"
        tg_safe("sendMessage", chat_id=chat, text="🧪 (dry-run) 모아보기 글\n\n" + comp["text"])
        return
    token = re.sub(r"\s", "", os.environ.get("THREADS_ACCESS_TOKEN") or "")
    uid = re.sub(r"\s", "", os.environ.get("THREADS_USER_ID") or "")
    try:
        cards = []
        for k, dr in zip(ids, drs):
            c = card_path(k)
            if not c.exists():
                TD.CARD_DIR.mkdir(parents=True, exist_ok=True)
                TD.render_card(dr["deal"], dt.datetime.fromisoformat(dr["seen"]), c)
            cards.append(c)
        urls = TD.publish_images(cards)
        pid = T.publish_post(uid, token, comp["text"], topic_tag=TD.topic_tag(), images=urls)
        link = T.permalink(pid, token)
        try:
            T.publish_post(uid, token, comp["reply"], reply_to=pid)
            note = f"모아보기 {len(ids)}개 · 첫 답글(링크) 완료"
        except T.ThreadsError as e:
            note = f"모아보기 {len(ids)}개 · 첫 답글 실패 ({e})"
    except Exception as e:
        msg = f"{type(e).__name__}: {str(e)[:300]}"
        for k, dr in zip(ids, drs):
            dr["status"] = "queued"
            dr["post_after"] = (dt.datetime.now(KST) + dt.timedelta(minutes=30)).isoformat(timespec="minutes")
        tg_safe("sendMessage", chat_id=chat, text=f"❌ 모아보기 게시 실패 — 30분 뒤 다시 시도해요\n{msg}")
        return
    for i, dr in enumerate(drs):
        dr["status"] = "posted"
        dr["link"] = link
        TD.record(dr["url"], "게시 완료", note, link, media_id=pid, angle="roundup", opener=comp["text"].split("\n")[0])
        tg_safe("editMessageReplyMarkup", chat_id=chat, message_id=dr["msg"], reply_markup={"inline_keyboard": []})
    tg_safe("sendMessage", chat_id=chat, text=f"✅ 대기 중이던 딜 {len(ids)}개를 모아보기 글로 올렸어요\n{link}\n{note}",
            reply_markup=SO.buttons(st, pid, [dr["url"] for dr in drs]))


def keyboard(did: str):
    return {"inline_keyboard": [[{"text": "✅ 스레드에 올리기", "callback_data": f"post:{did}"},
                                 {"text": "❌ 취소", "callback_data": f"cancel:{did}"}]]}


def card_path(did: str) -> Path:
    return TD.CARD_DIR / f"{did}.png"


def send_preview(st: dict, did: str, chat: str, reply_to: int | None = None) -> None:
    dr = st["drafts"][did]
    seen = dt.datetime.fromisoformat(dr["seen"])
    TD.CARD_DIR.mkdir(parents=True, exist_ok=True)
    TD.render_card(dr["deal"], seen, card_path(did))
    img = TD.product_image(dr["deal"]) if TD.CAROUSEL else None     # 11/18: 딜 글은 카드 한 장으로만 올린다
    if img and dr.get("img_ok") is None:
        dr["img_ok"] = TD.image_ok(img)
    if img and dr.get("img_ok"):
        try:
            tg("sendPhoto", chat_id=chat, photo=img, caption="1/2 상품 사진", reply_to_message_id=reply_to)
        except Exception as e:
            dr["img_ok"] = False
            print("  상품 사진 전송 실패:", e)
    n = ("" if not TD.CAROUSEL else
         "상품 사진을 불러오지 못해 카드 한 장으로 올라가요." if img and not dr.get("img_ok")
         else ("상품 사진을 찾지 못해 카드 한 장으로 올라가요." if not img else ""))
    if n and n not in dr.setdefault("notes", []):
        dr["notes"].append(n)
    try:
        ph = send_photo(chat, card_path(did), "2/2 딜 카드" if dr.get("img_ok") else "딜 카드", reply_to)
        dr["photo_msg"] = ph["message_id"]
    except Exception as e:
        print("  카드 전송 실패:", e)
    m = tg("sendMessage", chat_id=chat, text=preview_text(dr), disable_web_page_preview=True,
           reply_markup=keyboard(did))
    dr["msg"] = m["message_id"]
    dr["status"] = "waiting"


def new_draft(st: dict, chat: str, url: str, hint: dict, reply_to: int, auto: bool | None = None) -> str | None:
    did = hashlib.md5(f"{TD.norm(url)}{time.time()}".encode()).hexdigest()[:8]
    d, notes, seen = build_deal(url, hint)
    if not d:
        st["drafts"][did] = {"created": dt.datetime.now(KST).isoformat(timespec="seconds"), "url": url,
                             "hint": hint, "status": "waiting_price"}
        m = tg("sendMessage", chat_id=chat, reply_to_message_id=reply_to, disable_web_page_preview=True,
               text=f"🔎 {notes[0]}\n"
                    + (f"상품명은 읽었어요: {hint['title']}\n" if hint.get("title") else "")
                    + f"{url}\n\n이 메시지에 답장으로 판매가와 정가만 보내주세요. 바로 미리보기를 만들어드려요.\n예) 19.99 495"
                    + ("" if hint.get("title") else "\n상품명도 쓰려면 둘째 줄에 적어주세요."))
        st["drafts"][did]["msg"] = m["message_id"]
        return did
    recent_dr = sorted((v for v in st["drafts"].values() if v.get("angle")),
                       key=lambda v: v.get("created", ""), reverse=True)[:3]
    comp = TD.compose_post(d, seen, recent_dr)
    text, reply = comp["text"], comp["reply"]
    notes = list(notes) + [f"[품질] {p}" for p in comp.get("problems", [])]
    st["drafts"][did] = {"created": dt.datetime.now(KST).isoformat(timespec="seconds"), "url": url,
                         "deal": d, "seen": seen.isoformat(), "text": text, "reply": reply, "notes": notes,
                         "angle": comp.get("angle", ""), "hook": comp.get("hook", ""),
                         "already": TD.already_posted(url)}
    if st["drafts"][did]["already"]:
        st["drafts"][did]["notes"].insert(0, "이미 스레드에 올린 적 있는 상품이에요.")
    if AUTO_POST if auto is None else auto:
        dr = st["drafts"][did]
        if comp.get("problems"):
            # 품질 문제가 있는 글은 자동으로 올리지 않고 예전처럼 미리보기 + ✅ 로 묻는다
            send_preview(st, did, chat, reply_to)
            tg_safe("sendMessage", chat_id=chat, reply_to_message_id=dr["msg"],
                    text="⚠️ 자동 게시 보류 — 위 [품질] 경고 때문에 바로 올리지 않았어요. 괜찮으면 ✅, "
                         "본문을 고치려면 이 미리보기에 답장으로 새 본문을 보내주세요.")
            return did
        img = TD.product_image(d) if TD.CAROUSEL else None
        dr["img_ok"] = TD.image_ok(img) if img else False
        dr["msg"] = reply_to
        dr["status"] = "waiting"
        publish(st, did, chat, DRY["v"])
        return did
    send_preview(st, did, chat, reply_to)
    return did


def retire(chat: str, dr: dict, note: str) -> None:
    if dr.get("msg"):
        tg_safe("editMessageReplyMarkup", chat_id=chat, message_id=dr["msg"], reply_markup={"inline_keyboard": []})
        tg_safe("sendMessage", chat_id=chat, reply_to_message_id=dr["msg"], text=note)


# ── 게시 ──────────────────────────────────────────────────────────────────────
def capped_keyboard(did: str):
    return {"inline_keyboard": [[{"text": "⚡ 한도 넘겨서 올리기", "callback_data": f"now:{did}"},
                                 {"text": "❌ 넘기기", "callback_data": f"cancel:{did}"}]]}


def publish(st: dict, did: str, chat: str, dry: bool, force: bool = False) -> None:
    """force=True: 하루 상한을 넘겨도 올린다(⚡ 버튼). 24시간 중복 금지는 force 여도 지킨다."""
    dr = st["drafts"][did]
    d = dr.get("deal") or {}
    dup = recent_dup(dr.get("url"), d.get("url"), d.get("buy_url"))
    if dup:
        dr["status"] = "duplicate"
        tg_safe("editMessageReplyMarkup", chat_id=chat, message_id=dr.get("msg"), reply_markup={"inline_keyboard": []})
        tg_safe("sendMessage", chat_id=chat, reply_to_message_id=dr.get("msg"), disable_web_page_preview=True,
                text=f"🔁 {DUP_HOURS:g}시간 안에 이미 올린 상품이라 다시 올리지 않았어요.\n{dup.get('link') or ''}")
        return
    # 11/30: 블프 전에 만들어 둔 초안이 블프 뒤에 올라가지 않게 — 지난 시즌 문구면 지금 날짜로 다시 쓴다
    import deal_writer as W
    if d and W.stale_season(dr.get("text", "") + "\n" + dr.get("reply", "")):
        seen = dt.datetime.fromisoformat(dr["seen"]) if dr.get("seen") else None
        comp = TD.compose_post(d, seen)
        if W.stale_season(comp["text"] + "\n" + comp["reply"]):
            dr["status"] = "stale"
            tg_safe("sendMessage", chat_id=chat, reply_to_message_id=dr.get("msg"),
                    text="⏭ 블프가 지난 지금과 맞지 않는 문구가 있어 올리지 않았어요. 필요하면 링크를 다시 보내주세요.")
            return
        dr["text"], dr["reply"] = comp["text"], comp["reply"]
        dr["angle"], dr["hook"] = comp.get("angle", ""), comp.get("hook", "")
    # 12/04: 미국·일본 상한을 따로 센다(각 하루 5개)
    ctry = TD.country(d) if d else TD.country(url=dr.get("url") or "")
    cap = TD.day_max(ctry)
    n_today = TD.posted_today(country_=ctry)
    if not force and cap > 0 and n_today >= cap:
        dr["status"] = "capped"
        if dr.get("msg"):
            tg_safe("editMessageReplyMarkup", chat_id=chat, message_id=dr["msg"], reply_markup={"inline_keyboard": []})
        m = tg_safe("sendMessage", chat_id=chat, reply_to_message_id=dr.get("msg"),
                    text=f"⏸ 오늘 {'일본' if ctry == 'JP' else '미국'} 딜 글 {n_today}개를 이미 올렸어요"
                         f"(하루 {cap}개 제한). 이 딜은 올리지 않았어요.\n"
                         f"{(d.get('brand') or '')} {(d.get('title') or '')[:60]}\n"
                         "꼭 올려야 하는 딜이면 ⚡ 를 누르세요.", reply_markup=capped_keyboard(did))
        if m:
            dr["msg"] = m["message_id"]           # 버튼 처리는 이 메시지 id 로 초안을 찾는다
        save_state(st)
        return
    dr["status"] = "posting"
    save_state(st)
    tg_safe("editMessageReplyMarkup", chat_id=chat, message_id=dr["msg"], reply_markup={"inline_keyboard": []})
    prog = tg_safe("sendMessage", chat_id=chat, reply_to_message_id=dr["msg"], text="⏳ 스레드에 올리는 중… (30초~1분)")
    def say(t, kb=None):
        if prog:
            tg_safe("editMessageText", chat_id=chat, message_id=prog["message_id"], text=t,
                    disable_web_page_preview=False, reply_markup=kb)
        else:
            tg_safe("sendMessage", chat_id=chat, text=t, reply_markup=kb)
    if dry:
        dr["status"] = "dry"
        say("🧪 테스트 실행이라 올리지 않았어요(dry-run).")
        return
    token = re.sub(r"\s", "", os.environ.get("THREADS_ACCESS_TOKEN") or "")
    uid = re.sub(r"\s", "", os.environ.get("THREADS_USER_ID") or "")
    try:
        card = card_path(did)
        if not card.exists():
            TD.CARD_DIR.mkdir(parents=True, exist_ok=True)
            TD.render_card(dr["deal"], dt.datetime.fromisoformat(dr["seen"]), card)
        img = TD.publish_image(card)
        pid, how = TD.post_deal(uid, token, dr["text"], img,
                                TD.product_image(dr["deal"]) if dr.get("img_ok") else None)
        link = T.permalink(pid, token)
        try:
            T.publish_post(uid, token, dr["reply"], reply_to=pid)
            note = f"{how} · 첫 답글(링크) 완료"
        except T.ThreadsError as e:
            note = f"{how} · 첫 답글 실패 ({e})"
    except Exception as e:
        msg = f"{type(e).__name__}: {str(e)[:300]}"
        dr["status"] = "waiting"
        dr["error"] = msg
        TD.record(dr["url"], "실패", msg)
        say(f"❌ 게시 실패\n{msg}")
        m = tg_safe("sendMessage", chat_id=chat, text="아래 버튼으로 다시 시도할 수 있어요.", reply_markup=keyboard(did))
        if m:
            dr["msg"] = m["message_id"]
        return
    dr["status"] = "posted"
    dr["link"] = link
    TD.record(dr["url"], "게시 완료", note, link, media_id=pid, angle=dr.get("angle", ""), opener=TD.opener(dr["text"]),
              country_=TD.country(d),
              hook=dr.get("hook", ""))
    say(f"✅ 스레드에 올렸어요\n{link}\n{note}\n\n— 올린 글 ({ANGLE_KR.get(dr.get('angle', ''), '기본')}) —\n{dr['text']}",
        SO.buttons(st, pid, [dr["url"]]))


# ── 업데이트 처리 ────────────────────────────────────────────────────────────
def _own_button(u: dict, st: dict | None = None) -> bool:
    """우리 봇이 보낸 미리보기의 버튼인가 — 버튼 데이터가 'post:초안id' 형식이고 그 초안이 상태 파일에 있으면."""
    cq = u.get("callback_query") or {}
    act, _, did = (cq.get("data") or "").partition(":")
    if act not in ("post", "cancel", "now", "so", "sox") or not re.fullmatch(r"[0-9a-f]{8}", did or ""):
        return False
    try:
        st = st or load_state()
    except Exception:
        return False
    return did in st.get("soldout" if act in ("so", "sox") else "drafts", {})


def authorized_chat(u: dict) -> str:
    """처리해도 되는 업데이트면 답할 대화 id, 아니면 ''.

    보안: ALLOWED 는 환경변수(TELEGRAM_CHAT_ID / TELEGRAM_OWNER_ID)로만 정해지고 실행 중에 늘리지 않는다.
    예전에는 등록되지 않은 대화에서 누른 버튼을 처리하면서 그 대화를 ALLOWED 에 추가했다 → 그 실행이
    끝날 때까지 그 대화의 아무나 링크를 보내 스레드에 게시할 수 있었다.
    """
    chat = chat_of(u)
    if chat in ALLOWED:
        return chat
    cq = u.get("callback_query") or {}
    who = str((cq.get("from") or {}).get("id", ""))
    if cq and who in ALLOWED:
        # 등록된 본인이 다른 대화에서 눌렀거나, 오래된 버튼이라 message 가 비어 왔다
        # → 그 대화가 아니라 본인 개인 대화(개인 대화 id == 사용자 id)로 답한다
        return who
    return ""


def handle(st: dict, u: dict, dry: bool) -> None:
    chat = authorized_chat(u)
    if not chat:
        print("  허용되지 않은 대화 — 무시:", chat_of(u)[-4:])
        return
    if "callback_query" in u:
        cq = u["callback_query"]
        act, _, did = (cq.get("data") or "").partition(":")
        if act in ("so", "sox"):
            tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="넘겼어요" if act == "sox" else "확인 중…")
            SO.press(st, act, did, chat, tg_safe, save_state, dry)
            return
        dr = st["drafts"].get(did)
        if not dr or dr.get("msg") != (cq.get("message") or {}).get("message_id"):
            body = (cq.get("message") or {}).get("text") or ""
            m = re.search(r"상품 링크:\s*(\S+)", body)
            if act == "post" and m and (not dr or dr.get("status") not in ("posted", "posting")):
                tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="기록을 다시 확인해 새 미리보기를 만들어요")
                tg_safe("editMessageReplyMarkup", chat_id=chat, message_id=(cq.get("message") or {}).get("message_id"),
                        reply_markup={"inline_keyboard": []})
                tg_safe("sendMessage", chat_id=chat, text="🔁 이 미리보기 기록을 찾지 못해 가격을 다시 확인한 새 미리보기를 보낼게요. 새 미리보기에서 ✅ 를 눌러주세요.")
                new_draft(st, chat, m.group(1), {}, None)
                return
            tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="이미 처리했거나 새 미리보기로 바뀐 글이에요.")
            return
        if act == "cancel":
            tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="취소했어요")
            dr["status"] = "canceled"
            tg_safe("editMessageReplyMarkup", chat_id=chat, message_id=dr["msg"], reply_markup={"inline_keyboard": []})
            tg_safe("sendMessage", chat_id=chat, reply_to_message_id=dr["msg"], text="❌ 취소했어요. 올리지 않아요.")
            return
        if act == "post":
            if dr.get("status") in ("posted", "posting"):
                tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="이미 처리한 글이에요.")
                return
            age_h = (dt.datetime.now(KST) - dt.datetime.fromisoformat(dr["created"])).total_seconds() / 3600
            if age_h > 12:
                # 반나절 넘은 미리보기는 가격·재고가 바뀌었을 수 있어, 바로 올리지 않고 새 미리보기를 만든다
                tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="오래된 미리보기라 새로 만들어요")
                dr["status"] = "replaced"
                tg_safe("editMessageReplyMarkup", chat_id=chat, message_id=dr["msg"], reply_markup={"inline_keyboard": []})
                tg_safe("sendMessage", chat_id=chat, reply_to_message_id=dr["msg"],
                        text=f"🔁 {age_h:.0f}시간 전 미리보기라 가격을 다시 확인해 새 미리보기를 보낼게요. 새 미리보기에서 ✅ 를 눌러주세요.")
                new_draft(st, chat, dr["url"], dict(dr.get("hint") or {}), dr["msg"])
                return
            if dr.get("status") == "queued":
                tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="이미 순서를 잡아 두었어요")
                return
            tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="확인 중…")
            approve(st, did, chat, dry)
        if act == "now":
            if dr.get("status") in ("posted", "posting"):
                tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="이미 처리한 글이에요.")
                return
            tg_safe("answerCallbackQuery", callback_query_id=cq["id"], text="지금 올려요")
            publish(st, did, chat, dry, force=True)
        return

    msg = u.get("message") or {}
    text = (msg.get("text") or msg.get("caption") or "").strip()
    rt = msg.get("reply_to_message") or {}
    # 1) 미리보기·가격 질문에 대한 답장
    if rt:
        did = next((k for k, v in st["drafts"].items() if v.get("msg") == rt.get("message_id")
                    or v.get("photo_msg") == rt.get("message_id")), None)
        if did:
            dr = st["drafts"][did]
            if dr.get("status") in ("posted", "posting"):
                tg_safe("sendMessage", chat_id=chat, reply_to_message_id=msg["message_id"],
                        text="이미 올린 글이에요. 새로 올리려면 상품 링크를 다시 보내주세요.")
                return
            first, _, rest = text.partition("\n")
            m = NUMS_ONLY.match(first)
            if m:
                a, b = PP._num(m.group(1)), PP._num(m.group(2)) if m.group(2) else None
                hint = dict(dr.get("hint") or {})
                hint.update({"price_current": min(a, b) if b else a, "price_list": max(a, b) if b else None,
                             "typed": True})
                if rest.strip():
                    hint["title"] = rest.strip().splitlines()[0]
                if dr.get("status") != "waiting_price":
                    retire(chat, dr, "🔁 가격을 고친 새 미리보기를 보낼게요.")
                dr["status"] = "replaced"
                new_draft(st, chat, dr["url"], hint, msg["message_id"])
                return
            if dr.get("status") == "waiting_price":
                tg_safe("sendMessage", chat_id=chat, reply_to_message_id=msg["message_id"],
                        text="숫자 두 개로 보내주세요. 예) 19.99 495")
                return
            if len(text) > 500:
                tg_safe("sendMessage", chat_id=chat, reply_to_message_id=msg["message_id"],
                        text=f"스레드 글은 500자까지예요(지금 {len(text)}자). 줄여서 다시 답장해주세요.")
                return
            retire(chat, dr, "🔁 고친 본문으로 새 미리보기를 보낼게요.")
            dr["status"] = "replaced"
            nid = hashlib.md5(f"{did}{time.time()}".encode()).hexdigest()[:8]
            st["drafts"][nid] = {**{k: v for k, v in dr.items() if k not in ("msg", "photo_msg", "status")},
                                 "text": text, "created": dt.datetime.now(KST).isoformat(timespec="seconds")}
            if AUTO_POST:                      # 자동 게시 모드: 고친 본문으로 바로 올린다
                st["drafts"][nid]["msg"] = msg["message_id"]
                st["drafts"][nid]["status"] = "waiting"
                publish(st, nid, chat, DRY["v"])
            else:
                send_preview(st, nid, chat, msg["message_id"])
            return

    # 2) 상품 링크 (직접 보낸 것, 전달한 알림, 알림에 단 답장)
    src = msg
    links = urls_in(msg)
    if not links and rt:
        src, links = rt, urls_in(rt)
    if not links:
        tg_safe("sendMessage", chat_id=chat, text=HELP)
        return
    hint = parse_alert(src)
    if src is msg and not hint.get("price_current"):
        # "링크 19.99 495" 처럼 $ 없이 숫자만 붙여 보낸 경우
        m = NUMS_ONLY.match(URL_RE.sub(" ", text).strip())
        if m:
            a, b = PP._num(m.group(1)), PP._num(m.group(2)) if m.group(2) else None
            hint.update({"price_current": min(a, b) if b else a, "price_list": max(a, b) if b else None,
                         "typed": True})
    import affiliate
    for url in links[:3]:
        try:
            url = affiliate.expand(url)
            # 못 푼 짧은 링크는 남의 수익링크일 수 있어 자동 게시하지 않고 미리보기로 묻는다
            new_draft(st, chat, url, hint if len(links) == 1 else {}, msg["message_id"],
                      auto=False if affiliate.is_short(url) else None)
        except Exception as e:
            print("  초안 실패:", repr(e))
            tg_safe("sendMessage", chat_id=chat, reply_to_message_id=msg["message_id"],
                    text=f"⚠️ 미리보기를 만들지 못했어요: {type(e).__name__}: {str(e)[:200]}\n{url}")


# ── 추천 딜 (하루 두 번, 딜보드에서 골라 미리보기를 먼저 보낸다 → ✅ 만 누르면 게시) ────────────
# 예약 글은 저녁 1개뿐이라 노출 기회가 적다. 조회수가 잘 나오는 '상품 사진 + 큰 할인' 글을
# 점심·저녁 전에 하나씩 더 올릴 수 있게, 딜보드의 가장 좋은 딜을 골라 승인 요청을 보낸다.
PICK_SLOTS = [("점심", (11, 40), (13, 0)), ("저녁", (18, 30), (19, 50))]


def pick_due(st: dict) -> str | None:
    now = dt.datetime.now(KST)
    for name, a, b in PICK_SLOTS:
        if dt.time(*a) <= now.time() < dt.time(*b):
            key = f"{now:%Y-%m-%d}-{name}"
            if key not in st.get("picks", {}):
                return key
    return None


# 2주 시험(2026-12-27 ~ 2027-01-09): 조회수가 높았던 브랜드와 겨울 상품을 추천에서 먼저 고른다.
# 12/26 분석(딜 글 358개): 같은 주 중간값 대비 폴로 1.67 · 어그 1.65 · 겨울 상품 1.24 · 여름 상품 0.59.
# 기간이 지나면 자동으로 예전 정렬로 돌아간다. 직접 보낸 링크에는 영향이 없다.
TRIAL_UNTIL = dt.date(2027, 1, 9)
TRIAL_BRAND = re.compile(r"ralph lauren|\bugg\b", re.I)
TRIAL_WINTER = re.compile(r"\b(?:coats?|parkas?|puffer|down jacket|boots?|booties|fleece|sweaters?|hoodies?|"
                          r"gloves?|beanie|scarf|slippers?|shearling)\b", re.I)
TRIAL_SUMMER = re.compile(r"\b(?:sandals?|slides?|shorts|swim\w*|flip[- ]flops?|tank top|short[- ]sleeve)\b", re.I)


def trial_rank(d: dict, today: dt.date) -> int:
    if today > TRIAL_UNTIL:
        return 0
    text = f"{d.get('brand') or ''} {d.get('title') or ''}"
    season = 1 if TRIAL_WINTER.search(text) else -1 if TRIAL_SUMMER.search(text) else 0
    return (2 if TRIAL_BRAND.search(text) else 0) + season


def choose_deal(st: dict) -> dict | None:
    import kr_names as K
    try:
        data = json.loads(TD.BOARD.read_text(encoding="utf-8"))
    except Exception:
        return None
    now = dt.datetime.now(KST)
    used = set(st.get("picked_urls", []))
    cands = []
    for d in data.get("deals", []):
        url = d.get("url") or ""
        try:
            seen = dt.datetime.fromisoformat(d.get("last_seen") or d.get("detected_at"))
        except Exception:
            continue
        p, pct = d.get("price_current"), d.get("discount_pct") or 0
        if (now - seen).total_seconds() > 3 * 3600 or not p or pct < 50 or not d.get("image"):
            continue
        if d.get("brand_tier") not in ("premium", "known"):
            continue
        if any(x in url for x in ("slickdeals.net", "dealnews.com", "dealsofamerica", "/search", "/sale")):
            continue      # 상품 페이지가 아닌 딜 글·세일 목록
        limit = 150 if PP.WIRELESS.search(f"{d.get('brand') or ''} {d.get('title') or ''}") else 200
        if p > limit:     # 면세한도 안쪽만 — '관부가세 없음'이 한 줄로 설명되는 딜이 반응이 좋다
            continue
        if TD.norm(url) in used or TD.already_posted(url):
            continue
        import deal_writer as W
        if W.problems(W.facts(d)):      # 가격이 안 내렸거나 무슨 상품인지 모르는 딜은 추천하지 않는다
            continue
        cands.append(d)
    # 첫 줄이 한국어로 또렷한 상품(품목을 아는 것) 우선, 그다음 딜보드 점수(프리미엄 브랜드 +10)·할인율
    cands.sort(key=lambda d: (bool(K.item_kr(d.get("title") or "")),
                              trial_rank(d, now.date()),
                              (d.get("score") or 0) + (10 if d.get("brand_tier") == "premium" else 0),
                              d.get("discount_pct") or 0), reverse=True)
    return cands[0] if cands else None


def make_pick(st: dict, key: str) -> str | None:
    chat = re.sub(r"\s", "", os.environ.get("TELEGRAM_CHAT_ID") or "") or next(iter(ALLOWED))
    st.setdefault("picks", {})
    d = choose_deal(st)
    if not d:
        st["picks"][key] = "후보 없음"
        print("[추천 딜] 조건에 맞는 딜이 없어 건너뜀")
        return None
    st.setdefault("picked_urls", []).append(TD.norm(d["url"]))
    st["picked_urls"] = st["picked_urls"][-300:]
    slot = key.rsplit("-", 1)[-1]
    tg_safe("sendMessage", chat_id=chat, disable_web_page_preview=True,
            text=f"🔥 {slot} 추천 딜 — 딜보드 점수 {d.get('score', '?')}점 · {round(d.get('discount_pct') or 0)}% 할인\n"
                 "괜찮으면 아래 미리보기에서 ✅ 만 누르세요. 넘기려면 ❌.")
    did = new_draft(st, chat, d["url"], {}, None, auto=False)
    st["picks"][key] = did or "실패"
    return did


def relevant(u: dict) -> bool:
    if chat_of(u) in ALLOWED:
        return True
    # 오래된 메시지의 버튼은 message 가 비어 올 수 있다 → 누른 사람(from.id)으로 확인(개인 대화는 chat id == user id)
    cq = u.get("callback_query") or {}
    return str((cq.get("from") or {}).get("id", "")) in ALLOWED


# ── 정보 글 · 성과 기록 · 주간 리포트 (11/18 운영 계획 1~3단계) ───────────────────────────
# 배치(성과 측정·리포트)를 접수 워크플로에서 떼어 batch.yml 로 돌릴지(저장소 Variables 의 BATCH_SPLIT=1). 기본 꺼짐 = 예전 동작.
BATCH_SPLIT = (os.environ.get("BATCH_SPLIT") or "0").strip() in ("1", "on", "true")


def scheduled_work(st: dict) -> list[str]:
    """지금 할 예정 작업 이름들 — peek 에서 has_work 를 켜는 데 쓴다(가벼운 확인만)."""
    out = []
    try:
        if SO.due(st):
            out.append("품절 확인")
    except Exception as e:
        print("::warning::품절 확인 실패:", e)
    try:
        import info_posts as IP
        d = IP.due(st)
        if d:
            out.append(f"정보 글 {d[0]}")
    except Exception as e:
        print("::warning::정보 글 확인 실패:", e)
    try:
        import ig_post as IGP
        if IGP.due(st):
            out.append("인스타 캐러셀")
        import ig_metrics as IGM
        if IGM.due():
            out.append("인스타 성과")
    except Exception as e:
        print("::warning::인스타 확인 실패:", e)
    if BATCH_SPLIT:
        return out                    # 성과 기록·리포트는 batch.yml 이 담당 — 2분 주기 접수 실행을 깨우지 않는다
    try:
        import threads_metrics as M
        m = M.load()
        if M.due(m):
            out.append("성과 기록")
        if M.daily_due(m):
            out.append("일일 리포트")
        if M.report_due(m):
            out.append("주간 리포트")
    except Exception as e:
        print("::warning::성과 기록 확인 실패:", e)
    return out


def run_scheduled(st: dict, dry: bool) -> None:
    chat = re.sub(r"\s", "", os.environ.get("TELEGRAM_CHAT_ID") or "") or next(iter(ALLOWED))
    send = lambda t: tg_safe("sendMessage", chat_id=chat, text=t[:4000], disable_web_page_preview=True)
    try:
        SO.ask(st, chat, tg_safe)
    except Exception as e:
        print("[품절 확인] 오류:", repr(e))
    save_state(st)
    try:
        import info_posts as IP
        r = IP.run(st, chat, send, dry)
        if r:
            print("[정보 글]", r)
    except Exception as e:
        print("[정보 글] 오류:", repr(e))
    save_state(st)
    try:
        import ig_post as IGP
        r = IGP.run(st, send, dry)      # 인스타 직구 상식 캐러셀 (월·수·금 21:00~22:30, IG_POSTS=1 일 때만)
        if r:
            print("[인스타]", r)
    except Exception as e:
        print("[인스타] 오류:", repr(e))
    save_state(st)
    if not BATCH_SPLIT:
        run_batch(st, dry)


def run_batch(st: dict, dry: bool) -> None:
    """성과 측정·토큰 점검·일일/주간 리포트 — 실시간 응답이 필요 없는 배치. BATCH_SPLIT=1 이면 batch.yml(3시간마다)이 돌린다."""
    chat = re.sub(r"\s", "", os.environ.get("TELEGRAM_CHAT_ID") or "") or next(iter(ALLOWED))
    send = lambda t: tg_safe("sendMessage", chat_id=chat, text=t[:4000], disable_web_page_preview=True)
    IGM = None
    try:
        import ig_metrics as IGM         # 인스타 성과(3시간마다) · 토큰 점검(하루 1번, 만료 10·3·1일 전 알림)
        IGM.check_token(send)
        ig_changed = IGM.on()            # 점검 기록도 저장해야 하루 1번만 돈다(변경 없으면 push 가 알아서 건너뜀)
        if IGM.due():
            IGM.collect(st)
            ig_changed = True
        if ig_changed and not dry:
            IGM.push()
    except Exception as e:
        print("[인스타 성과] 오류:", repr(e))
    try:
        import threads_metrics as M
        changed = False
        if IGM and IGM.on() and (M.daily_due() or M.report_due()):
            t = IGM._ts(IGM.load().get("at", ""))
            if not t or (dt.datetime.now(KST) - t).total_seconds() > 3600:
                try:
                    IGM.collect(st)          # 리포트 직전 최신 숫자
                    if not dry:
                        IGM.push()
                except Exception as e:
                    print("[인스타 성과] 리포트 전 측정 오류:", repr(e))
        send_d = (lambda t: send((t + "\n".join(IGM.daily_lines()))[:4000])) if IGM else send
        send_w = (lambda t: send((t + "\n".join(IGM.weekly_lines()))[:4000])) if IGM else send
        if M.due():
            M.collect()
            changed = True
        if M.daily_due() or M.report_due():
            # 리포트 직전엔 최신 숫자로 — 마지막 측정이 1시간 넘었으면 한 번 더 잰다
            t = M._ts(M.load().get("at", ""))
            if not changed and (not t or (dt.datetime.now(KST) - t).total_seconds() > 3600):
                M.collect()
                changed = True
        if M.daily_due():
            import info_posts as IP
            y = (dt.datetime.now(KST) - dt.timedelta(days=1)).date()
            if M.daily_report(send_d, IP.slot_summary(st, y), IP.today_plan(st)):
                changed = True
        if M.weekly_report(send_w):
            changed = True
        if changed and not dry:
            M.push()
    except Exception as e:
        print("[성과 기록] 오류:", repr(e))


def peek() -> int:
    """
    새 메시지·버튼 신호가 있는지 '보기만' 한다(확인 처리하지 않음).
    예전엔 처리할 게 없어 보이면 여기서 확인 처리해 비웠는데, 그 판단이 틀리면 ✅ 신호가 영영 사라졌다.
    이제 확인 처리는 실제로 처리한 serve 단계에서만 한다. 조회가 실패해도 serve 를 돌려 다시 시도한다.
    """
    has, due, err = False, None, ""
    for i in range(3):
        try:
            ups = _get_updates(None, 0)
            stx0 = load_state()
            has = any(relevant(u) or _own_button(u, stx0) for u in ups) or bool(ups)
            kinds = [("버튼" if "callback_query" in u else "메시지") + ("✓" if relevant(u) else ("•" if _own_button(u, stx0) else "✗"))
                     for u in ups[:12]]
            try:
                wh = tg("getWebhookInfo")
                whs = f"웹훅 {'있음' if wh.get('url') else '없음'}"
            except Exception as e:
                whs = f"웹훅 확인 실패 {type(e).__name__}"
            # ::notice:: 는 공개 저장소에서 로그인 없이도 실행 기록(annotations)으로 볼 수 있다 → 원인 추적용
            print(f"::notice title=텔레그램 확인::업데이트 {len(ups)}건 [{' '.join(kinds)}] · {whs} · 처리 {'함' if has else '안 함'}")
            err = ""
            break
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            print(f"::warning::텔레그램 확인 실패({i + 1}/3): {err}")
            time.sleep(4)
    try:
        stx = load_state()
        due = pick_due(stx)
        if due:
            print("추천 딜 보낼 시간:", due)
        if due_queue(stx):
            due = due or "queue"
            print("올릴 시각이 된 대기 딜:", len(due_queue(stx)))
        sched = scheduled_work(stx)
        if sched:
            due = due or ",".join(sched)
            print("::notice title=예정 작업::" + ", ".join(sched))
    except Exception as e:
        print("::warning::상태 파일 확인 실패:", e)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"has_work={'true' if (has or due or err) else 'false'}\n")
    return 0


def serve(minutes: float, dry: bool) -> int:
    DRY["v"] = dry
    if not (TOKEN and ALLOWED):
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 가 없습니다"); return 1
    st = load_state()
    deadline = time.time() + minutes * 60
    last = time.time()
    offset = None
    mine: set[str] = set()
    try:
        process_queue(st, dry)          # 올릴 시각이 된 대기 딜 먼저
    except Exception as e:
        print("[대기 딜] 처리 실패:", repr(e))
    run_scheduled(st, dry)              # 정보 글(시간대) · 성과 기록(3시간마다) · 주간 리포트(월요일 오전)
    errors: list[str] = []
    seen_n = conflicts = 0
    key = pick_due(st)
    if key:
        try:
            did = make_pick(st, key)
            if did:
                mine.add(did)
        except Exception as e:
            print("[추천 딜] 실패:", repr(e))
            st.setdefault("picks", {})[key] = "실패"
        save_state(st)
    while True:
        left = deadline - time.time()
        waiting = [k for k in mine if st["drafts"].get(k, {}).get("status") in ("waiting", "waiting_price")]
        if left < 8 or (not waiting and time.time() - last > IDLE_SEC):
            break
        try:
            ups = _get_updates(offset, int(min(50, left - 6)))
            conflicts = 0
        except TgError as e:
            conflicts += 1
            errors.append(str(e)[:120])
            print("::warning::", e)
            if "409" in str(e) and conflicts < 6:
                time.sleep(5); continue
            if conflicts == 6:
                tg_safe("sendMessage", chat_id=next(iter(ALLOWED)),
                        text="⚠️ 텔레그램 봇 메시지를 다른 곳에서 동시에 받고 있어요(409). "
                             "같은 봇 토큰을 쓰는 다른 프로그램(PC의 봇 실행 등)을 꺼주세요. 그래야 ✅ 가 처리돼요.")
            break
        except Exception as e:
            print("  getUpdates 재시도:", e); time.sleep(3); continue
        for u in ups:
            seen_n += 1
            offset = u["update_id"] + 1
            if u["update_id"] in st["done_updates"]:
                continue
            before = set(st["drafts"])
            try:
                handle(st, u, dry)
            except Exception as e:
                print("  처리 실패:", repr(e))
            mine |= set(st["drafts"]) - before
            st["done_updates"].append(u["update_id"])
            save_state(st)
            last = time.time()
    if offset is not None:
        try:
            _get_updates(offset, 0)      # 처리한 것까지 확인 처리
        except Exception:
            pass
    # 실행 기록(최근 40회) — Actions 로그를 못 볼 때도 inbox.json 에서 무슨 일이 있었는지 보이게
    st.setdefault("runs", []).append({"at": dt.datetime.now(KST).isoformat(timespec="seconds"),
                                      "updates": seen_n, "errors": errors[-3:]})
    st["runs"] = st["runs"][-40:]
    left_waiting = [k for k in mine if st["drafts"].get(k, {}).get("status") == "waiting"]
    if left_waiting:
        print(f"승인 대기 {len(left_waiting)}건 — 다음 실행에서 ✅ 를 받으면 게시합니다")
    save_state(st)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--peek", action="store_true")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--minutes", type=float, default=9)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--batch", action="store_true", help="성과 측정·리포트만 실행(batch.yml)")
    a = ap.parse_args()
    if a.batch:
        st = load_state()
        run_batch(st, a.dry_run)
        save_state(st)
        return 0
    if a.peek:
        return peek()
    return serve(a.minutes, a.dry_run)


if __name__ == "__main__":
    sys.exit(main())

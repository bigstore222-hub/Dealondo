"""
deal_watch.py — 딜보드에 올라간 딜이 아직 살아 있는지 주기적으로 재확인한다 (Phase 1, 2026-12-15)

규칙 (docs: dealondo-phase1-design.md 2장)
  1) 차단·오류·파싱 실패 = '미확인'. 기존 상태를 그대로 두고 절대 품절로 단정하지 않는다.
  2) 상태가 바뀌어 보이면 한 번 더 읽어 두 번 같을 때만 확정한다(일시 오류·A/B 테스트 오탐 방지).
  3) 알림은 확정된 변화가 있을 때만, 한 번에 묶어서 운영자에게만 보낸다.
  4) 요청 예절(robots·차단 시 쉬기·도메인별 간격)은 polite.get 이 전부 맡는다 — 여기서 따로 우회하지 않는다.
  5) 품절 판정은 구조화 데이터(JSON-LD·메타 태그)만 믿는다. 본문 문구('sold out')는 추천 상품·스크립트에도
     있어 오탐이 나므로 근거로 쓰지 않는다.

재고는 딜 행의 stock_status(in_stock/low/out_of_stock)에 얹는다 → 딜보드·필터가 이미 이 필드를 안다.
상태는 radar.db 의 deal_watch 표에 저장돼 프로세스가 매번 새로 떠도 이어진다.
"""
from __future__ import annotations

import hashlib
import html as htmlmod
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import polite
import product_page as pp
import watch_adapters as wa
from watch_adapters import AVAILABLE, ENDED, SOLD_OUT, UNKNOWN, result as _result

WATCH_MAX = int(os.environ.get("RADAR_WATCH_MAX", "8"))        # 한 번 실행에서 확인하는 딜 수 상한
WATCH_SECS = int(os.environ.get("RADAR_WATCH_SECS", "100"))    # 한 번 실행 시간 상한(초)
INTERVAL_H = {"FLASH": 0.5, "HOT": 2.0}                        # 그 외(STEADY 등)는 6시간
DEFAULT_INTERVAL_H = 6.0
MAX_BACKOFF = 16                                               # 연속 실패 3회마다 주기 ×2, 최대 ×16
ALERT_FAIL = 10                                                # 연속 실패가 이 횟수가 되면 점검 알림 한 번
PER_HOST_MAX = int(os.environ.get("RADAR_WATCH_PER_HOST", "2"))  # 한 번 실행에서 같은 사이트는 이만큼만(Zappos 58건이 몰려 차단 부르는 것 방지)
PRICE_EPS = (0.5, 0.02)                                        # 가격 변동 기준: $0.5 와 2% 중 큰 쪽
PRICE_CHIP_H = 24                                              # 가격 변동 칩을 다는 시간
LINES_MAX = 12                                                # 알림 한 통에 싣는 줄 수

# 딜 모음 사이트(상품 페이지가 아님)와 자체 API 로 재고를 아는 곳은 직접 확인하지 않는다.
SKIP_HOSTS = ("dealnews", "slickdeals", "techbargains", "dealsofamerica", "woot.com", "reddit.com", "a.co")

STOCK_SIGNAL = re.compile(
    r"Only [1-5] left|Only a few left|Low stock|Almost gone|품절\s*임박|잔여\s*[1-5]\s*개|\b[1-5]\s*개\s*남음", re.I)  # 'Only 401 left' 는 임박이 아니다
_avail = wa.avail
PRICE_SANE = (0.1, 10)      # 통화를 모르는 가격(Shopify .js 등)이 딜보드 가격의 0.1~10배 밖이면 다른 통화로 보고 무시


def _meta(html: str, prop: str) -> str | None:
    for pat in (rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']*)',
                rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{prop}["\']'):
        m = re.search(pat, html, re.I)
        if m:
            return htmlmod.unescape(m.group(1))
    return None


def _signal(html: str) -> str | None:
    visible = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S | re.I)
    m = STOCK_SIGNAL.search(re.sub(r"<[^>]+>", " ", visible))
    return m.group(0) if m else None


def parse(html: str, url: str = "") -> dict:
    """페이지 하나에서 {status, price, currency, signal, how}. 근거가 없으면 status=unknown."""
    site = wa.for_url(url)                          # 사이트 전용 추출기 먼저, 못 읽으면 범용으로
    out = (site and site(html, url)) or _result()
    if out["status"] != UNKNOWN:
        out["signal"] = out["signal"] or (_signal(html) if out["status"] == AVAILABLE and out["how"] != "state" else None)
        return out
    for prod in pp._main_products(html, url):       # 추천 상품이 섞인 몰에서 '이 상품'만 고른다
        offers = prod.get("offers") or []
        offers = offers if isinstance(offers, list) else [offers]
        seen = [(_avail(o.get("availability")), pp._num(o.get("price")) or pp._num(o.get("lowPrice")), o)
                for o in offers if isinstance(o, dict)]
        states = {s for s, _, _ in seen if s}
        if not states:
            continue
        # 변형(사이즈·색)이 여럿이면 하나라도 살아 있으면 '구매가능'. 변형 단위 감시는 아직 하지 않는다.
        live = [p for s, p, _ in seen if s == AVAILABLE and p]
        anyp = [p for _, p, _ in seen if p]
        out = _result(AVAILABLE if AVAILABLE in states else SOLD_OUT,
                      min(live or anyp) if (live or anyp) else None,
                      next((o.get("priceCurrency") for _, _, o in seen if o.get("priceCurrency")), None),
                      how="json-ld")
        break
    if out["status"] == UNKNOWN:
        out = wa.jsonld_group(html, url) or _result()      # 변형마다 offers 가 달린 구조(ProductGroup)
    if out["status"] == UNKNOWN:
        st = _avail(_meta(html, "product:availability") or _meta(html, "og:availability"))
        if st:
            out = _result(st, pp._num(_meta(html, "product:price:amount") or _meta(html, "og:price:amount")),
                          _meta(html, "product:price:currency") or _meta(html, "og:price:currency"), how="meta")
    if out["status"] == AVAILABLE:
        out["signal"] = _signal(html)
    return out


def check(url: str) -> dict:
    """한 번 읽어서 판정. 요청하지 않았거나(robots·쉬는 중) 차단·오류면 unknown."""
    shop = wa.shopify(url)                              # Shopify 는 공식 JSON 이 가장 정확하다
    if shop:
        return shop
    lst = wa.listing(url)                               # 상품 페이지가 챌린지인 곳(노드스트롬랙)은 세일 목록으로 확인
    if lst:
        return lst
    st, body, final = polite.get(url)
    if final and "oosRedirected=true" in final:         # 6pm·Zappos: 품절 상품은 검색 화면으로 돌려보낸다(사이트가 주는 명시 신호)
        return _result(SOLD_OUT, how="oos-redirect")
    if st in (404, 410):
        return _result(ENDED, how=f"HTTP {st}")
    if st < 0:                                          # 요청하지 않음(robots·수집 거부·쉬는 중): 사이트 실패가 아니다
        return _result(how=f"skip:{st}")
    if st != 200 or not body:
        return _result(how=f"HTTP {st}" if st else f"error {body[:60]}")
    return parse(body, final or url)


def _price_moved(old: float | None, new: float | None) -> bool:
    if not old or not new:
        return False
    return abs(new - old) >= max(PRICE_EPS[0], PRICE_EPS[1] * old)


def judge(prev: dict, row: dict, res: dict) -> tuple[str, float | None, bool]:
    """(확정할 상태, 확정할 가격, 변화 여부). 미확인이면 기존 상태·가격 유지, 변화 없음.

    prev: 저장된 상태 {status, price}. 처음 보는 딜은 '딜보드에 올라 있으니 살아 있음'으로 시작한다.
    가격은 워처가 처음 읽은 값을 기준으로만 비교한다. 딜보드 가격은 특정 색상·사이즈 가격이라
    페이지 대표 가격(Zappos·6pm 실측: 보드 $51.8 ↔ 페이지 $194.25)과 다를 수 있어 기준으로 못 쓴다."""
    if res["status"] == UNKNOWN:
        return prev.get("status") or AVAILABLE, prev.get("price"), False
    base = prev.get("price")
    cur = res["price"] if res["currency"] in (None, row.get("currency")) else None   # 통화가 다르면 가격은 보지 않는다
    if cur and res["currency"] is None and row.get("price_current"):                 # 통화를 모르면 범위로 거른다
        if not PRICE_SANE[0] <= cur / row["price_current"] <= PRICE_SANE[1]:
            cur = None
    moved = res["status"] == AVAILABLE and _price_moved(base, cur)
    new_price = cur if (cur and (moved or not prev.get("price"))) else prev.get("price") or cur
    changed = res["status"] != (prev.get("status") or AVAILABLE) or moved
    return res["status"], new_price, changed


def _key(row: dict) -> str:
    base = (row.get("url") or "").split("?")[0].rstrip("/")
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def _watchable(row: dict) -> bool:
    host = urlparse(row.get("url") or "").netloc.lower()
    return bool(host) and row.get("country") != "JP" and not any(s in host for s in SKIP_HOSTS)


def _load(con, keys: list) -> dict:
    cols = ("status", "price", "signal", "fail_count", "checked_at", "changed_at", "price_changed_at")
    out = {}
    for k in keys:
        r = con.execute(f"SELECT {','.join(cols)} FROM deal_watch WHERE deal_key=?", (k,)).fetchone()
        if r:
            out[k] = dict(zip(cols, r))
    return out


def _overdue(row: dict, st: dict | None, now: float) -> float:
    """주기 대비 얼마나 밀렸는지(1 이상이면 확인할 차례). 처음 보는 딜은 가장 먼저."""
    if not st or not st.get("checked_at"):
        return 1e9
    h = INTERVAL_H.get(row.get("urgency"), DEFAULT_INTERVAL_H)
    h *= min(MAX_BACKOFF, 2 ** (st["fail_count"] // 3))
    return (now - float(st["checked_at"])) / 3600 / h


def _apply(row: dict, st: dict) -> None:
    """저장된 상태를 딜 행에 얹는다(새로 수집돼 stock_status 가 초기화된 행도 다시 맞춘다)."""
    if st["status"] in (SOLD_OUT, ENDED):
        row["stock_status"] = "out_of_stock"
        row["watch_status"] = st["status"]
    else:
        row.pop("watch_status", None)
        if st.get("signal"):
            row["stock_status"] = "low"
        elif row.get("stock_status") in ("out_of_stock", "low"):
            row["stock_status"] = "in_stock"
    row["stock_signal"] = st.get("signal") or ""
    if st.get("price") and st["status"] == AVAILABLE and time.time() - (st.get("price_changed_at") or 0) < PRICE_CHIP_H * 3600:
        row["watch_price"] = st["price"]
    else:
        row.pop("watch_price", None)
    row["watch_at"] = datetime.fromtimestamp(float(st["checked_at"]), timezone.utc).isoformat(timespec="seconds")


def _line(row: dict, prev: dict, st: dict) -> str:
    esc = htmlmod.escape
    name = esc((row.get("title_kr") or row.get("title") or "")[:60])
    label = {AVAILABLE: "구매가능", SOLD_OUT: "품절", ENDED: "종료"}
    was = prev.get("status") or AVAILABLE
    if st["status"] == was:
        a, b = prev.get("price") or row.get("price_current"), st["price"]
        what = f"가격 ${a:,.2f} → ${b:,.2f}"
    else:
        what = f"{label[was]} → {label[st['status']]}" + (f" (${st['price']:,.2f})" if st["price"] else "")
    mark = "🔔 재입고 " if was in (SOLD_OUT, ENDED) and st["status"] == AVAILABLE else "• "
    sig = f", {esc(st['signal'])}" if st.get("signal") else ""
    return f"{mark}{name}: {what}{sig}\n  {esc(row.get('url') or '')}"


def watch(rows: list, con, send=None, now: float | None = None, check_fn=check) -> list:
    """딜보드 행(dict) 목록을 재확인하고 결과를 행에 얹는다. 확정된 변화 알림 줄을 반환(send 가 있으면 발송)."""
    now = now or time.time()
    targets = [r for r in rows if _watchable(r)]
    state = _load(con, [_key(r) for r in targets])
    ranked = sorted(((_overdue(r, state.get(_key(r)), now), i, r) for i, r in enumerate(targets)),
                    key=lambda t: (-t[0], t[1]))
    due, per_host = [], {}
    for o, _, r in ranked:
        h = urlparse(r["url"]).netloc.lower()
        if o >= 1 and per_host.get(h, 0) < PER_HOST_MAX and len(due) < WATCH_MAX:
            per_host[h] = per_host.get(h, 0) + 1
            due.append(r)
    lines, broken, t0 = [], [], time.time()
    for row in due:
        if time.time() - t0 > WATCH_SECS:
            break
        k = _key(row)
        prev = state.get(k) or {"fail_count": 0}
        res = check_fn(row["url"])
        status, price, changed = judge(prev, row, res)
        if changed:                                    # 2회 확인: 같은 결과일 때만 확정
            again = check_fn(row["url"])
            if judge(prev, row, again)[:2] == (status, price):
                res = again
            else:                                      # 엇갈리면 미확인으로 보고 기존 상태 유지
                res = _result(how="판정 불일치")
                status, price, changed = judge(prev, row, res)
        skipped = res["how"].startswith("skip:")        # 쉬는 중이라 요청을 안 한 것 — 실패로 세지 않는다(쉬는 동안 알림 오탐 방지)
        fails = 0 if res["status"] != UNKNOWN else prev["fail_count"] + (0 if skipped else 1)
        signal = prev.get("signal") if res["status"] == UNKNOWN else res["signal"]
        changed_at = now if changed else prev.get("changed_at")
        moved = status == AVAILABLE and _price_moved(prev.get("price"), price)
        price_at = now if moved else prev.get("price_changed_at")
        con.execute("INSERT OR REPLACE INTO deal_watch(deal_key, url, status, price, signal, fail_count, "
                    "checked_at, changed_at, price_changed_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (k, row["url"], status, price, signal, fails, now, changed_at, price_at))
        state[k] = {"status": status, "price": price, "signal": signal, "fail_count": fails,
                    "checked_at": now, "changed_at": changed_at, "price_changed_at": price_at}
        # 품절·가격변동은 딜보드에만 반영(_apply). 운영자 알림은 품절에서 풀린 재입고만.
        if changed and prev.get("status") in (SOLD_OUT, ENDED) and status == AVAILABLE:
            lines.append(_line(row, prev, state[k]))
        if fails == ALERT_FAIL and not wa.is_blind(row["url"]):   # 구조적으로 못 읽는 곳은 매번 '미확인'이 정상
            broken.append(urlparse(row["url"]).netloc + (f" [{res['how']}]" if res["how"] else ""))
    con.commit()
    for r in targets:
        if _key(r) in state:
            _apply(r, state[_key(r)])
    if broken:
        lines.append(f"(연속 {ALERT_FAIL}회 확인 실패 — 파서·차단 점검 필요: {', '.join(sorted(set(broken)))})")
    if lines and send:
        more = f"\n…외 {len(lines) - LINES_MAX}건" if len(lines) > LINES_MAX else ""
        send("<b>[딜 상태 변화]</b>\n" + "\n".join(lines[:LINES_MAX]) + more, True)
    return lines

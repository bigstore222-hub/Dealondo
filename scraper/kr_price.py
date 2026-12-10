"""
국내 최저가 조회 — 다나와·에누리 (설계 dealondo-landed-judge 2-4, 규칙 (A)의 입력).

- 모델 코드가 있는 딜만 조회한다. 코드는 JSON-LD(mpn/gtin) 우선, 없으면 브랜드별 제목 정규식.
- 요청은 polite.get() 위에서만 한다(robots.txt·백오프·UA DealondoBot). 차단 응답이면 polite 가 그 출처를 쉬게 하고,
  여기서는 source_run 에 kr_price:<출처> blocked 로 남긴다. 챌린지를 풀거나 우회하지 않는다.
- 출처별 최소 간격 60초, 회차당 최대 조회 KR_PRICE_MAX_PER_RUN(기본 10). 결과는 kr_price_cache 에 7일(없음도 캐시).
- 오매칭 방지: 결과 제목에 같은 모델 코드(대소문자·하이픈·공백 무시)가 있고 액세서리가 아닌 첫 결과만 채택.
"""
from __future__ import annotations

import html as htmlmod
import json
import os
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import polite

PATTERNS_PATH = Path(__file__).resolve().parent.parent / "data" / "rules" / "model_code_patterns.json"
CACHE_DAYS = 7
MIN_GAP_SEC = 60.0
MAX_PER_RUN = int(os.environ.get("KR_PRICE_MAX_PER_RUN", "10"))
BLOCK_STATUS = (403, 429, 503)

# 같은 모델 코드를 제목에 달고 나오는 액세서리(케이스·이어패드 등)는 본품 가격이 아니다
ACCESSORY = re.compile(r"케이스|커버|이어패드|파우치|필름|호환|거치대|스트랩|케이블|보호|스킨|용\b|\bcase\b|\bcover\b", re.I)

_last: dict = {}            # 출처 → 마지막 요청 시각
_run = {"n": 0}             # 이번 회차 조회 수


def new_run() -> None:
    _run["n"] = 0


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (s or "").lower())


@lru_cache(maxsize=2)
def _patterns(path: str = str(PATTERNS_PATH)) -> dict:
    with open(path, encoding="utf-8") as f:
        return {k.lower(): [re.compile(p) for p in v] for k, v in json.load(f).items() if not k.startswith("_")}


def resolve_model_code(deal) -> tuple:
    """(code, source) | (None, ""). source 는 jsonld / title_regex."""
    code = (getattr(deal, "model_code", "") or "").strip()
    if code:
        return code, (getattr(deal, "model_code_source", "") or "jsonld")
    title = getattr(deal, "title", "") or ""
    brand = (getattr(deal, "brand", "") or "").lower().strip()
    pats = _patterns()
    keys = [brand] if brand in pats else [b for b in pats if re.search(rf"\b{re.escape(b)}\b", title, re.I)]
    for b in keys:
        for rx in pats[b]:
            m = rx.search(title)
            if m:
                return m.group(0), "title_regex"
    return None, ""


# ---------------------------------------------------------------------------
# 출처별 검색 결과 읽기 → [(제목, 가격원)] 검색 순위 순
# ---------------------------------------------------------------------------
def _parse_danawa(body: str) -> list:
    """다나와 검색 페이지에 실린 상품 데이터(productName·minPrice)."""
    b = body.replace('\\"', '"')
    out = []
    for chunk in b.split('"productSeq":')[1:]:
        n = re.search(r'"productName":"((?:[^"\\]|\\.)*)"', chunk)
        p = re.search(r'"minPrice":(\d+)', chunk)
        if not (n and p):
            continue
        try:
            name = json.loads(f'"{n.group(1)}"')
        except ValueError:
            name = n.group(1)
        name = htmlmod.unescape(re.sub(r"<[^>]+>", "", name))
        if int(p.group(1)) > 0:
            out.append((name, int(p.group(1))))
    return out


def _parse_enuri(body: str) -> list:
    """에누리 검색 페이지의 JSON-LD ItemList(상품명·offers.lowPrice)."""
    out = []
    for blk in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', body, re.S | re.I):
        try:
            data = json.loads(blk)
        except ValueError:
            continue
        for el in (data.get("itemListElement") or []) if isinstance(data, dict) else []:
            it = el.get("item") or {}
            off = it.get("offers") or {}
            price = off.get("lowPrice") or off.get("price")
            try:
                price = int(float(price))
            except (TypeError, ValueError):
                continue
            if it.get("name") and price > 0:
                out.append((str(it["name"]), price))
    return out


SOURCES = [
    ("danawa", lambda q: f"https://search.danawa.com/dsearch.php?query={urllib.parse.quote(q)}", _parse_danawa),
    ("enuri", lambda q: f"https://www.enuri.com/search.jsp?keyword={urllib.parse.quote(q)}", _parse_enuri),
]


def pick(results: list, model_code: str):
    """검색 순위대로 첫 번째로 모델 코드를 포함하고 액세서리가 아닌 결과. 없으면 None."""
    code = _norm(model_code)
    for title, price in results:
        if code and code in _norm(title) and not ACCESSORY.search(title):
            return title, price
    return None


# ---------------------------------------------------------------------------
def _cached(con, code: str, src: str):
    """신선한 캐시 행이면 (price|None, title), 없으면 False."""
    r = con.execute("SELECT price_krw, title, fetched_at FROM kr_price_cache WHERE model_code=? AND source=?",
                    (code, src)).fetchone()
    if not r:
        return False
    try:
        at = datetime.fromisoformat(r[2])
    except (TypeError, ValueError):
        return False
    if datetime.now(timezone.utc) - at > timedelta(days=CACHE_DAYS):
        return False
    return r[0], r[1]


def _gap(src: str) -> None:
    last = _last.get(src)
    if last:
        rest = MIN_GAP_SEC - (time.time() - last)
        if rest > 0:
            time.sleep(rest)
    _last[src] = time.time()


def _log_run(con, src: str, ok: bool, n: int, error: str) -> None:
    try:
        con.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES (?,?,?,?,?)",
                    (f"kr_price:{src}", datetime.now(timezone.utc).isoformat(timespec="seconds"), int(ok), n, error))
        con.commit()
    except Exception as e:                              # 기록 실패가 판정을 멈추면 안 된다
        print(f"[kr_price] source_run 기록 실패: {type(e).__name__}: {e}")


def lookup(con, model_code: str):
    """{price_krw, source, title, checked_at} | None. 캐시 → 다나와 → 에누리."""
    code = (model_code or "").strip().upper()
    if not code:
        return None
    for src, url_of, parse in SOURCES:
        c = _cached(con, code, src)
        if c is not False:
            if c[0] is not None:
                return {"price_krw": c[0], "source": src, "title": c[1], "checked_at": "cache"}
            continue                                     # 7일 안에 '없음'으로 확인됨 → 다음 출처
        if _run["n"] >= MAX_PER_RUN:
            return None
        _run["n"] += 1
        _gap(src)
        status, body, _ = polite.get(url_of(code))
        if status != 200:
            if status in BLOCK_STATUS:
                _log_run(con, src, False, 0, "blocked")
            continue                                     # robots 금지·쉬는 중·오류는 캐시하지 않는다
        hit = pick(parse(body), code)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        con.execute("INSERT OR REPLACE INTO kr_price_cache(model_code, source, price_krw, title, fetched_at) "
                    "VALUES (?,?,?,?,?)", (code, src, hit[1] if hit else None, hit[0] if hit else None, now))
        con.commit()
        _log_run(con, src, True, int(bool(hit)), "")
        if hit:
            return {"price_krw": hit[1], "source": src, "title": hit[0], "checked_at": now}
    return None

"""
판매처 상품 주소 찾기 — 모음 사이트(슬릭딜·딜뉴스·딜스오브아메리카) 글에 판매처 주소가 없을 때, 판매처 '공식 API'로 찾는다.

- 베스트바이: Products API(modelNumber 정확 일치).  키: BESTBUY_API_KEY
- 이베이:     Browse API(item_summary/search).      키: EBAY_CLIENT_ID + EBAY_CLIENT_SECRET (앱 토큰, 로그인 불필요)
키가 없으면 그 판매처는 아무것도 하지 않는다. 페이지를 긁지 않고, 클릭 추적 주소·챌린지를 따라가거나 우회하지 않는다.
- 판매처를 이미 아는 딜(store_hint·sd_store·제목 '… at Best Buy')만, 모델코드가 있을 때만 조회한다.
- 오매칭 방지: 결과의 모델·제목에 같은 코드가 있고, 가격이 딜 가격의 0.7~1.3배 안일 때만 채택한다. 못 찾으면 안 바꾼다.
- 결과는 retailer_cache 에 7일(없음도 캐시), 회차당 최대 RETAILER_LOOKUP_MAX(기본 20)건.
채택하면 deal.signals['direct_url'] 로 들어가 buy_url·상품 단위 이력(product_id)에 쓰인다.
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

CACHE_DAYS = 7
MAX_PER_RUN = int(os.environ.get("RETAILER_LOOKUP_MAX", "20"))
PRICE_BAND = (0.7, 1.3)
_run = {"n": 0}
_token = {"v": "", "exp": 0.0}


def new_run() -> None:
    _run["n"] = 0


def ensure(con) -> None:
    con.execute("CREATE TABLE IF NOT EXISTS retailer_cache (model TEXT, store TEXT, url TEXT, price REAL, title TEXT, "
                "fetched_at TEXT, PRIMARY KEY (model, store))")


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (s or "").lower())


def _http(url: str, headers: dict | None = None, data: bytes | None = None, timeout: int = 15):
    req = urllib.request.Request(url, data=data, headers=headers or {"User-Agent": "DealondoBot"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _ok(price, deal_price) -> bool:
    return bool(price and deal_price) and PRICE_BAND[0] * deal_price <= price <= PRICE_BAND[1] * deal_price


def bestbuy(code: str, deal_price: float, http=_http):
    key = os.environ.get("BESTBUY_API_KEY", "").strip()
    if not key:
        return None
    q = urllib.parse.quote(f'(modelNumber="{code}")')
    d = http(f"https://api.bestbuy.com/v1/products{q}?format=json&pageSize=3&show=name,modelNumber,salePrice,url"
             f"&apiKey={urllib.parse.quote(key)}")
    for p in (d or {}).get("products") or []:
        if _norm(p.get("modelNumber")) == _norm(code) and _ok(p.get("salePrice"), deal_price):
            return {"url": p["url"], "price": p["salePrice"], "title": p.get("name") or ""}
    return None


def _ebay_token(http) -> str:
    import time
    if _token["v"] and time.time() < _token["exp"]:
        return _token["v"]
    cid, sec = os.environ.get("EBAY_CLIENT_ID", "").strip(), os.environ.get("EBAY_CLIENT_SECRET", "").strip()
    if not (cid and sec):
        return ""
    basic = base64.b64encode(f"{cid}:{sec}".encode()).decode()
    d = http("https://api.ebay.com/identity/v1/oauth2/token",
             headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
             data=b"grant_type=client_credentials&scope=https%3A%2F%2Fapi.ebay.com%2Foauth%2Fapi_scope")
    _token.update(v=d.get("access_token", ""), exp=time.time() + int(d.get("expires_in", 0)) - 60)
    return _token["v"]


def ebay(code: str, deal_price: float, http=_http):
    tok = _ebay_token(http)
    if not tok:
        return None
    d = http("https://api.ebay.com/buy/browse/v1/item_summary/search?limit=5&filter=conditionIds%3A%7B1000%7D&q="
             + urllib.parse.quote(code), headers={"Authorization": f"Bearer {tok}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"})
    for it in (d or {}).get("itemSummaries") or []:
        try:
            price = float((it.get("price") or {}).get("value"))
        except (TypeError, ValueError):
            continue
        if _norm(code) in _norm(it.get("title")) and _ok(price, deal_price):
            return {"url": it["itemWebUrl"], "price": price, "title": it.get("title") or ""}
    return None


PROVIDERS = {"bestbuy.com": bestbuy, "ebay.com": ebay}


def store_of(deal) -> str:
    sig = deal.signals if isinstance(getattr(deal, "signals", None), dict) else {}
    dom = sig.get("store_hint") or ""
    if not dom and sig.get("sd_store"):
        from sources import store_domain
        dom = store_domain(sig["sd_store"])
    if not dom:
        import product_id
        dom = product_id.store_hint(getattr(deal, "title", "") or "")
    return dom


def lookup(con, deal, http=_http):
    """판매처 직접 주소 dict(url·price·title) | None. 조회 대상이 아니면 호출 없이 None."""
    sig = deal.signals if isinstance(getattr(deal, "signals", None), dict) else {}
    price = getattr(deal, "price_current", None)
    store = store_of(deal)
    prov = PROVIDERS.get(store)
    if sig.get("direct_url") or not prov or not price:
        return None
    import kr_price
    code, _ = kr_price.resolve_model_code(deal)
    if not code:
        return None
    ensure(con)
    key = (_norm(code), store)
    row = con.execute("SELECT url, price, title, fetched_at FROM retailer_cache WHERE model=? AND store=?", key).fetchone()
    if row and datetime.fromisoformat(row[3]) > datetime.now(timezone.utc) - timedelta(days=CACHE_DAYS):
        return {"url": row[0], "price": row[1], "title": row[2]} if row[0] and _ok(row[1], price) else None
    if _run["n"] >= MAX_PER_RUN:
        return None
    _run["n"] += 1
    try:
        r = prov(code, price, http)
    except Exception as e:
        print(f"[판매처조회] {store} 실패: {type(e).__name__}")        # 키·주소는 찍지 않는다
        return None
    con.execute("INSERT OR REPLACE INTO retailer_cache(model, store, url, price, title, fetched_at) VALUES (?,?,?,?,?,?)",
                (*key[:1], store, (r or {}).get("url", ""), (r or {}).get("price"), (r or {}).get("title", ""),
                 datetime.now(timezone.utc).isoformat(timespec="seconds")))
    con.commit()
    return r


def apply(con, deals: list) -> int:
    """직접 주소를 못 찾은 딜에 판매처 공식 API 결과를 signals.direct_url 로 넣는다. 채운 딜 수."""
    n = 0
    for d in deals:
        try:
            r = lookup(con, d)
        except Exception as e:
            print(f"[판매처조회] 오류: {type(e).__name__}")
            continue
        if r and isinstance(d.signals, dict):
            d.signals["direct_url"], d.signals["direct_src"] = r["url"], "api"
            n += 1
    return n

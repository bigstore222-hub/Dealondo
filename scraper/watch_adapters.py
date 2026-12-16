"""
watch_adapters.py — 판매처별 상태 추출기 (deal_watch.py 가 쓴다)

2026-12-15 실측(우리 IP 에서 한 사이트당 1회, polite.get)에 맞춘 것만 만든다.
  zappos.com · 6pm.com   window.__INITIAL_STATE__ 의 product.detail.styles[].stocks[] (사이즈별 onHand 수량)
  amazon.com             구매 상자(add-to-cart-button) 유무 / Currently unavailable
  Shopify 계열           /products/<handle>.js 공식 JSON (simon·dkny·endclothing 등)
  ProductGroup JSON-LD   변형마다 offers 가 달린 구조(endclothing·dkny)
안 만드는 곳(데이터를 받을 수 없음 — 우회하지 않는다)
  nordstromrack.com                   상품 페이지는 Imperva 챌린지 화면(빈 title + istlWasHere)만 온다
                                      → 세일 목록(/clearance)에 아직 있는지로만 확인한다(listing). 우회하지 않는다.
  nordstrom.com
  macys.com                           robots.txt 가 이 UA 를 막는다(polite.get → -1)
  jomashop.com                        상품 데이터가 없는 SPA 껍데기
  → 이들은 계속 '미확인'이다. 제휴 피드(watchlist.py 의 affiliate_feed 전략)로만 풀 수 있다.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse, urlunparse

import polite
import product_page as pp

AVAILABLE, SOLD_OUT, ENDED, UNKNOWN = "available", "sold_out", "ended", "unknown"
BLIND_HOSTS = ("nordstromrack.com", "nordstrom.com", "macys.com", "jomashop.com")   # 상품 페이지로 확인 불가 → 연속 실패 점검 알림 제외
LISTING_HOSTS = ("nordstromrack.com",)
_listing_cache: dict = {}
SIGNAL_MAX = 5          # 남은 수량이 이 이하일 때만 '재고 임박'


def result(status=UNKNOWN, price=None, currency=None, signal=None, how="") -> dict:
    return {"status": status, "price": price, "currency": currency, "signal": signal, "how": how}


def _int(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _left(n: int) -> str | None:
    return f"Only {n} left" if 0 < n <= SIGNAL_MAX else None


def avail(raw) -> str | None:
    a = re.sub(r"[\s_\-]", "", str(raw or "").lower())
    if any(k in a for k in ("outofstock", "soldout", "discontinued")):
        return SOLD_OUT
    if any(k in a for k in ("instock", "limitedavailability", "preorder", "onlineonly", "instoreonly")):
        return AVAILABLE
    return None


def zappos_state(html: str, url: str = "") -> dict | None:
    """Zappos·6pm: 사이즈별 재고 수량이 상태 JSON 에 들어 있다. 하나라도 onHand>0 이면 구매가능."""
    tag = "window.__INITIAL_STATE__ ="
    i = html.find(tag)
    if i < 0:
        return None
    try:
        state, _ = json.JSONDecoder().raw_decode(html[i + len(tag):].lstrip())
    except ValueError:
        return None
    styles = (((state.get("product") or {}).get("detail")) or {}).get("styles") or []
    stocks = [s for st in styles for s in (st.get("stocks") or []) if isinstance(s, dict)]
    if not stocks:
        return None
    live = [s for s in stocks if _int(s.get("onHand")) > 0]
    if not live:
        return result(SOLD_OUT, how="state")
    prices = [p for p in (pp._num(s.get("price")) for s in live) if p]
    return result(AVAILABLE, min(prices) if prices else None, "USD" if prices else None,
                  _left(sum(_int(s["onHand"]) for s in live)), "state")


def amazon(html: str, url: str = "") -> dict | None:
    """아마존: 구매 상자가 있으면 구매가능, 'Currently unavailable' 이면 품절. 둘 다 없으면(캡차 등) 판정 안 함."""
    if 'id="add-to-cart-button"' in html:
        m = re.search(r'priceToPay.{0,800}?a-offscreen">\$([\d,]+(?:\.\d+)?)<', html, re.S)
        return result(AVAILABLE, pp._num(m.group(1)) if m else None, "USD" if m else None, how="amazon")
    if 'id="outOfStock"' in html or re.search(r"Currently unavailable", html):
        return result(SOLD_OUT, how="amazon")
    return None


def jsonld_group(html: str, url: str = "") -> dict | None:
    """ProductGroup/Product 가 hasVariant 로 변형마다 offers 를 갖는 구조. 하나라도 살아 있으면 구매가능."""
    offers: list = []
    stack: list = []
    for b in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            stack.append(json.loads(b))
        except ValueError:
            continue
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack.extend(x)
        elif isinstance(x, dict):
            if "@graph" in x:
                stack.append(x["@graph"])
            if isinstance(x.get("hasVariant"), list):
                for v in x["hasVariant"]:
                    o = v.get("offers") if isinstance(v, dict) else None
                    offers += o if isinstance(o, list) else [o] if o else []
    seen = [(avail(o.get("availability")), pp._num(o.get("price")), o.get("priceCurrency"))
            for o in offers if isinstance(o, dict)]
    states = {s for s, _, _ in seen if s}
    if not states:
        return None
    live = [(p, c) for s, p, c in seen if s == AVAILABLE and p]
    p, c = min(live) if live else (None, None)
    return result(AVAILABLE if AVAILABLE in states else SOLD_OUT, p, c, how="json-ld-group")


# 도메인 → 페이지 HTML 추출기. 못 읽으면 None 을 돌려 범용 파서로 넘어간다.
BY_DOMAIN = {"zappos.com": zappos_state, "6pm.com": zappos_state, "amazon.com": amazon}


def for_url(url: str):
    host = urlparse(url).netloc.lower().removeprefix("www.")
    return next((fn for d, fn in BY_DOMAIN.items() if host == d or host.endswith("." + d)), None)


def shopify(url: str) -> dict | None:
    """Shopify 공식 /products/<handle>.js. Shopify 가 아니거나 못 읽으면 None(→ 페이지 본문 경로)."""
    p = urlparse(url)
    m = re.search(r"^(.*?/products/[^/?#.]+)", p.path)
    if not m:
        return None
    st, body, _ = polite.get(urlunparse(p._replace(path=m.group(1) + ".js", query="", fragment="")),
                             accept="application/json,*/*")
    if st != 200:
        return None
    try:
        variants = json.loads(body).get("variants")
    except (ValueError, AttributeError):
        return None
    if not isinstance(variants, list) or not variants:
        return None
    live = [v for v in variants if isinstance(v, dict) and v.get("available")]
    if not live:
        return result(SOLD_OUT, how="shopify")
    cents = [v["price"] for v in live if isinstance(v.get("price"), (int, float))]
    return result(AVAILABLE, min(cents) / 100 if cents else None, None, how="shopify")   # .js 는 통화를 안 준다


def _host(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.")


def is_blind(url: str) -> bool:
    h = _host(url)
    return any(h == d or h.endswith("." + d) for d in BLIND_HOSTS)


def _listing_prices(host: str) -> dict:
    """세일 목록 페이지를 프로세스당 한 번만 읽어 {상품 경로: 현재가}. 실패해도 빈 표를 캐시한다(재시도 폭주 방지)."""
    if host not in _listing_cache:
        import parsers
        import watchlist
        prices: dict = {}
        site = next((s for s in watchlist.load() if s.domain == host), None)
        for u in (site.sale_urls if site else []):
            st, body, _ = polite.get(u)
            if st == 200 and body:
                for r in parsers.nordstrom(body, site):
                    prices[urlparse(r["url"]).path.rstrip("/")] = r["price_current"]
        _listing_cache[host] = prices
    return _listing_cache[host]


def listing(url: str) -> dict | None:
    """상품 페이지가 막힌 판매처: 세일 목록에 있으면 구매가능(+가격), 없으면 판정 불가(품절 단정 안 함)."""
    host = _host(url)
    if host not in LISTING_HOSTS:
        return None
    price = _listing_prices(host).get(urlparse(url).path.rstrip("/"))
    return result(AVAILABLE, price, "USD", how="listing") if price else result(how="listing: 목록에 없음")

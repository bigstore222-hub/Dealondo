"""Shopify 공개 상품 목록(products.json)으로 아웃렛·세일 컬렉션을 읽는다.

2026-12-04 추가. 첫 대상은 Shop Simon(shop.simon.com) 아웃렛 컬렉션.
  · 기존 watchlist 경로는 /sale·/clearance 같은 기본 주소만 시도해 전부 404 → 딜 0건이었다.
  · Shopify 스토어는 /collections/<핸들>/products.json 으로 상품·가격·정가(compare_at_price)를 공개한다.
    robots.txt 는 /collections/ 의 정렬·필터 주소만 막고 이 주소는 막지 않는다(2026-12-04 확인).
  · 한 컬렉션 250개씩 최대 MAX_PAGES 쪽만, 쪽 사이 1초 쉰다(서버 부담 최소화).

새 스토어는 SHOPIFY_STORES 에 한 줄 추가하면 된다.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request

from filter_engine import Deal

UA = "Mozilla/5.0 (compatible; DealondoBot/1.0; +https://bigstore222-hub.github.io/Dealondo)"
MAX_PAGES = 4
MIN_OFF = 40          # 이 할인율 미만은 버린다(엔진에 넘길 후보 수 줄이기)
MAX_KEEP = 20         # 스토어당 할인율 상위 N건만(딜보드가 한 스토어로 도배되지 않게)

# (가게 이름, 도메인, 컬렉션 핸들 목록)
SHOPIFY_STORES = [
    ("Shop Simon", "shop.simon.com", ["curated-outlet"]),
    # 12/09 추가: 영국 END.(한국 직배송, 통관 시 관부가세 별도 — data/platform_rules.json 'endclothing').
    #   robots.txt 가 상품·컬렉션 크롤링을 허용하고 /meta.json 기준 통화는 GBP(2026-12-09 확인).
    #   GBP 표시가는 영국 부가세(20%) 포함가라 한국 결제가는 이보다 낮을 수 있다 → 도착가는 보수적으로(높게) 잡힌다.
    ("END.", "www.endclothing.com", ["sale"]),
]
# 스토어 기본 통화(없으면 USD). products.json 에는 통화가 없어 /meta.json 으로 확인해 적는다.
STORE_CURRENCY = {"www.endclothing.com": "GBP"}
STORE_COUNTRY = {"www.endclothing.com": "GB"}
# vendor 필드가 곧 브랜드인 스토어(Shop Simon 은 vendor 가 매장명이라 제외)
VENDOR_IS_BRAND = {"www.endclothing.com"}
# 상품 태그 → 딜온도 카테고리(관세율 결정용). 모르면 비워 두고 채점 단계 추론에 맡긴다.
_TAG_CATEGORY = {"cat_high:Apparel": "premium_fashion", "cat_high:Footwear": "premium_fashion"}


def _get_json(url: str, timeout: int = 30) -> dict:
    # 12/04: robots·수집 거부·간격·차단 시 물러남은 polite 가 지킨다
    import polite
    st, body, _ = polite.get(url, timeout=timeout, accept="application/json")
    if st != 200:
        raise polite.Blocked(f"{polite.host(url)} status={st}")
    return json.loads(body)


def _brand(tags) -> str:
    if isinstance(tags, str):
        tags = [t.strip(" '\"") for t in tags.strip("[]").split(",")]
    for t in tags or []:
        if t.startswith("brand_"):
            b = t[6:].strip()
            # "Coach Outlet" · "Guess Factory" → 브랜드 사전과 맞추려고 아웃렛 꼬리표를 뗀다
            for tail in (" Outlet", " Factory"):
                if b.endswith(tail):
                    b = b[: -len(tail)]
            return b
    return ""


def _to_deal(p: dict, store: str, domain: str) -> Deal | None:
    best = None
    for v in p.get("variants") or []:
        if v.get("available") is False:
            continue
        try:
            price = float(v.get("price") or 0)
            was = float(v.get("compare_at_price") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or was <= price:
            continue
        off = (1 - price / was) * 100
        if best is None or off > best[2]:
            best = (price, was, off)
    if not best or best[2] < MIN_OFF:
        return None
    price, was, _ = best
    tags = p.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    category = next((_TAG_CATEGORY[t] for t in tags if t in _TAG_CATEGORY), "")
    img = ""
    if p.get("images"):
        img = p["images"][0].get("src") or ""
    return Deal(
        source=domain,
        source_tier="T3",
        url=f"https://{domain}/products/{p.get('handle')}",
        title=(p.get("title") or "").strip(),
        brand=_brand(p.get("tags")) or ((p.get("vendor") or "").strip() if domain in VENDOR_IS_BRAND else ""),
        image=img,
        category=category,
        currency=STORE_CURRENCY.get(domain, "USD"),
        country=STORE_COUNTRY.get(domain, "US"),   # 12/09: END. 는 영국 사이트(GBP)
        price_current=round(price, 2),
        price_list=round(was, 2),
        collection_method="api",
    )


INBOX_DIR = os.environ.get("SHOPIFY_IMPORT_DIR", "/data/shopify-inbox")
INBOX_MAX_AGE_H = 3


def _from_inbox(domain: str) -> list | None:
    """노트북 ego lite(사람이 쓰는 브라우저)가 읽어 넘긴 상품 목록. 3시간 안의 것만 쓴다.
    2026-12-04: 서버에서 바로 읽으면 "Verifying your connection" 으로 막혀서 이 경로를 기본으로 한다."""
    import sources
    # 2026-12: 맥미니 수집기는 NAS 계정 권한 때문에 laptop-drop(=SD_IMPORT_DIR) 아래 shopify/ 에 쓴다. 새 파일을 우선한다.
    paths = [os.path.join(d, f"{domain}.json") for d in (INBOX_DIR, os.path.join(sources.SD_IMPORT_DIR, "shopify"))]
    for p in sorted((p for p in paths if os.path.isfile(p)), key=os.path.getmtime, reverse=True):
        try:
            if time.time() - os.path.getmtime(p) > INBOX_MAX_AGE_H * 3600:
                return None
            with open(p, encoding="utf-8") as fh:
                return (json.load(fh) or {}).get("products") or None
        except (OSError, ValueError):
            continue
    return None


def fetch_shopify_deals() -> list[Deal]:
    out: list[Deal] = []
    for store, domain, handles in SHOPIFY_STORES:
        n_seen = 0
        inbox = _from_inbox(domain)
        if inbox:
            n_seen = len(inbox)
            for p in inbox:
                d = _to_deal(p, store, domain)
                if d:
                    out.append(d)
            print(f"[shopify] {store}: 노트북 ego lite 가 넘긴 목록 사용 ({n_seen}개)")
            handles = []                     # 서버에서 직접 읽지 않는다
        for h in handles:
            for page in range(1, MAX_PAGES + 1):
                url = f"https://{domain}/collections/{h}/products.json?limit=250&page={page}"
                try:
                    data = _get_json(url)
                except Exception as e:
                    print(f"[shopify] {domain} {h} p{page} 실패: {type(e).__name__}: {e}")
                    break
                prods = data.get("products") or []
                if not prods:
                    break
                n_seen += len(prods)
                for p in prods:
                    d = _to_deal(p, store, domain)
                    if d:
                        out.append(d)
                if len(prods) < 250:
                    break
                time.sleep(1)
        mine = [d for d in out if d.source == domain]
        others = [d for d in out if d.source != domain]
        # 같은 제목(색상만 다른 상품) 중복 제거 후 할인율 상위 MAX_KEEP 건
        uniq: dict[str, Deal] = {}
        for d in sorted(mine, key=lambda d: d.price_current / d.price_list):
            uniq.setdefault(d.title.lower(), d)
        keep = list(uniq.values())[:MAX_KEEP]
        out = others + keep
        print(f"[shopify] {store}: 상품 {n_seen}개 · {MIN_OFF}%↑ 할인 {len(mine)}건 → 상위 {len(keep)}건")
    return out


if __name__ == "__main__":
    ds = fetch_shopify_deals()
    ds.sort(key=lambda d: -(1 - d.price_current / d.price_list))
    for d in ds[:15]:
        print(f"{round((1 - d.price_current / d.price_list) * 100)}%  ${d.price_current} (${d.price_list})  [{d.brand}] {d.title[:50]}")

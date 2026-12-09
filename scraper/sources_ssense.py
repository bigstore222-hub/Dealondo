"""SSENSE 세일 목록 — 한국(en-kr) 세일 첫 페이지의 상품·세일가·정가를 읽는다.

2026-12-09 추가.
  · robots.txt: /en-kr/men/sale 같은 목록 경로는 허용, ?page= 쪽 넘김과 /api/ 는 금지 → 첫 페이지(약 120개)만 읽는다.
  · llms.txt 가 안내하는 대로 상품마다 schema.org Product JSON-LD(이름·브랜드·주소·이미지·재고)가 있고,
    같은 페이지의 Next.js 데이터에 finalPrice(세일가)·regularPrice(정가)·currency 가 있다. 둘을 productId 로 합친다.
  · 한국 설정에서도 가격은 USD. 관부가세는 결제창에서 한국 세법대로 더해진다(platform_rules 'ssense_kr' = DDP_CALCULATED).
  · 요청은 polite.get(실명 UA·robots·간격·차단 시 물러남)만 쓴다. 막히면 그 회차를 건너뛴다.
"""
from __future__ import annotations

import html
import json
import re

from filter_engine import Deal

SALE_PAGES = [
    "https://www.ssense.com/en-kr/men/sale",
    "https://www.ssense.com/en-kr/women/sale",
]
MIN_OFF = 40          # 이 할인율 미만은 버린다
MAX_KEEP = 20         # 페이지당 할인율 상위 N건

_LD = re.compile(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', re.S)
# Next.js 페이로드는 문자열 안에 한 번 이스케이프돼 있다: \"productId\":\"123\", ... \"finalPrice\":462,\"regularPrice\":1430,\"currency\":\"USD\"
_PRICE = re.compile(r'\\"productId\\":\\"(\d+)\\"[^{}]*?\\"finalPrice\\":([\d.]+),\\"regularPrice\\":([\d.]+),'
                    r'\\"currency\\":\\"([A-Z]{3})\\"')


def parse_sale_page(text: str) -> list[Deal]:
    products: dict[str, dict] = {}
    for block in _LD.findall(text):
        try:
            d = json.loads(block)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("@type") == "Product" and d.get("productID"):
            products[str(d["productID"])] = d

    prices: dict[str, tuple[float, float, str]] = {}
    for pid, final, regular, cur in _PRICE.findall(text):
        prices.setdefault(pid, (float(final), float(regular), cur))

    out: list[Deal] = []
    for pid, (final, regular, cur) in prices.items():
        p = products.get(pid)
        if not p or final <= 0 or regular <= final:
            continue
        offers = p.get("offers") or {}
        if "InStock" not in str(offers.get("availability", "InStock")):
            continue
        if (1 - final / regular) * 100 < MIN_OFF:
            continue
        brand = (p.get("brand") or {}).get("name", "") if isinstance(p.get("brand"), dict) else ""
        url = offers.get("url") or p.get("url") or ""
        if not url.startswith("https://www.ssense.com/"):
            continue
        out.append(Deal(
            source="ssense.com",
            source_tier="T3",
            url=url,
            title=html.unescape(p.get("name") or "").strip(),
            brand=html.unescape(brand).strip(),
            image=p.get("image") or "",
            category="premium_fashion",      # 디자이너 의류·신발 위주 — 관세 13%로(가방은 8%라 보수적으로 높게 잡힘)
            currency=cur,
            price_current=round(final, 2),
            price_list=round(regular, 2),
            collection_method="scrape",
        ))
    out.sort(key=lambda d: d.price_current / d.price_list)
    return out[:MAX_KEEP]


def fetch_ssense_deals() -> list[Deal]:
    import polite
    out: list[Deal] = []
    for url in SALE_PAGES:
        st, body, _ = polite.get(url, timeout=30)
        if st != 200 or not body:
            print(f"[ssense] {url} 건너뜀 (status={st})")
            continue
        got = parse_sale_page(body)
        print(f"[ssense] {url.rsplit('/', 2)[-2]} 세일 {MIN_OFF}%↑ {len(got)}건")
        out += got
    return out


if __name__ == "__main__":
    for d in fetch_ssense_deals()[:15]:
        print(f"{round((1 - d.price_current / d.price_list) * 100)}%  ${d.price_current} (${d.price_list})  [{d.brand}] {d.title[:50]}")

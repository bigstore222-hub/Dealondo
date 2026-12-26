"""db_sync.py — 딜보드(deals.json)를 Supabase 로 옮기면서 브랜드·판매처를 자동 연결한다.

.github/workflows/db_sync.yml 이 deals.json 푸시(NAS)마다 돌린다. 시크릿이 없으면 조용히 건너뛴다.

하는 일
  1) 판매처 판정  source / buy_url / 슬릭딜 sd_store 에서 쇼핑몰 도메인을 찾는다
                  (dealnews 처럼 판매처를 알 수 없으면 store_id 를 비워 둔다)
  2) 브랜드 판정  brands.py 사전(config/curation_rules.json 의 brands)으로 정식 이름을 찾는다
                  사전에 없는 무명 브랜드는 연결하지 않는다 (위키에 GOOLOO 같은 페이지가 생기지 않게)
  3) 가격 이상치  판매가가 정가의 5% 미만이면 정가를 버린다 ("1TB" → $1 같은 파싱 오류가 평균 할인율을 망치지 않게)
  4) stores · brands · deals 를 upsert, deals.json 에서 사라진 딜은 status=expired
  5) 공식몰 연결  OFFICIAL_STORES 표대로 brands.official_store_id 를 채운다 (이미 값이 있으면 건드리지 않음)

실행
  python scraper/db_sync.py deals.json             # 실제 반영 (SUPABASE_URL, SUPABASE_SERVICE_KEY 필요)
  python scraper/db_sync.py deals.json --dry-run   # DB 없이 판정 결과만 출력
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import brands as brand_dict  # noqa: E402  (config/curation_rules.json 사전)

# ---------------------------------------------------------------------------
# 판매처 사전 — 필요하면 여기에 추가
# ---------------------------------------------------------------------------
STORE_NAMES = {
    "amazon.com": "Amazon", "walmart.com": "Walmart", "nordstromrack.com": "Nordstrom Rack",
    "nordstrom.com": "Nordstrom", "bestbuy.com": "Best Buy", "ebay.com": "eBay", "6pm.com": "6pm",
    "sneakersnstuff.com": "Sneakersnstuff", "zappos.com": "Zappos", "woot.com": "Woot",
    "newegg.com": "Newegg", "samsung.com": "Samsung", "staples.com": "Staples",
    "dickssportinggoods.com": "Dick's Sporting Goods", "als.com": "Al's", "macys.com": "Macy's",
    "kohls.com": "Kohl's", "bhphotovideo.com": "B&H Photo", "crocs.com": "Crocs",
    "adidas.com": "adidas US", "nike.com": "Nike US", "target.com": "Target",
    "samsclub.com": "Sam's Club", "underarmour.com": "Under Armour US", "costco.com": "Costco",
    "saksoff5th.com": "Saks Off 5th", "ssense.com": "SSENSE", "jcrew.com": "J.Crew",
    "lululemon.com": "lululemon US", "thenorthface.com": "The North Face US", "newbalance.com": "New Balance US",
    "kroger.com": "Kroger", "loaded.com": "Loaded",
}
# 슬릭딜 sd_store 이름 → 도메인 (사전에 없는 이름은 판매처 미확인)
SD_STORE_DOMAIN = {v.lower(): k for k, v in STORE_NAMES.items()}
SD_STORE_DOMAIN.update({"woot!": "woot.com", "amazon": "amazon.com", "adidas": "adidas.com",
                        "nike": "nike.com", "under armour": "underarmour.com", "lululemon": "lululemon.com"})
# 판매처가 아닌 곳 (딜 모음 사이트)
AGGREGATORS = {"slickdeals.net", "dealnews.com", "dealsofamerica.com", "techbargains.com"}
# 브랜드 공식몰 — curation_rules.json 의 brands 정식 이름(소문자 slug) → 도메인
OFFICIAL_STORES = {
    "adidas": "adidas.com", "nike": "nike.com", "crocs": "crocs.com", "under-armour": "underarmour.com",
    "lululemon": "lululemon.com", "the-north-face": "thenorthface.com", "new-balance": "newbalance.com",
    "samsung": "samsung.com",
}
PRICE_SANITY_RATIO = 0.05
# 보드는 보통 170~290건. 이보다 훨씬 적으면 수집 실패로 보고 종료 처리를 하지 않는다
MIN_ROWS_TO_EXPIRE = 100
# 단축·변형 주소 → 대표 도메인
DOMAIN_ALIAS = {"a.co": "amazon.com", "woot!.com": "woot.com", "ebay.io": "ebay.com"}


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def norm_domain(s: str) -> str:
    s = (s or "").lower().strip()
    if "://" in s:
        s = urllib.parse.urlparse(s).netloc
    s = s.split(":")[0]
    if s.startswith("www."):
        s = s[4:]
    if s and "." not in s:          # 'slickdeals:amazon', 'techbargains:amazon' 같은 축약
        s += ".com"
    return DOMAIN_ALIAS.get(s, s)


def resolve_store(d: dict) -> str | None:
    """딜 → 판매처 도메인 (모르면 None)."""
    src = d.get("source") or ""
    cands = []
    if ":" in src:
        cands.append(src.split(":", 1)[1])
    elif "." in src:
        cands.append(src)
    cands.append(d.get("buy_url") or "")
    for c in cands:
        dom = norm_domain(c)
        if dom and dom not in AGGREGATORS:
            return dom
    sd = ((d.get("signals") or {}).get("sd_store") or "").strip().lower()
    return SD_STORE_DOMAIN.get(sd)


# brands.tech_brand() 가 돌려주는 소문자 키 → 표시 이름 (하위 제품명은 브랜드로 묶는다)
TECH_CANON = {
    "airpods": "Apple", "ipad": "Apple", "macbook": "Apple", "apple": "Apple", "galaxy": "Samsung",
    "soundcore": "Anker", "playstation": "Sony", "xbox": "Microsoft", "pixel": "Google",
    "kindle": "Amazon", "echo": "Amazon", "amazon echo": "Amazon", "fire tv": "Amazon",
    "sonicare": "Philips", "philips hue": "Philips", "roomba": "iRobot", "irobot": "iRobot", "wd": "Western Digital",
    "theragun": "Therabody", "jbl": "JBL", "lg": "LG", "hp": "HP", "dji": "DJI", "msi": "MSI", "amd": "AMD",
    "ugreen": "UGREEN", "eufy": "eufy", "tp-link": "TP-Link", "gopro": "GoPro", "hyperx": "HyperX",
    "8bitdo": "8BitDo", "benq": "BenQ", "aoc": "AOC", "de'longhi": "De'Longhi", "delonghi": "De'Longhi",
    "kitchenaid": "KitchenAid", "le creuset": "Le Creuset", "oral-b": "Oral-B", "audio-technica": "Audio-Technica",
    "arc'teryx": "Arc'teryx", "insta360": "Insta360", "om system": "OM System", "boox": "BOOX", "rei co-op": "REI Co-op",
}


def resolve_brand(d: dict) -> str | None:
    """딜 → 정식 브랜드 이름 (무명이면 None). 패션은 rules 의 brands, 전자·생활은 brands.TECH_BRANDS."""
    for text in (d.get("brand") or "", (d.get("signals") or {}).get("sd_brand") or ""):
        tier, canon = brand_dict.lookup(text)
        if tier != "unknown" and canon:
            return canon
    key = brand_dict.tech_brand("%s %s" % (d.get("brand") or "", d.get("title") or ""))
    if key:
        return TECH_CANON.get(key, key.title())
    return None


def sane_prices(d: dict) -> tuple[float | None, float | None, bool]:
    p, w = d.get("price_current"), d.get("price_list")
    try:
        p = float(p) if p is not None else None
        w = float(w) if w is not None else None
    except (TypeError, ValueError):
        return None, None, True
    if p is not None and w and p < w * PRICE_SANITY_RATIO:
        return p, None, True
    return p, w, False


def plan(deals: list[dict]) -> dict:
    stores, brands_, rows = {}, {}, []
    stat = Counter()
    for d in deals:
        if not d.get("passed_hard_filter", True) or not d.get("id"):
            stat["skip_unpublished"] += 1
            continue
        price, was, bad = sane_prices(d)
        if price is None:
            stat["skip_no_price"] += 1
            continue
        if bad:
            stat["price_suspect"] += 1
        dom = resolve_store(d)
        canon = resolve_brand(d)
        store = slugify(dom.rsplit(".", 1)[0]) if dom else None
        if dom:
            # slug 가 겹치면 한 번의 upsert 가 통째로 거부되므로 판매처는 slug 로 묶는다
            stores.setdefault(store, {"slug": store, "domain": dom,
                                      "name": STORE_NAMES.get(dom, dom.rsplit(".", 1)[0].title())})
            stat["store_ok"] += 1
        else:
            stat["store_unknown"] += 1
        if canon:
            brands_[slugify(canon)] = {"slug": slugify(canon), "name": canon}
            stat["brand_ok"] += 1
        else:
            stat["brand_unknown"] += 1
        rows.append({
            "id": str(d["id"]), "_store": store, "_brand": slugify(canon) if canon else None,
            "title": (d.get("title") or "")[:500], "url": d.get("buy_url") or d.get("url") or "",
            "price_usd": round(price, 2), "was_usd": round(was, 2) if was else None,
            "arrival_krw_est": int(d["krw_effective"]) if d.get("krw_effective") and not bad else None,
            "status": "live", "posted_at": d.get("detected_at") or datetime.now(timezone.utc).isoformat(),
        })
    return {"stores": stores, "brands": brands_, "rows": rows, "stat": stat}


# ---------------------------------------------------------------------------
# Supabase (PostgREST)
# ---------------------------------------------------------------------------
class Rest:
    def __init__(self, url: str, key: str):
        self.base = url.rstrip("/") + "/rest/v1/"
        self.h = {"apikey": key, "Authorization": "Bearer " + key, "Content-Type": "application/json"}

    def call(self, method: str, path: str, body=None, prefer: str = ""):
        h = dict(self.h)
        if prefer:
            h["Prefer"] = prefer
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            raise SystemExit("Supabase %s %s 실패 %s: %s" % (method, path.split("?")[0], e.code,
                                                           e.read().decode("utf-8", "replace")[:300]))
        return json.loads(raw) if raw.strip() else None

    def upsert(self, table: str, rows: list, conflict: str, returning: bool = False):
        out = []
        for i in range(0, len(rows), 500):
            res = self.call("POST", "%s?on_conflict=%s" % (table, conflict), rows[i:i + 500],
                            "resolution=merge-duplicates,return=" + ("representation" if returning else "minimal"))
            out.extend(res or [])
        return out


def in_list(values) -> str:
    return "in.(" + ",".join('"%s"' % str(v).replace('"', "") for v in values) + ")"


def sync(p: dict, rest: Rest) -> Counter:
    stat = Counter()
    store_id = {r["slug"]: r["id"] for r in rest.upsert("stores", list(p["stores"].values()), "slug", True)}
    brand_id = {r["slug"]: r["id"] for r in rest.upsert("brands", list(p["brands"].values()), "slug", True)}

    # 공식몰: 이번에 처음 생긴 도메인뿐 아니라 이미 DB 에 있는 몰도 확인
    need = {s: dom for s, dom in OFFICIAL_STORES.items() if s in brand_id}
    if need:
        known = rest.call("GET", "stores?select=id,domain&domain=" + urllib.parse.quote(in_list(need.values()), safe="(),\"."))
        dom_id = {r["domain"]: r["id"] for r in known or []}
        for s, dom in need.items():
            if dom in dom_id:
                rest.call("PATCH", "brands?slug=eq.%s&official_store_id=is.null" % urllib.parse.quote(s),
                          {"official_store_id": dom_id[dom]}, "return=minimal")
                stat["official_checked"] += 1

    rows = []
    for r in p["rows"]:
        r = dict(r)
        r["store_id"] = store_id.get(r.pop("_store"))
        r["brand_id"] = brand_id.get(r.pop("_brand"))
        r["expired_at"] = None
        rows.append(r)
    rest.upsert("deals", rows, "id")
    stat["deals_upserted"] = len(rows)

    current = {r["id"] for r in rows}
    live = rest.call("GET", "deals?select=id&status=eq.live&limit=10000") or []
    gone = [r["id"] for r in live if r["id"] not in current]
    # 안전장치: deals.json 이 비었거나 반쪽이면(수집 실패) 멀쩡한 딜을 한꺼번에 종료시키지 않는다
    if len(rows) < MIN_ROWS_TO_EXPIRE:
        print("::warning::보드가 %d건뿐이라 종료 처리를 건너뜀" % len(rows))
        stat["deals_expired"] = 0
        return stat
    now = datetime.now(timezone.utc).isoformat()
    for i in range(0, len(gone), 50):
        chunk = gone[i:i + 50]
        rest.call("PATCH", "deals?id=" + urllib.parse.quote(in_list(chunk), safe="(),\""),
                  {"status": "expired", "expired_at": now}, "return=minimal")
    stat["deals_expired"] = len(gone)
    return stat


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("deals_json", nargs="?", default=os.path.join(os.path.dirname(__file__), "..", "deals.json"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    with open(args.deals_json, encoding="utf-8") as f:
        board = json.load(f)
    deals = board.get("deals", []) if isinstance(board, dict) else board
    p = plan(deals)
    s = p["stat"]
    n = len(p["rows"])
    print("딜 %d건 · 판매처 확인 %d (%d%%) · 브랜드 연결 %d (%d%%) · 가격 이상 %d · 판매처 %d곳 · 브랜드 %d개"
          % (n, s["store_ok"], 100 * s["store_ok"] // max(n, 1), s["brand_ok"], 100 * s["brand_ok"] // max(n, 1),
             s["price_suspect"], len(p["stores"]), len(p["brands"])))

    if args.dry_run:
        print("판매처:", ", ".join(sorted(p["stores"])))
        print("브랜드:", ", ".join(sorted(b["name"] for b in p["brands"].values())))
        unk = Counter((d.get("source"), (d.get("signals") or {}).get("sd_store")) for d in deals if not resolve_store(d))
        print("판매처 미확인 상위:", unk.most_common(5))
        return

    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_KEY")
    if not url or not key:
        print("SUPABASE 시크릿 없음 — DB 동기화 건너뜀")
        return
    st = sync(p, Rest(url, key))
    print("DB 반영: 딜 %d건 갱신 · 종료 처리 %d건 · 공식몰 확인 %d건"
          % (st["deals_upserted"], st["deals_expired"], st["official_checked"]))


if __name__ == "__main__":
    main()

"""
notion_sync.py — 딜보드 ↔ 노션 연동 (선택 기능)

  push     deals.json 의 HOT/FLASH 딜을 노션 '딜온도 보드' DB에 올린다. 같은 URL은 새로 만들지 않고 갱신한다.
  archive  노션 '해외직구 구매 아카이브' DB를 읽어 역대 실구매가(착하 원가)를 요약 출력한다.
           개인 구매 기록이라 파일로 저장하지 않는다(공개 리포에 커밋되지 않게).

실행:
    python scraper/notion_sync.py push [--limit 20] [--dry-run]
    python scraper/notion_sync.py archive [--pages 2]

환경변수 (없으면 아무것도 하지 않고 0으로 끝난다):
    NOTION_TOKEN            노션 내부 통합(Integration) 토큰
    NOTION_DEALONDO_DB_ID   딜온도 보드 DB (push)
    NOTION_ARCHIVE_DB_ID    구매 아카이브 DB (archive)

외부 제안 코드에서 고친 점:
  · 매 실행마다 같은 딜이 새 페이지로 중복 등록되던 것 → URL로 찾아 있으면 갱신(upsert)
  · 딜등급 select 에 '🔥 핫딜 (27.5% 절약)'처럼 매번 다른 이름을 넣어 옵션이 무한히 늘던 것 → 고정 이름
  · 노션 오류 1건에 전체 실행이 죽던 것 → 건별 실패 집계, 429/5xx 재시도
  · deals.json 을 다른 스키마로 덮어써 딜보드(index.html)를 깨뜨리던 것 → 읽기만 한다
  · 플랫폼을 못 찾으면 조용히 amazon_us 로 넣던 것 → None(미분류)
  · 총지출액 0원을 '빈 값'으로 보던 것(or 연산) → None 일 때만 합산으로 보완
  · requests 의존성 → 표준 라이브러리 urllib (리포 다른 모듈과 같게)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_MAP_PATH = ROOT / "data" / "notion_schema_map.json"
DEALS_JSON = Path(os.environ.get("RADAR_WEB_JSON") or ROOT / "deals.json")
API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
PUSH_URGENCY = ("FLASH", "HOT")
GRADE_HOT, GRADE_NORMAL = "🔥 핫딜", "일반"


class NotionError(RuntimeError):
    pass


def _request(token: str, method: str, path: str, body: Optional[dict] = None, retries: int = 3) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    for attempt in range(retries + 1):
        req = urllib.request.Request(API + path, data=data, method=method, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json",
            "Notion-Version": NOTION_VERSION})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if (e.code == 429 or e.code >= 500) and attempt < retries:
                try:
                    wait = float(e.headers.get("Retry-After") or 2 ** attempt)
                except ValueError:           # HTTP-date 형식이면 기본 대기
                    wait = 2 ** attempt
                time.sleep(min(wait, 30))
                continue
            detail = e.read().decode("utf-8", "replace")[:300]
            raise NotionError(f"{method} {path} → HTTP {e.code}: {detail}") from e
        except (urllib.error.URLError, OSError, ValueError) as e:
            # URLError 외에 타임아웃·연결 끊김(OSError), 깨진 응답(JSONDecodeError=ValueError)도 재시도 후 NotionError 로
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise NotionError(f"{method} {path} → {type(e).__name__}: {getattr(e, 'reason', e)}") from e
    raise NotionError(f"{method} {path} → 재시도 초과")


# ---------------------------------------------------------------------------
# 속성 값 읽기·쓰기 (순수 함수 — 테스트 대상)
# ---------------------------------------------------------------------------
def extract_value(prop: Optional[Dict[str, Any]]) -> Any:
    """노션 속성 타입이 바뀌어도 값을 안전하게 꺼낸다."""
    if not prop:
        return None
    t = prop.get("type")
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in prop.get(t) or [])
    if t == "number":
        return prop.get("number")
    if t in ("select", "status"):
        v = prop.get(t)
        return v.get("name") if v else None
    if t == "multi_select":
        items = prop.get("multi_select") or []
        return items[0].get("name") if items else None
    if t == "formula":
        f = prop.get("formula") or {}
        return f.get(f.get("type"))
    if t == "url":
        return prop.get("url")
    if t == "date":
        d = prop.get("date")
        return d.get("start") if d else None
    return None


def resolve_schema(db_props: Dict[str, Any], aliases: Dict[str, List[str]]) -> Dict[str, Dict[str, str]]:
    """내부 키 → {actual_name, type}. 별칭 중 DB에 있는 첫 번째 것을 쓴다."""
    out = {}
    for key, names in aliases.items():
        for n in names:
            if n in db_props:
                out[key] = {"actual_name": n, "type": db_props[n]["type"]}
                break
    return out


def build_properties(resolved: Dict[str, Dict[str, str]], values: Dict[str, Any]) -> Dict[str, Any]:
    props: Dict[str, Any] = {}
    for key, value in values.items():
        if value is None or key not in resolved:
            continue
        name, t = resolved[key]["actual_name"], resolved[key]["type"]
        if t == "title":
            props[name] = {"title": [{"text": {"content": str(value)[:2000]}}]}
        elif t == "rich_text":
            props[name] = {"rich_text": [{"text": {"content": str(value)[:2000]}}]}
        elif t == "number":
            try:
                props[name] = {"number": float(value)}
            except (TypeError, ValueError):
                continue
        elif t == "select":       # 노션 select 이름엔 쉼표가 들어갈 수 없다(400)
            props[name] = {"select": {"name": str(value).replace(",", " ")[:100]}}
        elif t == "multi_select":
            props[name] = {"multi_select": [{"name": str(value).replace(",", " ")[:100]}]}
        elif t == "url":
            props[name] = {"url": str(value)}
        elif t == "date":
            props[name] = {"date": {"start": str(value)}}
        # status·formula 등은 쓰지 않는다(옵션이 미리 있어야 하거나 읽기 전용)
    return props


def deal_to_values(d: Dict[str, Any]) -> Dict[str, Any]:
    """deals.json 의 딜 1건 → 노션 내부 키 값."""
    sig = d.get("signals") or {}
    landed = sig.get("landed") or {}
    krw = d.get("krw_effective")
    total = None
    if krw is not None:
        # krw_effective 는 배대지 운임 제외값 — 배대지 경유면 운임을 더해 '총지출' 로 맞춘다
        proxy_ship = (landed.get("ship_krw") or 0) if (landed and not landed.get("direct")) else 0
        total = round(krw + proxy_ship)
    return {
        "item_name": d.get("title_kr") or d.get("title"),
        "platform": landed.get("platform") or d.get("source"),
        "category": d.get("category"),
        "currency": d.get("currency"),
        "paid_foreign": d.get("price_current"),
        "shipping_krw": landed.get("ship_krw"),
        "customs_krw": landed.get("tax_krw"),
        "total_landed_krw": total,
        "domestic_ref_krw": d.get("kr_lowest_price"),
        "deal_grade": GRADE_HOT if d.get("urgency") in PUSH_URGENCY else GRADE_NORMAL,
        "url": d.get("url"),
    }


def select_deals(deals: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    picked = [d for d in deals if d.get("passed_hard_filter") and d.get("urgency") in PUSH_URGENCY and d.get("url")]
    picked.sort(key=lambda d: d.get("score") or 0, reverse=True)
    return picked[:limit]


def normalize_archive_record(record: Dict[str, Any], schema_map: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    def _num(v):
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    raw_p = str(record.get("platform") or "").lower()
    pid = next((v for k, v in schema_map["platform_name_to_id"].items() if k.lower() in raw_p), None)
    raw_c = str(record.get("category") or "")
    # 영문 키("IT")는 단어 단위로만 맞춘다 — 'OUTFIT' 같은 글자 포함 오탐 방지
    words = raw_c.replace("/", " ").split()
    cat = next((v for k, v in schema_map["category_name_to_key"].items()
                if (k in words if k.isascii() else k in raw_c)), None)
    paid, ship, tax = _num(record.get("paid_krw")), _num(record.get("shipping_krw")), _num(record.get("customs_krw"))
    total = _num(record.get("total_landed_krw"))
    if total is None and paid is not None:
        total = paid + (ship or 0) + (tax or 0)
    if not record.get("item_name") or not total or total <= 0:
        return None
    return {"item_name": record["item_name"], "platform_id": pid, "category": cat,
            "actual_total_krw": round(total), "shipping_krw": round(ship or 0), "customs_krw": round(tax or 0),
            "purchase_date": record.get("purchase_date")}


def historical_low(records: List[Dict[str, Any]], keywords: List[str]) -> Optional[int]:
    """키워드가 '모두' 들어간 과거 구매 중 최저 총지출. 한 단어만 겹쳐도 매칭하던 오탐을 막는다."""
    toks = [k.lower() for k in keywords if len(k) >= 2]
    if not toks:
        return None
    hits = [r["actual_total_krw"] for r in records if all(t in r["item_name"].lower() for t in toks)]
    return min(hits) if hits else None


# ---------------------------------------------------------------------------
# 노션 호출
# ---------------------------------------------------------------------------
class NotionSync:
    def __init__(self, token: str, schema_map: Dict[str, Any]):
        self.token = token
        self.map = schema_map
        self._schema_cache: Dict[str, Dict[str, Dict[str, str]]] = {}

    def schema(self, db_id: str) -> Dict[str, Dict[str, str]]:
        if db_id not in self._schema_cache:
            db = _request(self.token, "GET", f"/databases/{db_id}")
            self._schema_cache[db_id] = resolve_schema(db.get("properties", {}), self.map["property_aliases"])
        return self._schema_cache[db_id]

    def find_by_url(self, db_id: str, url: str) -> Optional[str]:
        meta = self.schema(db_id).get("url")
        if not meta or meta["type"] not in ("url", "rich_text"):
            return None
        flt = {"property": meta["actual_name"], meta["type"]: {"equals": url}}
        res = _request(self.token, "POST", f"/databases/{db_id}/query", {"filter": flt, "page_size": 1})
        hits = res.get("results") or []
        return hits[0]["id"] if hits else None

    def upsert_deal(self, db_id: str, d: Dict[str, Any]) -> str:
        if "url" not in self.schema(db_id):
            # URL 속성이 없으면 중복 검사를 못 해 실행마다 같은 딜이 새로 쌓인다 → 아예 올리지 않는다
            raise NotionError("DB에 URL 속성(링크/URL/상품링크)이 없어 중복 검사 불가 — 속성 추가 필요")
        props = build_properties(self.schema(db_id), deal_to_values(d))
        if not props:
            raise NotionError("DB에 맞는 속성이 하나도 없음 — notion_schema_map.json 별칭 확인")
        page_id = self.find_by_url(db_id, d["url"])
        if page_id:
            _request(self.token, "PATCH", f"/pages/{page_id}", {"properties": props})
            return page_id
        return _request(self.token, "POST", "/pages", {"parent": {"database_id": db_id}, "properties": props})["id"]

    def fetch_archive(self, db_id: str, max_pages: int = 3) -> List[Dict[str, Any]]:
        schema = self.schema(db_id)
        out, cursor = [], None
        for _ in range(max_pages):
            body: Dict[str, Any] = {"page_size": 100}
            if cursor:
                body["start_cursor"] = cursor
            data = _request(self.token, "POST", f"/databases/{db_id}/query", body)
            for page in data.get("results", []):
                props = page.get("properties", {})
                rec = {k: extract_value(props.get(m["actual_name"])) for k, m in schema.items()}
                norm = normalize_archive_record(rec, self.map)
                if norm:
                    norm["notion_page_id"] = page["id"]
                    out.append(norm)
            if not data.get("has_more"):
                break
            cursor = data.get("next_cursor")
        return out


def _load_map() -> Dict[str, Any]:
    with open(SCHEMA_MAP_PATH, encoding="utf-8") as f:
        return json.load(f)


def cmd_push(limit: int, dry_run: bool) -> int:
    token, db_id = os.environ.get("NOTION_TOKEN", ""), os.environ.get("NOTION_DEALONDO_DB_ID", "")
    if not dry_run and (not token or not db_id):
        print("[notion] NOTION_TOKEN / NOTION_DEALONDO_DB_ID 없음 → 건너뜀")
        return 0
    try:
        deals = json.loads(DEALS_JSON.read_text(encoding="utf-8")).get("deals", [])
    except (OSError, ValueError) as e:
        print(f"[notion] {DEALS_JSON} 읽기 실패: {e}")
        return 1
    picked = select_deals(deals, limit)
    print(f"[notion] 올릴 딜 {len(picked)}건 (HOT/FLASH, 점수순 상위 {limit})")
    if dry_run:
        for d in picked:
            print("  ", json.dumps(deal_to_values(d), ensure_ascii=False))
        return 0
    sync, ok, fail = NotionSync(token, _load_map()), 0, 0
    for d in picked:
        try:
            sync.upsert_deal(db_id, d)
            ok += 1
        except Exception as e:  # 한 건 실패가 나머지 딜을 막지 않게
            fail += 1
            print(f"[notion] 실패: {(d.get('title') or '')[:40]} — {e}")
    print(f"[notion] 완료: 성공 {ok} · 실패 {fail}")
    return 1 if picked and ok == 0 else 0


def cmd_archive(pages: int) -> int:
    token, db_id = os.environ.get("NOTION_TOKEN", ""), os.environ.get("NOTION_ARCHIVE_DB_ID", "")
    if not token or not db_id:
        print("[notion] NOTION_TOKEN / NOTION_ARCHIVE_DB_ID 없음 → 건너뜀")
        return 0
    recs = NotionSync(token, _load_map()).fetch_archive(db_id, pages)
    unmatched = sum(1 for r in recs if not r["platform_id"])
    print(f"[notion] 구매 아카이브 {len(recs)}건 로드 (플랫폼 미분류 {unmatched}건)")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="딜온도 ↔ 노션 연동")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("push")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--dry-run", action="store_true")
    a = sub.add_parser("archive")
    a.add_argument("--pages", type=int, default=2)
    args = ap.parse_args(argv)
    if args.cmd == "push":
        return cmd_push(args.limit, args.dry_run)
    return cmd_archive(args.pages)


if __name__ == "__main__":
    sys.exit(main())

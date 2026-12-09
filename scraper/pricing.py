"""
pricing.py — 환율 정규화 · 관부가세 · 국내 최저가

세 가지를 담당한다:

1) **환율 정규화** — eBay는 접속 지역 때문에 KRW를, 나머지는 USD를 준다.
   통화가 섞이면 점수 비교가 어긋나므로 모든 가격을 원화로 환산해 비교한다.

2) **관부가세 계산** — 해외직구는 표시가격이 최종가가 아니다.
   목록가가 싸 보여도 관세·부가세를 더하면 국내가와 역전되는 경우가 많다.
   스펙 H2가 판정하려는 게 바로 이 지점이다.

3) **국내 최저가 조회** — 네이버 쇼핑 검색 API로 같은 상품의 국내 최저가를 가져온다.
   `krw_effective`(실질 원화가) vs `kr_lowest_price`(국내 최저가)를 비교해
   실질 절감이 5% 미만이면 H2로 탈락시킨다.

환경변수:
    NAVER_CLIENT_ID / NAVER_CLIENT_SECRET   (네이버 개발자센터, 무료·일 25,000회)
없으면 국내가 조회는 건너뛴다(H2는 비활성, 나머지는 정상 동작).
"""
from __future__ import annotations
import os, json, re, time, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone

UA = "HotdealRadar/0.1"

# ---------------------------------------------------------------------------
# 1. 환율
# ---------------------------------------------------------------------------
FX_SOURCES = [
    ("https://open.er-api.com/v6/latest/USD", lambda d: d["rates"]["KRW"]),
    ("https://api.frankfurter.app/latest?from=USD&to=KRW", lambda d: d["rates"]["KRW"]),
]
FX_FALLBACK = 1400.0          # 두 소스 모두 실패 시 보수적 기본값
_fx_cache: dict = {"rate": None, "at": 0.0}
FX_TTL_SEC = 6 * 3600         # 6시간 캐시 (환율은 자주 안 변한다)
FX_FAIL_RETRY_SEC = 300       # 조회 실패 시 5분간 재시도하지 않음(10분 루프가 딜마다 8초씩 막히지 않게)


def usd_krw(force: bool = False) -> float:
    if not force and _fx_cache["rate"] and time.time() - _fx_cache["at"] < FX_TTL_SEC:
        return _fx_cache["rate"]
    for url, pick in FX_SOURCES:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=8) as r:
                rate = float(pick(json.loads(r.read())))
            if 500 < rate < 3000:          # 상식 범위 검증
                _fx_cache.update(rate=rate, at=time.time())
                return rate
        except Exception:
            continue
    print(f"[pricing] 환율 조회 실패 → 기본값 {FX_FALLBACK} 사용")
    # 실패도 잠깐 캐시(5분) — 예전엔 실패 시 호출마다 두 소스를 다시 기다렸다
    _fx_cache.update(rate=FX_FALLBACK, at=time.time() - FX_TTL_SEC + FX_FAIL_RETRY_SEC)
    return FX_FALLBACK


# 엔화(일본 직구, 12/04 추가) — 같은 무료 API 두 곳에서 JPY→KRW. 1엔당 원.
JPY_SOURCES = [
    ("https://open.er-api.com/v6/latest/JPY", lambda d: d["rates"]["KRW"]),
    ("https://api.frankfurter.app/latest?from=JPY&to=KRW", lambda d: d["rates"]["KRW"]),
]
JPY_FALLBACK = 8.3            # 두 소스 모두 실패 시(2026-12 초 100엔≈829원)
_jpy_cache: dict = {"rate": None, "at": 0.0}


def jpy_krw(force: bool = False) -> float:
    if not force and _jpy_cache["rate"] and time.time() - _jpy_cache["at"] < FX_TTL_SEC:
        return _jpy_cache["rate"]
    for url, pick in JPY_SOURCES:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=8) as r:
                rate = float(pick(json.loads(r.read())))
            if 3 < rate < 30:              # 상식 범위(100엔 300~3000원)
                _jpy_cache.update(rate=rate, at=time.time())
                return rate
        except Exception:
            continue
    print(f"[pricing] 엔화 환율 조회 실패 → 기본값 {JPY_FALLBACK} 사용")
    return JPY_FALLBACK


# 유럽·영국·캐나다 직구(12/09, landed_cost 플랫폼 규칙 도입과 함께) — USD 기준 환율표 한 번으로 교차환율 계산.
OTHER_FX_FALLBACK = {"EUR": 1500.0, "GBP": 1750.0, "CAD": 1000.0, "AUD": 900.0}
_usd_table_cache: dict = {"rates": None, "at": 0.0, "failed_at": 0.0}


def _usd_rate_table() -> dict | None:
    if _usd_table_cache["rates"] and time.time() - _usd_table_cache["at"] < FX_TTL_SEC:
        return _usd_table_cache["rates"]
    if time.time() - _usd_table_cache["failed_at"] < FX_FAIL_RETRY_SEC:
        return None
    try:
        req = urllib.request.Request(FX_SOURCES[0][0], headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=8) as r:
            rates = json.loads(r.read())["rates"]
        _usd_table_cache.update(rates=rates, at=time.time())
        return rates
    except Exception:
        _usd_table_cache["failed_at"] = time.time()
        return None


def fx_krw(currency: str) -> float:
    """외화 1단위 → 원. USD·JPY 는 기존 함수, 그 외(EUR·GBP·CAD·AUD)는 USD 환율표로 교차 계산."""
    cur = (currency or "USD").upper()
    if cur == "KRW":
        return 1.0
    if cur == "USD":
        return usd_krw()
    if cur == "JPY":
        return jpy_krw()
    rates = _usd_rate_table()
    if rates and rates.get("KRW") and rates.get(cur):
        rate = float(rates["KRW"]) / float(rates[cur])
        if 100 < rate < 5000:              # 상식 범위 검증
            return rate
    if cur in OTHER_FX_FALLBACK:
        print(f"[pricing] {cur} 환율 조회 실패 → 기본값 {OTHER_FX_FALLBACK[cur]} 사용")
        return OTHER_FX_FALLBACK[cur]
    # 모르는 통화는 예전처럼 USD로 본다(파서는 현재 USD/KRW/JPY만 낸다)
    return usd_krw()


def to_krw(amount: float | None, currency: str) -> float | None:
    if amount is None:
        return None
    return amount * fx_krw(currency)


# ---------------------------------------------------------------------------
# 2. 관부가세 (한국 기준, 일반 통관)
# ---------------------------------------------------------------------------
# 미국発 특송은 한미FTA로 목록통관 면세한도가 USD 200, 그 외 국가는 USD 150.
# 한도를 넘으면 '전체 금액'에 과세된다(초과분만이 아니다) — 직구에서 자주 헷갈리는 지점.
DUTY_FREE_USD = {"US": 200.0, "DEFAULT": 150.0}
VAT_RATE = 0.10
# 품목별 관세율(대표값). 정확한 세율은 HS코드에 따르므로 근사치로 쓴다.
DUTY_RATES = {
    "premium_fashion": 0.13,   # 의류
    "sports_outdoor": 0.13,
    "kids": 0.13,
    "watch_misc": 0.08,
    "electronics": 0.00,       # 대부분 무관세(부가세만)
    "etc": 0.08,
}


# 무선 통신 기능이 있는 기기(전파법 대상)는 미국발이어도 목록통관 배제 → 면세한도 $150.
# 12/03: 딜 상세 페이지(deal.html)·deal_writer·filter_engine·product_page 와 같은 목록으로 맞춤(복수형 포함).
WIRELESS = re.compile(r"\b(bluetooth|wireless|earbuds?|airpods|headphones?|smart ?watch|apple watch|galaxy watch|"
                      r"pixel watch|fitbit|garmin|tws|earphones?|wi-?fi|ipads?|tablets?|kindle|macbooks?|laptops?|speakers?|"
                      r"echo dot|echo show|homepod)\b", re.I)


def landed_cost_krw(price_usd: float, category: str = "etc",
                    shipping_usd: float = 0.0, origin: str = "US", title: str = "") -> float:
    """
    관부가세·배송비를 포함한 실질 원화가.
    면세한도 이하면 세금 없이 (상품가+배송비)만.
    title(브랜드+상품명)을 주면 무선기기 여부로 면세한도를 정한다 — 딜 상세 페이지와 같은 기준.
    """
    fx = usd_krw()
    goods = price_usd + shipping_usd
    limit = DUTY_FREE_USD.get(origin, DUTY_FREE_USD["DEFAULT"])
    if origin == "US":
        if title:
            # 12/03: 예전엔 '전자제품 분류 전체'를 $150으로 봤다 → SSD·키보드처럼 무선 기능 없는 전자제품까지
            # $150으로 계산돼 페이지 표시($200)와 어긋났다. 이제 무선기기만 $150.
            if WIRELESS.search(title):
                limit = DUTY_FREE_USD["DEFAULT"]
        elif category == "electronics":
            # 상품명을 모를 때만 예전처럼 보수적으로 $150
            limit = DUTY_FREE_USD["DEFAULT"]
    if goods <= limit:
        return round(goods * fx)
    duty_rate = DUTY_RATES.get(category, DUTY_RATES["etc"])
    duty = goods * duty_rate
    vat = (goods + duty) * VAT_RATE
    return round((goods + duty + vat) * fx)


# ---------------------------------------------------------------------------
# 3. 국내 최저가 (네이버 쇼핑 검색 API)
# ---------------------------------------------------------------------------
NAVER_API = "https://openapi.naver.com/v1/search/shop.json"
_kr_cache: dict = {}
NAVER_STATS: dict = {"keys": False, "queried": 0, "matched": 0, "errors": 0, "at": ""}
_NAVER_DELAY = 0.25   # 초당 4회 이하로 제한

_TAG = re.compile(r"<[^>]+>")
_NOISE = re.compile(
    r"\b(\d+\s*(pack|ct|pk)|men'?s|women'?s|kids?|little kid|big kid|toddler|infant"
    r"|grade a|refurbished|new|sale|clearance|free shipping)\b", re.I)


def search_query(brand: str, title: str) -> str:
    """국내 검색용 질의어를 만든다. 사이즈·성별·수량 같은 노이즈를 걷어낸다."""
    t = _NOISE.sub(" ", title or "")
    t = re.sub(r"[\(\)\[\]{},/|]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    words = t.split()[:6]
    q = " ".join(words)
    if brand and brand.lower() not in q.lower():
        q = f"{brand} {q}"
    return q.strip()[:80]


def kr_lowest_price(brand: str, title: str, display: int = 10) -> float | None:
    """
    네이버 쇼핑에서 국내 최저가(원). 못 찾으면 None.
    None이면 H2 판정을 건너뛴다 — 확신 없이 탈락시키지 않는다.
    """
    # 2026-11-25: 네이버 검색 API 중 '쇼핑' 검색은 2026-07-31 종료됐다(실측: 모든 호출이 404 SE05).
    # 키가 맞아도 결과를 받을 수 없으므로 호출하지 않는다. 국내가는 상세 페이지의
    # '네이버 국내가 확인' 버튼(일반 검색 링크)으로 사용자가 직접 확인한다.
    if os.environ.get("RADAR_NAVER_SHOP_API", "off") != "on":
        NAVER_STATS["keys"] = False
        return None
    cid = re.sub(r"\s", "", os.environ.get("NAVER_CLIENT_ID") or "")
    secret = re.sub(r"\s", "", os.environ.get("NAVER_CLIENT_SECRET") or "")
    NAVER_STATS["keys"] = bool(cid and secret)
    if not (cid and secret):
        return None

    q = search_query(brand, title)
    if len(q) < 3:
        return None
    if q in _kr_cache:
        return _kr_cache[q]

    url = f"{NAVER_API}?{urllib.parse.urlencode({'query': q, 'display': display, 'sort': 'sim'})}"
    # 네이버 API는 짧은 시간에 몰아치면 429/HTTPError 를 낸다(실측: 25건 중 7건 실패).
    # 요청 사이에 간격을 둬 안정성을 높인다.
    time.sleep(_NAVER_DELAY)
    try:
        req = urllib.request.Request(url, headers={
            "X-Naver-Client-Id": cid,
            "X-Naver-Client-Secret": secret,
            "User-Agent": UA,
        })
        with urllib.request.urlopen(req, timeout=8) as r:
            items = json.loads(r.read()).get("items", [])
    except urllib.error.HTTPError as e:
        # 429(호출 초과)면 잠시 쉬고 한 번만 재시도
        if e.code == 429:
            time.sleep(1.0)
            try:
                with urllib.request.urlopen(req, timeout=8) as r:
                    items = json.loads(r.read()).get("items", [])
            except Exception:
                print(f"[pricing] 네이버 호출 초과 q={q[:40]}")
                NAVER_STATS["errors"] += 1
                return None
        else:
            try:
                body = e.read().decode("utf-8", "replace")
                j = json.loads(body)
                detail = f"{j.get('errorCode', '')} {j.get('errorMessage', '')}".strip()
            except Exception:
                detail = ""
            print(f"[pricing] 네이버 조회 실패(HTTP {e.code} {detail}) q={q[:40]}")
            NAVER_STATS["errors"] += 1
            NAVER_STATS["last_error"] = f"HTTP {e.code} {detail}".strip()[:120]
            return None
    except Exception as e:
        print(f"[pricing] 네이버 조회 실패({type(e).__name__}) q={q[:40]}")
        NAVER_STATS["errors"] += 1
        NAVER_STATS["last_error"] = type(e).__name__
        return None

    prices = []
    for it in items:
        try:
            p = float(it.get("lprice") or 0)
        except (TypeError, ValueError):
            continue
        if p > 0:
            prices.append(p)

    # 최저가 하나만 쓰면 짝퉁·부품·중고 같은 이상치에 걸린다.
    # 하위값들의 중앙값 쪽을 쓰는 게 안전하다.
    if not prices:
        _kr_cache[q] = None
        return None
    prices.sort()
    use = prices[: max(3, len(prices) // 2)]
    val = use[len(use) // 2]
    _kr_cache[q] = val
    return val


# ---------------------------------------------------------------------------
# 딜에 적용
# ---------------------------------------------------------------------------
def _platform_landed(d, cur: str) -> float | None:
    """
    플랫폼 규칙으로 krw_effective 를 계산한다. 규칙이 없는 사이트면 None(기존 식 사용).

    krw_effective 의 뜻은 그대로 지킨다: '관부가세 포함 · 배대지 배송비 제외'(deal_writer 405행 참고).
    그래서 직배송 사이트의 국제배송비(사이트에 내는 돈)는 넣고, 배대지 운임은 signals.landed 에만 적는다.
    """
    try:
        import landed_cost as LC
        pid = LC.platform_for_url(getattr(d, "url", "") or "")
        if not pid:
            return None
        rate, usd = fx_krw(cur), usd_krw()
        name = f"{getattr(d, 'brand', '') or ''} {d.title or ''}"
        cat = d.category
        if not cat:
            # 채점 전이라 카테고리가 비어 있다 → 기타(8%)로 계산되지 않게 미리 추론(값은 d 에 쓰지 않는다)
            from filter_engine import infer_category
            cat = infer_category(d)[0]
        a = LC.calculate_landed_cost(LC.DealInput(
            platform_id=pid, category=LC.tax_category(cat or "etc"),
            base_price_foreign=float(d.price_current), currency=cur.upper(),
            card_fx_rate=rate, customs_usd_fx_rate=usd, foreign_to_usd_rate=rate / usd,
            is_wireless=bool(WIRELESS.search(name))))
    except Exception as e:  # 10분 수집 루프를 절대 멈추지 않게 — 어떤 오류든 기존 식으로 폴백
        print(f"[pricing] 플랫폼 규칙 계산 실패 → 기존 식 사용: {type(e).__name__}: {e}")
        return None
    b = a["breakdown"]
    if not isinstance(getattr(d, "signals", None), dict):
        d.signals = {}
    d.signals["landed"] = {
        "platform": pid, "tax_model": a["tax_model"], "direct": a["direct_shipping"],
        "ship_krw": b["shipping_krw"], "tax_krw": b["estimated_customs_tax_krw"],
        "total_krw": b["total_landed_krw"], "duty_free": a["is_duty_free"],
        "warn": a["warnings"][:2],
    }
    return float(b["checkout_paid_krw"] + b["estimated_customs_tax_krw"]
                 + (b["shipping_krw"] if a["direct_shipping"] else 0))


def enrich(deals: list, lookup_kr: bool = True, kr_limit: int = 25) -> list:
    """
    각 딜에 krw_effective(관부가세 포함 실질 원화가)와
    kr_lowest_price(국내 최저가)를 채운다 → H2 하드필터가 실제로 작동하게 된다.

    국내가 조회는 API 쿼터를 쓰므로 점수 상위 딜에만 적용한다(kr_limit).
    """
    fx = usd_krw()
    print(f"[pricing] 환율 USD/KRW = {fx:,.1f}")

    for d in deals:
        cur = getattr(d, "currency", "USD") or "USD"
        if d.price_current is None:
            continue
        if cur.upper() == "KRW":
            # 이미 원화로 노출된 가격(eBay 한국 접속)은 세금 포함가로 본다
            d.krw_effective = d.price_current
        elif cur.upper() == "JPY":
            # 일본 직구 — 소비세 제외·직배송비·$150 면세한도 기준 (jp.landed)
            import jp
            sig = getattr(d, "signals", None) or {}
            d.krw_effective = jp.landed(d.price_current, d.url, tax_included=bool(sig.get("jp_tax_included")),
                                        category=d.category or "etc")["krw"]
        else:
            # 규칙이 있는 플랫폼(data/platform_rules.json)은 사이트별 결제·통관 구조로, 나머지는 기존 미국 근사식으로.
            plat = _platform_landed(d, cur)
            d.krw_effective = plat if plat is not None else landed_cost_krw(
                d.price_current, d.category or "etc", title=f"{getattr(d, 'brand', '') or ''} {d.title or ''}")

    if not lookup_kr:
        return deals

    # 할인율 높은 순으로 제한된 수만 국내가 조회.
    # 주의: 이 단계는 점수 계산 전이라 discount_pct 가 아직 비어 있다(예전엔 그래서 아무 25건이나 조회됐다).
    # 정가·평시가로 할인율을 직접 계산해 정렬하고, 브랜드를 모르는 잡화는 뒤로 미룬다.
    def _pct(x):
        base = getattr(x, "price_baseline", None) or getattr(x, "price_list", None)
        return (1 - x.price_current / base) * 100 if base and x.price_current and base > 0 else 0
    ranked = sorted([d for d in deals if d.price_current and (getattr(d, "currency", "USD") or "USD").upper() != "JPY"],
                    key=lambda x: (bool(getattr(x, "brand", "")), _pct(x)), reverse=True)[:kr_limit]
    hit = 0
    for d in ranked:
        kr = kr_lowest_price(d.brand, d.title)
        NAVER_STATS["queried"] += 1
        if kr:
            d.kr_lowest_price = kr
            hit += 1
            NAVER_STATS["matched"] += 1
    NAVER_STATS["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if hit:
        print(f"[pricing] 국내 최저가 조회 {hit}/{len(ranked)}건 매칭")
    return deals

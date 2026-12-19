"""
pricing.py — 환율 정규화 · 관부가세 · 도착 총액

세 가지를 담당한다:

1) **환율 정규화** — eBay는 접속 지역 때문에 KRW를, 나머지는 USD를 준다.
   통화가 섞이면 점수 비교가 어긋나므로 모든 가격을 원화로 환산해 비교한다.

2) **관부가세 계산** — 해외직구는 표시가격이 최종가가 아니다.
   목록가가 싸 보여도 관세·부가세를 더하면 국내가와 역전되는 경우가 많다.
   스펙 H2가 판정하려는 게 바로 이 지점이다.

3) **도착 총액 범위** — 몰테일 무게 요금표로 total_krw_min/max 를 채운다(landed_cost.estimate).

국내 최저가는 kr_price(다나와·에누리)가 맡는다. 네이버 쇼핑 검색 API 는 2026-07-31 종료돼 코드를 지웠다.
"""
from __future__ import annotations
import os, json, re, time, urllib.request, urllib.parse, urllib.error

import polite
from datetime import datetime, timezone

UA = polite.UA                # 연락 페이지가 있는 실명 UA(예전 "HotdealRadar/0.1" 은 누구 것인지 알 수 없었다)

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
                _fx_cache.update(rate=rate, at=time.time(), fallback=False)
                return rate
        except Exception:
            continue
    print(f"[pricing] 환율 조회 실패 → 기본값 {FX_FALLBACK} 사용")
    # 실패도 잠깐 캐시(5분) — 예전엔 실패 시 호출마다 두 소스를 다시 기다렸다
    _fx_cache.update(rate=FX_FALLBACK, at=time.time() - FX_TTL_SEC + FX_FAIL_RETRY_SEC, fallback=True)
    return FX_FALLBACK


def fx_date() -> str:
    """마지막 USD/KRW 환율을 받은 날짜(UTC, YYYY-MM-DD). 기본값을 쓰는 중이면 'fallback'. 조회 전이면 ''."""
    if _fx_cache.get("fallback"):
        return "fallback"
    if not _fx_cache["rate"]:
        return ""
    return datetime.fromtimestamp(_fx_cache["at"], timezone.utc).date().isoformat()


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


def _attach_totals(deals: list, fx: float) -> None:
    """새 총액 필드(total_krw_min/max 등)를 채운다. krw_effective 등 기존 값은 건드리지 않는다(그림자 모드).

    요금표가 비었거나 없으면(RateTableMissing) 경고만 한 번 찍고 새 필드를 비워 둔다 — 수집 루프는 계속 돈다.
    딜 하나의 계산 오류(CostError)는 그 딜에 reject_code='cost_error' 를 남기고 다음 딜로 넘어간다.
    """
    import landed_cost as LC
    now, fdate = datetime.now(timezone.utc).isoformat(timespec="seconds"), fx_date()
    for d in deals:
        if d.price_current is None:
            continue
        d.checked_at, d.fx_date = now, fdate
        try:
            e = LC.estimate(d, fx)
        except LC.RateTableMissing as ex:
            print(f"[pricing] 총액 범위 계산 생략: {ex}")
            return
        except LC.CostError as ex:
            d.reject_code = "cost_error"
            print(f"[pricing] 총액 계산 실패({d.source}): {ex}")
            continue
        if e is None:
            # 비USD·DDP·직배송 사이트: 기존 플랫폼 경로의 도착가(운임 포함)를 한 값으로 쓴다
            land = (getattr(d, "signals", None) or {}).get("landed")
            if land and land.get("total_krw") is not None:
                d.total_krw_min = d.total_krw_max = float(land["total_krw"])
                d.cost_basis = "platform"
            continue
        d.total_krw_min, d.total_krw_max = e["total_krw_min"], e["total_krw_max"]
        d.cost_basis, d.duty_free_status, d.rate_version = e["cost_basis"], e["duty_free_status"], e["rate_version"]
        d.fit_tags = sorted(set(list(getattr(d, "fit_tags", None) or []) + e["fit_tags"]))
        if LC.judge_v2_on():
            d.krw_effective = d.total_krw_max      # 새 판정: 실질 원화가 = 배대지 운임 포함 총액 상단


def enrich(deals: list) -> list:
    """각 딜에 krw_effective(관부가세 포함 실질 원화가)와 한국 도착 총액 범위(total_krw_min/max)를 채운다.

    국내 최저가는 여기서 조회하지 않는다 — 규칙 (A)가 필요할 때만 kr_price 로 조회한다(filter_engine.judge).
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
            info = jp.landed(d.price_current, d.url, tax_included=bool(sig.get("jp_tax_included")),
                             category=d.category or "etc")
            d.krw_effective = info["krw"]
            # 총액 필드(_attach_totals)는 비USD 딜을 signals.landed 로 받는다. 비워 두면 JUDGE_V2=1 에서
            # 일본 딜이 전부 cost_unavailable 로 떨어진다. 도착가(배송비·세금 포함)를 그대로 총액으로 쓴다.
            if not isinstance(getattr(d, "signals", None), dict):
                d.signals = {}
            d.signals["landed"] = {"platform": "jp", "tax_model": "JP_DIRECT", "direct": info["direct"],
                                   "ship_krw": None, "tax_krw": None, "total_krw": info["krw"],
                                   "duty_free": info["duty_free"], "warn": []}
            d.duty_free_status = "under" if info["duty_free"] else "over"
        else:
            # 규칙이 있는 플랫폼(data/platform_rules.json)은 사이트별 결제·통관 구조로, 나머지는 기존 미국 근사식으로.
            plat = _platform_landed(d, cur)
            d.krw_effective = plat if plat is not None else landed_cost_krw(
                d.price_current, d.category or "etc", title=f"{getattr(d, 'brand', '') or ''} {d.title or ''}")

    _attach_totals(deals, fx)
    return deals

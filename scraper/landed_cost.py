"""
landed_cost.py — 플랫폼별 실질 도착가(Landed Cost) 계산

pricing.landed_cost_krw 는 '미국 직구 + 배대지' 한 가지 경우만 근사한다.
이 모듈은 data/platform_rules.json 의 사이트별 규칙(세금 선결제 여부·직배송·FTA 등)을 읽어
사이트마다 다른 결제 구조를 따로 계산한다.

    결제 모델(tax_model)
      DDP_INCLUDED  표시가에 관부가세 포함 (SSENSE 한국 설정 등) → 입항 시 추가 세금 없음
      DDP_CHECKOUT  장바구니 마지막 단계에서 관부가세 합산 (Cettire 등) → 입항 시 추가 세금 없음
      DDP_CALCULATED 결제창에서 '한국 세법대로 계산한' 관부가세를 더해 선납 (SSENSE: 면세한도 이하면 0원)
                    → 세액 계산은 DDU 와 같고, 내는 시점만 결제 때
      DDU           결제는 상품가만, 국내 입항 시 관부가세 별도 납부 (End·컬티즘·미국 배대지 등)

원본(외부 제안 코드)에서 고친 점 — 왜 바꿨는지 남겨 둔다:
  1. 할인 자동 적용 금지: typical_promo_discount·auto_cart_discount 를 기본으로 곱하면
     '지금 실제로 살 수 있는 가격'이 아닌 값이 딜보드에 실린다. 호출자가 확인된 할인만 넘긴다.
  2. 배대지 경유 사이트의 '미국 내 무료배송'이 배대지 운임까지 0원으로 만들던 버그 수정.
  3. 무료배송 기준을 외화 금액끼리 비교하던 것(원화 표시가 813,000 >= 300 → 항상 무료)을 USD 환산 비교로.
  4. 과세가격은 항상 CIF(물품가+운임). 'EU 발송이면 운임 제외' 특례는 근거가 확인되지 않아 뺐다
     (운임을 넣으면 세금이 약간 높게 잡힌다 — 딜을 과장하지 않는 쪽).
  5. 무선기기(전파법 대상)는 미국발이어도 목록통관 배제 → 면세한도 $150 (기존 딜온도 규칙 유지).
  6. 개별소비세 과세표준 = 과세가격 + 관세 (개별소비세법 제8조).
  7. 규칙 파일은 한 번만 읽고 캐시. 알 수 없는 플랫폼·카테고리는 ValueError.

세율·한도는 근사치다. 정확한 세액은 HS코드·관세청 과세환율에 따른다.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, unquote, urlparse

RULES_PATH = Path(__file__).resolve().parent.parent / "data" / "platform_rules.json"

# 카테고리별 한국 관세율 · 일반통관 강제 여부 · 배대지 기본 운임
CATEGORY_TAX_RULES: Dict[str, Dict[str, Any]] = {
    "apparel_shoes": {
        "label": "의류/신발", "customs_rate": 0.13, "vat_rate": 0.10,
        "luxury_excise": False, "force_general_clearance": False, "default_proxy_krw": 18000,
    },
    "luxury_bag_watch": {
        "label": "가방/시계", "customs_rate": 0.08, "vat_rate": 0.10,
        # 과세표준 200만원 초과분에 개별소비세 20% + 교육세(개소세의 30%)
        "luxury_excise": True, "force_general_clearance": False, "default_proxy_krw": 20000,
    },
    "electronics_audio": {
        "label": "가전/음향/IT", "customs_rate": 0.00, "vat_rate": 0.10,
        "luxury_excise": False, "force_general_clearance": False, "default_proxy_krw": 18000,
    },
    "cosmetics_perfume_health": {
        "label": "향수/화장품/건기식", "customs_rate": 0.08, "vat_rate": 0.10,
        # 미국발이어도 목록통관 배제 → $150 기준
        "luxury_excise": False, "force_general_clearance": True, "default_proxy_krw": 15000,
    },
    "etc": {
        "label": "기타", "customs_rate": 0.08, "vat_rate": 0.10,
        "luxury_excise": False, "force_general_clearance": False, "default_proxy_krw": 18000,
    },
}

# filter_engine.Deal.category(스펙 3-C 라벨) → 이 모듈의 세율 카테고리
DEAL_CATEGORY_MAP = {
    "premium_fashion": "apparel_shoes",
    "sports_outdoor": "apparel_shoes",
    "kids": "apparel_shoes",
    "watch_misc": "luxury_bag_watch",
    "electronics": "electronics_audio",
    "beauty": "cosmetics_perfume_health",
    "home": "etc",
    "etc": "etc",
}

LUXURY_EXCISE_FLOOR_KRW = 2_000_000
EXCISE_RATE = 0.20
EDU_TAX_RATE = 0.30
US_WIRELESS_THRESHOLD_USD = 150.0
DUTY_FREE_NEAR_RATIO = 0.93       # 면세한도의 93% 이상이면 환율 변동 경고
HOT_SAVINGS_DUTY_FREE = 25.0      # 검증 핫딜 기준(무관세 딜)
HOT_SAVINGS_TAXED = 20.0          # 검증 핫딜 기준(관부가세 과세 딜)


REQUIRED_KEYS = ("name", "tier", "origin_region", "duty_free_threshold_usd", "tax_model", "direct_shipping")


@lru_cache(maxsize=4)
def load_rules(path: str = str(RULES_PATH)) -> Dict[str, Dict[str, Any]]:
    """규칙 파일을 읽고 필수 키를 검사한다. 프로세스당 한 번만 읽으므로 JSON 수정 후엔 수집기를 재시작해야 반영된다."""
    with open(path, "r", encoding="utf-8") as f:
        rules = json.load(f)["platforms"]
    for pid, r in rules.items():
        missing = [k for k in REQUIRED_KEYS if k not in r]
        if missing:
            raise ValueError(f"platform_rules.json: {pid} 에 필수 키 없음 {missing}")
    return rules


def platform_for_url(url: str, rules: Optional[Dict[str, Dict[str, Any]]] = None) -> Optional[str]:
    """딜 URL 호스트로 플랫폼 ID를 찾는다. 서브도메인 포함 접미사 매칭. 없으면 None."""
    u = urlparse(url or "")
    host = (u.hostname or "").lower()
    if not host:
        return None
    rules = rules if rules is not None else load_rules()
    for pid, rule in rules.items():
        for dom in rule.get("domains") or []:
            if host == dom or host.endswith("." + dom):
                return pid
    # 제휴 추적 링크(피드 상품): 쿼리에 실제 상품 주소가 들어 있다(murl·u·url 등) → 한 번만 풀어 다시 찾는다
    for vals in parse_qs(u.query).values():
        for v in vals:
            v = unquote(v)
            if v.startswith("http") and v != url:
                found = platform_for_url(v, rules)
                if found:
                    return found
    return None


def tax_category(deal_category: str) -> str:
    return DEAL_CATEGORY_MAP.get(deal_category or "etc", "etc")


@dataclass
class DealInput:
    platform_id: str
    category: str                      # CATEGORY_TAX_RULES 키
    base_price_foreign: float          # 사이트 표시가(외화) — 이미 확인된 할인가면 그대로
    currency: str                      # "USD", "EUR", "GBP", "CAD", "KRW" ...
    card_fx_rate: float                # 외화 1단위 → 카드 청구 원화
    customs_usd_fx_rate: float         # 관세청 고시환율(USD→KRW)
    foreign_to_usd_rate: float         # 외화 1단위 → USD (USD면 1.0)
    domestic_lowest_krw: Optional[int] = None   # 국내 최저가(없으면 비교 생략)
    promo_discount_rate: float = 0.0             # 확인된 추가 할인율만
    apply_auto_cart_discount: bool = False       # 장바구니 자동 할인이 지금 실제로 붙는지 확인했을 때만 True
    # 바버·스톤아일랜드 등 EU/UK 원산지(FTA 시뮬레이션용). 자동 수집(pricing.enrich)은 원산지를 모르므로
    # 켜지 않는다 — FTA 팁은 수동 입력·영수증 문구용.
    is_eu_uk_origin_brand: bool = False
    is_wireless: bool = False                    # 블루투스·와이파이 기기(미국발도 $150)
    proxy_shipping_krw: Optional[int] = None     # 배대지 운임을 무게 요금표로 구했을 때(estimate). 없으면 규칙 기본값


def _validate(deal: DealInput) -> None:
    if deal.base_price_foreign is None or deal.base_price_foreign < 0:
        raise ValueError(f"가격이 올바르지 않습니다: {deal.base_price_foreign}")
    for name in ("card_fx_rate", "customs_usd_fx_rate", "foreign_to_usd_rate"):
        if not getattr(deal, name) or getattr(deal, name) <= 0:
            raise ValueError(f"{name} 는 0보다 커야 합니다")
    if not 0 <= deal.promo_discount_rate < 1:
        raise ValueError(f"promo_discount_rate 범위 오류: {deal.promo_discount_rate}")


def calculate_landed_cost(deal: DealInput, rules: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    rules = rules if rules is not None else load_rules()
    if deal.platform_id not in rules:
        raise ValueError(f"지원하지 않는 플랫폼 ID입니다: {deal.platform_id}")
    if deal.category not in CATEGORY_TAX_RULES:
        raise ValueError(f"지원하지 않는 카테고리입니다: {deal.category}")
    _validate(deal)

    p = rules[deal.platform_id]
    c = CATEGORY_TAX_RULES[deal.category]
    warnings: list[str] = []

    # 1) 확인된 할인만 적용
    auto = p.get("auto_cart_discount", 0.0) if deal.apply_auto_cart_discount else 0.0
    discounted_foreign = deal.base_price_foreign * (1 - auto) * (1 - deal.promo_discount_rate)
    discounted_usd = discounted_foreign * deal.foreign_to_usd_rate

    # 2) 배송비
    if p["direct_shipping"]:
        free_at = p.get("free_shipping_threshold_usd")
        shipping_krw = 0 if (free_at is not None and discounted_usd >= free_at) else int(p.get("base_shipping_krw") or 0)
    else:
        # 배대지 경유: 현지 무료배송 여부와 상관없이 배대지 국제운임은 낸다
        shipping_krw = (int(deal.proxy_shipping_krw) if deal.proxy_shipping_krw is not None
                        else int(p.get("base_shipping_krw") or c["default_proxy_krw"]))

    # 3) 면세한도: 상품가(운임 제외) USD 기준
    threshold = float(p["duty_free_threshold_usd"])
    if c["force_general_clearance"] or (deal.is_wireless and p["origin_region"] == "US"):
        threshold = min(threshold, US_WIRELESS_THRESHOLD_USD)
    is_duty_free = discounted_usd <= threshold

    tax_model = p["tax_model"]
    customs_tax_krw = 0
    fta_tax_krw: Optional[int] = None

    if tax_model == "DDP_INCLUDED":
        checkout_paid_krw = round(discounted_foreign * deal.card_fx_rate)
        if is_duty_free:
            warnings.append("면세 한도 이하 상품이지만 사이트가 세금을 표시가에 포함해 받는다 — 원가가 높을 수 있음")
    elif tax_model == "DDP_CHECKOUT":
        checkout_paid_krw = round(discounted_foreign * p.get("checkout_tax_multiplier", 1.0) * deal.card_fx_rate)
        if is_duty_free and p.get("checkout_tax_multiplier", 1.0) > 1.0:
            warnings.append("면세 한도 이하인데도 결제창에서 세금이 합산될 수 있음 — 결제 직전 금액 확인")
    elif tax_model in ("DDU", "DDP_CALCULATED"):
        # DDP_CALCULATED 는 같은 세액을 결제창에서 낸다 — 합계는 같고 안내 문구(tax_payment_timing)만 다르다
        checkout_paid_krw = round(discounted_foreign * deal.card_fx_rate)
        if is_duty_free:
            if discounted_usd >= threshold * DUTY_FREE_NEAR_RATIO:
                warnings.append(f"면세 한도 임박(여유 약 ${threshold - discounted_usd:.2f}): 환율 상승·합배송 주의")
        else:
            taxable = discounted_usd * deal.customs_usd_fx_rate + shipping_krw   # CIF
            duty = taxable * c["customs_rate"]

            def _excise(base_for_excise: float) -> float:
                if not c["luxury_excise"] or base_for_excise <= LUXURY_EXCISE_FLOOR_KRW:
                    return 0.0
                excise = (base_for_excise - LUXURY_EXCISE_FLOOR_KRW) * EXCISE_RATE
                return excise * (1 + EDU_TAX_RATE)

            ex = _excise(taxable + duty)
            vat = (taxable + duty + ex) * c["vat_rate"]
            customs_tax_krw = round(duty + ex + vat)

            if p.get("fta_eligible") and deal.is_eu_uk_origin_brand and c["customs_rate"] > 0:
                ex0 = _excise(taxable)
                fta_tax_krw = round(ex0 + (taxable + ex0) * c["vat_rate"])
    else:
        raise ValueError(f"알 수 없는 tax_model: {tax_model}")

    total = checkout_paid_krw + shipping_krw + customs_tax_krw

    comparison = None
    is_hot = False
    if deal.domestic_lowest_krw and deal.domestic_lowest_krw > 0:
        savings = deal.domestic_lowest_krw - total
        rate = round(savings / deal.domestic_lowest_krw * 100, 1)
        comparison = {"domestic_lowest_krw": deal.domestic_lowest_krw, "savings_krw": savings, "savings_rate_pct": rate}
        is_hot = rate >= (HOT_SAVINGS_DUTY_FREE if is_duty_free else HOT_SAVINGS_TAXED)

    result: Dict[str, Any] = {
        "platform_id": deal.platform_id,
        "platform_name": p["name"],
        "difficulty_tier": f"Tier {p['tier']}",
        "tax_model": tax_model,
        "direct_shipping": bool(p["direct_shipping"]),
        "is_hot_deal": is_hot,
        "is_duty_free": is_duty_free,
        "clearance_type": "무관세 통관" if is_duty_free else "관부가세 과세 대상",
        "tax_payment_timing": "결제창 선납부(추가세금 0원)" if tax_model.startswith("DDP") else "국내 입항 시 별도 납부",
        "breakdown": {
            "discounted_price_foreign": round(discounted_foreign, 2),
            "currency": deal.currency,
            "checkout_paid_krw": checkout_paid_krw,
            "shipping_krw": shipping_krw,
            "estimated_customs_tax_krw": customs_tax_krw,
            "total_landed_krw": total,
        },
        "comparison": comparison,
        "fta_saving_krw": None,
        "fta_tip": None,
        "warnings": warnings,
    }
    if fta_tax_krw is not None and fta_tax_krw < customs_tax_krw:
        saved = customs_tax_krw - fta_tax_krw
        result["fta_saving_krw"] = saved
        result["fta_tip"] = (f"FTA 원산지 증명 인보이스 발급 요청 시 관세 면제로 약 {saved:,}원 추가 절약 "
                             f"(최종 체감가 {total - saved:,}원)")
    return result


# ---------------------------------------------------------------------------
# 한국 도착 총액 범위 (설계 dealondo-landed-judge 1-3)
#   미국 배대지(몰테일) 경유 USD 딜만: 무게 범위의 양 끝으로 calculate_landed_cost 를 두 번 불러 범위를 낸다.
#   비USD·DDP·직배송 사이트는 None → 호출자(pricing)가 기존 플랫폼 경로 값을 쓴다.
# ---------------------------------------------------------------------------
RATES_DIR = RULES_PATH.parent / "rates"
RATE_TABLE_PATH = RATES_DIR / "malltail_us_air.json"
CATEGORY_WEIGHT_PATH = RATES_DIR / "category_weight.json"
DUTY_FREE_LIMITS = {"default": 200.0, "list_clearance_excluded": US_WIRELESS_THRESHOLD_USD}

# 플랫폼 규칙이 없는 미국 사이트를 몰테일 경유로 계산할 때 쓰는 규칙(운임은 proxy_shipping_krw 로 넣는다)
US_PROXY_RULE = {"name": "미국 배대지(몰테일)", "tier": 1, "origin_region": "US", "duty_free_threshold_usd": 200,
                 "tax_model": "DDU", "direct_shipping": False}


def judge_v2_on() -> bool:
    """JUDGE_V2=1 이면 새 판정(총액·A/B 규칙)이 게시와 krw_effective 를 정한다. 기본 0 = 기록만(그림자 모드)."""
    return os.environ.get("JUDGE_V2", "0").strip() == "1"


class RateTableMissing(RuntimeError):
    """요금표·무게표를 읽을 수 없거나 비어 있다(운영자가 채워야 함)."""


class CostError(ValueError):
    """딜 하나의 총액을 계산할 수 없다(무게가 요금표 밖 등). 그 딜만 cost_error 로 처리한다."""


@lru_cache(maxsize=4)
def load_rate_table(path: str = str(RATE_TABLE_PATH)) -> Dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            t = json.load(f)
    except (OSError, ValueError) as e:
        raise RateTableMissing(f"요금표를 읽지 못함: {path}: {e}") from e
    br = t.get("brackets") or []
    if not br:
        raise RateTableMissing(f"요금표가 비어 있음: {path}")
    t["brackets"] = sorted(br, key=lambda b: float(b["max_lb"]))
    return t


@lru_cache(maxsize=4)
def load_category_weight(path: str = str(CATEGORY_WEIGHT_PATH)) -> Dict[str, Dict[str, float]]:
    try:
        with open(path, encoding="utf-8") as f:
            w = {k: v for k, v in json.load(f).items() if not k.startswith("_comment")}
    except (OSError, ValueError) as e:
        raise RateTableMissing(f"무게표를 읽지 못함: {path}: {e}") from e
    if "_unknown" not in w:
        raise RateTableMissing(f"무게표에 _unknown 이 없음: {path}")
    return w


def malltail_fee_usd(weight_lb: float, table: Dict[str, Any]) -> float:
    """무게(lb)를 올림해 처음 맞는 구간 요금 + 표 밖 부가요금(surcharge_usd). 마지막 구간보다 무거우면 CostError."""
    for b in table["brackets"]:
        if weight_lb <= float(b["max_lb"]):
            return float(b["fee_usd"]) + float(table.get("surcharge_usd") or 0)
    raise CostError(f"요금표 최대 {table['brackets'][-1]['max_lb']}lb 초과: {weight_lb}lb")


def duty_free_status(price_usd_min: float, price_usd_max: float, limit: float) -> str:
    if price_usd_max <= limit:
        return "under"
    if price_usd_min > limit:
        return "over"
    return "straddle"


def estimate(deal: Any, fx: float, rules: Optional[Dict[str, Dict[str, Any]]] = None,
             rate_path: str = str(RATE_TABLE_PATH), weight_path: str = str(CATEGORY_WEIGHT_PATH),
             price_usd_range: Optional[tuple] = None, list_clearance_excluded: bool = False) -> Optional[Dict[str, Any]]:
    """filter_engine.Deal(또는 같은 속성의 객체) → 총액 범위. 몰테일 경유 USD 딜이 아니면 None.

    fx 는 USD→KRW(호출자가 준다: pricing 과 서로 import 하지 않게).
    price_usd_range 는 변형별 가격처럼 가격이 범위일 때만 준다(면세 straddle 판정).
    list_clearance_excluded 는 한국 적합성 규칙(2단계)이 정한다 → 면세 기준 $150.
    """
    if (getattr(deal, "currency", "USD") or "USD").upper() != "USD" or deal.price_current is None:
        return None
    rules = rules if rules is not None else load_rules()
    pid = platform_for_url(getattr(deal, "url", "") or "", rules)
    if pid and (rules[pid]["direct_shipping"] or str(rules[pid]["tax_model"]).startswith("DDP")
                or rules[pid]["origin_region"] != "US"):
        return None
    table, weights = load_rate_table(rate_path), load_category_weight(weight_path)

    deal_cat = getattr(deal, "category", "") or ""
    if not deal_cat:
        from filter_engine import infer_category      # 채점 전엔 비어 있다(_platform_landed 와 같은 처리)
        deal_cat = infer_category(deal)[0] or ""
    unknown = deal_cat not in DEAL_CATEGORY_MAP or deal_cat == "etc"   # 분류 미상 = 분류 자체를 못 한 딜(무게표 유무와 무관)
    tax_cat = tax_category(deal_cat)

    listing = getattr(deal, "weight_lb", None)
    if listing:
        w_min = w_max = float(listing)
        basis = "listing_weight"
    else:
        w = weights.get(tax_cat) or weights["_unknown"]      # 무게표에 없는 분류는 _unknown 범위(태그는 안 붙임: 분류는 알고 있음)
        w_min, w_max = float(w["min_lb"]), float(w["max_lb"])
        basis = "category_default"

    name = f"{getattr(deal, 'brand', '') or ''} {getattr(deal, 'title', '') or ''}"
    from pricing import WIRELESS                       # 무선기기 판정 목록 하나만 쓴다(지연 import: 순환 방지)
    wireless = bool(WIRELESS.search(name))
    c = CATEGORY_TAX_RULES[tax_cat]
    limit = (DUTY_FREE_LIMITS["list_clearance_excluded"]
             if (list_clearance_excluded or wireless or c["force_general_clearance"]) else DUTY_FREE_LIMITS["default"])
    p_lo, p_hi = price_usd_range or (float(deal.price_current), float(deal.price_current))
    status = duty_free_status(float(p_lo), float(p_hi), limit)

    all_rules = dict(rules)
    all_rules.setdefault("_us_proxy", US_PROXY_RULE)
    totals = []
    try:
        for wt in (w_min, w_max):
            a = calculate_landed_cost(DealInput(
                platform_id=pid or "_us_proxy", category=tax_cat, base_price_foreign=float(deal.price_current),
                currency="USD", card_fx_rate=fx, customs_usd_fx_rate=fx, foreign_to_usd_rate=1.0,
                is_wireless=wireless, proxy_shipping_krw=round(malltail_fee_usd(wt, table) * fx)), all_rules)
            totals.append(a["breakdown"]["total_landed_krw"])
    except CostError:
        raise
    except (ValueError, KeyError, TypeError) as e:
        raise CostError(f"{type(e).__name__}: {e}") from e

    tags = []
    if unknown and basis == "category_default":
        tags.append("category_unknown")
    if status == "under" and p_hi >= limit * DUTY_FREE_NEAR_RATIO:
        tags.append("duty_free_near")
    return {"total_krw_min": float(min(totals)), "total_krw_max": float(max(totals)), "cost_basis": basis,
            "duty_free_status": status, "rate_version": f"malltail_us_air@{table.get('effective_date') or '?'}",
            "fit_tags": tags}


# ---------------------------------------------------------------------------
# 텔레그램·스레드용 '착하 원가 영수증' 문구
# ---------------------------------------------------------------------------
def _won(n: int) -> str:
    return f"{n:,}원"


def render_receipt(title: str, a: Dict[str, Any]) -> str:
    b, c = a["breakdown"], a["comparison"]
    head = "🔥 **[딜온도 검증 핫딜]" if a["is_hot_deal"] else "📦 **[딜온도 착하 원가]"
    ship_kind = "직배송" if a["direct_shipping"] else "배대지"
    lines = [
        f"{head} {title} ({a['platform_name']})**",
        f"🏷️ 난이도: {a['difficulty_tier']} | 🛂 통관: {a['clearance_type']}",
        "",
        "💰 **실질 착하 원가(Landed Cost) 역산 영수증**",
        f"• 결제가: {b['discounted_price_foreign']:,} {b['currency']} (약 {_won(b['checkout_paid_krw'])})",
        f"• 배송비: {_won(b['shipping_krw'])} ({ship_kind})",
    ]
    if a["tax_model"] == "DDP_CALCULATED" and b["estimated_customs_tax_krw"]:
        lines.append(f"• 예상 관부가세: 약 {_won(b['estimated_customs_tax_krw'])} (결제 시 함께 납부)")
    elif a["tax_model"].startswith("DDP"):
        lines.append("• 관부가세: 결제가에 포함 (입항 시 추가 납부 없음)")
    elif b["estimated_customs_tax_krw"]:
        lines.append(f"• 예상 관부가세: 약 {_won(b['estimated_customs_tax_krw'])} (입항 시 별도 납부)")
    else:
        lines.append("• 관부가세: 면세 한도 이하 0원")
    tail = f"👉 **최종 체감가: 약 {_won(b['total_landed_krw'])}**"
    if c:
        tail += f" (국내 최저가 {_won(c['domestic_lowest_krw'])} 대비 **{c['savings_rate_pct']}% 절약**)"
    lines.append(tail)
    if a.get("fta_saving_krw"):
        lines += ["", f"💡 **절세 팁:** FTA 원산지 증명 인보이스 요청 시 관세 면제로 **약 {_won(a['fta_saving_krw'])} 추가 절약** "
                      f"(최종 체감가 **{_won(b['total_landed_krw'] - a['fta_saving_krw'])}**) 가능"]
    for w in a["warnings"]:
        lines.append(f"⚠️ {w}")
    lines.append("※ 세액은 추정치 — 실제 금액은 관세청 과세환율·품목 세율에 따라 달라요")
    return "\n".join(lines)


if __name__ == "__main__":
    demo = DealInput(platform_id="endclothing", category="apparel_shoes", base_price_foreign=240.0,
                     currency="GBP", card_fx_rate=1780.0, customs_usd_fx_rate=1380.0, foreign_to_usd_rate=1.27,
                     domestic_lowest_krw=620000, promo_discount_rate=0.20, is_eu_uk_origin_brand=True)
    print(render_receipt("바버 비데일 왁스 자켓", calculate_landed_cost(demo)))

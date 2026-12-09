"""
filter_engine.py
DEAL_FILTER_SPEC.md 의 2~4단계(하드필터 / 스코어링 / 긴급도)를 코드로 옮긴 것.
소스 어댑터가 만들어 준 Deal 객체를 받아 통과/점수/등급을 매긴다.

스펙 변경 시 여기 상수만 고치면 파이프라인 전체에 반영된다.
"""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Optional
import os
import re

import brands

# 유명 브랜드 의류·잡화의 최소 할인 문턱(사용자 방침: 80%+에만 의존하지 말고 60%대도 편입).
# 프리미엄(명품)은 더 귀하므로 50%부터, 대중 유명 브랜드는 60%부터.
# 2026-11-20 운영자 큐레이션 기준으로 하향: 운영자가 고른 패션 딜의 할인율 분포가 40%대 18 · 50%대 21 · 60%대 43 ·
# 70%+ 25건 — 유명 브랜드 50%대가 한 축이었다. 프리미엄은 40%부터. 커뮤니티 검증(추천 15+·프론트페이지)이면 40%부터.
KNOWN_MIN_DISCOUNT = float(os.environ.get("RADAR_KNOWN_MIN_DISCOUNT", "50"))
PREMIUM_MIN_DISCOUNT = float(os.environ.get("RADAR_PREMIUM_MIN_DISCOUNT", "40"))
CROWD_MIN_DISCOUNT = float(os.environ.get("RADAR_CROWD_MIN_DISCOUNT", "40"))
CROWD_VOTES = int(os.environ.get("RADAR_CROWD_VOTES", "15"))

# H9: 운영자가 4주 동안 슬릭딜에서 한 번도 고르지 않은 카테고리(공구·자동차·식품·생필품·뷰티·디지털·반려동물).
#   같은 기간 슬릭딜 전체 표본에선 이런 글이 약 20%였다 → 애그리게이터 딜에서만 제외(리테일러 직접 수집은 이미 선별됨).
EXCLUDED_SD_CAT = re.compile(
    r"(?<!kitchen )\btools?\b|automotive|car care|\btires\b|motor oil|home improvement|plumbing|lawn|\bgarden|"
    r"grocer|\bfood\b(?! processor)|snacks?\b|beverages?|candy|soups|sauces|pantry|household|cleaning|laundry|"
    r"paper (products|towels)|toilet paper|health care|vitamins?|supplements?|personal care|beauty|skin ?care|"
    r"makeup|cosmetic|hair care|oral care|pharmacy|medicine|\bpets?\b|\bdogs?\b|\bcats?\b|\bbooks?\b|"
    r"\bebooks?|magazines?|movies|\bmusic\b|software|gift cards?|digital (games?|downloads?|content)|"
    r"\bapps?\b|office supplies|shooting|hunting|ammunition|firearm|"
    # 2026-11-20 표본 비교: 운영자는 안 고르는데 슬릭딜엔 많은 것 — 보안카메라·게임 타이틀·디스크·노트북/PC·폰·TV·
    # 파워스테이션·3D프린터·손전등
    r"security camera|home security|^video games$|^ps5$|^ps4$|nintendo switch$|^xbox|video game consoles|blu-?ray|"
    r"\bdvd\b|laptops?|desktop computers?|smartphones?|\btvs?\b|television|portable power station|"
    r"3d printer|flashlight", re.I)
# (12/04 이후 미사용 — 아래 us_voltage() 로 대체. 참고용으로만 남김)
US_VOLTAGE_CAT = re.compile(r"small appliances|coffee makers|espresso|tea kettle|vacuums|kitchen appliances|"
                            r"hair dryer|blender|air fryer|toaster|microwave|space heater|humidifier", re.I)
DUAL_VOLTAGE = re.compile(r"dual[- ]voltage|100\s*-\s*240|110\s*-\s*240|universal voltage|worldwide voltage|free ?volt", re.I)

# ---------------------------------------------------------------------------
# 미국 전압(120V) 판정 v2 (2026-12-04) — 운영자 기준:
#   "고전력 제품은 제외, 소형 변압기로 커버되는 건 제외하지 않는다"
#   · 고전력(가열·모터·압축기, 보통 500W↑): 헤어드라이어·히터·커피머신·에어프라이어·전자레인지·청소기·냉장고 등 → 제외
#   · 저전력 120V 기기(서브우퍼·턴테이블·공기청정기·가습기·선풍기·재봉틀 등) → 통과 + '변압기 필요' 표시
#   · 제목에 와트가 적혀 있으면 그 값으로 판단(기준 TRANSFORMER_MAX_W, 기본 500W — 시중 소형 다운트랜스 용량)
#   · 무선·충전식·USB 기기, 프리볼트 표기 제품은 전압 문제가 없으므로 판정하지 않는다
#   예전 규칙은 슬릭딜 카테고리 이름만 봐서 '압력솥·냉장고'는 놓치고 '가습기(30W)'는 막았다.
# ---------------------------------------------------------------------------
TRANSFORMER_MAX_W = int(os.environ.get("RADAR_TRANSFORMER_MAX_W", "500"))
HIGH_POWER_120V = re.compile(
    r"hair ?dryer|blow ?dryer|space heater|\bheater\b|electric fireplace|coffee maker|espresso|coffee machine|"
    r"keurig|nespresso|drip coffee|tea kettle|electric kettle|toaster|air fryer|microwave|countertop oven|"
    r"convection oven|pizza oven|induction (?:cooktop|burner|hob|cooker)|hot ?plate|rice cooker|pressure cooker|instant ?pot|multi-?cooker|"
    r"slow cooker|crock-?pot|griddle|waffle maker|panini|electric grill|smoker|sous vide|"
    r"food processor|blender|juicer|ninja creami|ice cream maker|bread maker|popcorn maker|deep fryer|"
    r"vacuum(?! insulated| sealer| seal| bags?| storage)|steam mop|carpet cleaner|shampooer|pressure washer|refrigerator|\bfreezer\b(?! bags?)|ice maker|mini fridge|"
    r"air conditioner|dehumidifier|washing machine|clothes dryer|washer (?:and|&) dryer|dishwasher|treadmill|\ba/?v receiver|\breceiver\b.*\d+\.\d[- ]channel|"
    r"small appliances|kitchen appliances|refrigerators|pressure cookers|vacuums|coffee makers", re.I)
LOW_POWER_120V = re.compile(
    r"powered subwoofer|\bsubwoofer\b|powered (?:bookshelf |studio |pa )?speakers?|studio monitors?|turntable|"
    r"record player|air purifier|humidifier|\b(?:tower|desk|box|pedestal|table) fan\b|sewing machine|"
    r"heated blanket|electric blanket|aquarium (?:pump|heater)|label maker|vacuum sealer|stand mixer", re.I)   # 스탠드믹서는 보통 250~350W
NO_MAINS = re.compile(r"cordless|battery[- ]powered|rechargeable|\busb\b|wireless (?:charger|charging)|"
                      r"\bsolar\b|hand ?held|handheld|robot (?:vacuum|mop)|\bmanual\b|stovetop|non-?electric|cast iron|"
                      r"\bpods?\b|k-?cups?|\bbeans\b|\bfilters?\b|replacement|accessor|attachments?|\bparts\b|"
                      r"\bbags?\b|insulated|tumbler|bottle|sponge|makeup|\bcover\b|\bcase\b|\bmug\b|\bcups?\b|"
                      r"\bbtu\b|propane|\bgas\b|portable blender|thermometer|sensor|organizer|\bshelf\b|frying pan|skillet|"
                      r"cookware|soundbar|sound bar", re.I)
FASHION_NO_VOLT = re.compile(r"\b(?:shoes?|sneakers?|boots?|sandals?|footwear|loafers?|apparel|clothing|jackets?|hoodies?|sweatshirts?|t-?shirts?)\b", re.I)
_WATTS = re.compile(r"(\d{3,4})\s?-?\s?w(?:att)?s?\b", re.I)


def us_voltage(deal) -> str:
    """'high'(제외) / 'low'(변압기 필요 표시) / ''(해당 없음)"""
    title = deal.title or ""
    # 12/09: 신발·의류는 전압과 무관 (호카 러닝화 세일 묶음글에 '변압기 필요'가 붙던 오류)
    if FASHION_NO_VOLT.search(title) or (deal.category or "") == "premium_fashion":
        return ""
    sdc = (getattr(deal, "signals", None) or {}).get("sd_cat") or ""
    if DUAL_VOLTAGE.search(title) or NO_MAINS.search(title):
        return ""
    high = HIGH_POWER_120V.search(title) or HIGH_POWER_120V.search(sdc)
    low = LOW_POWER_120V.search(title)
    if not (high or low):
        return ""
    w = [int(x) for x in _WATTS.findall(title)]
    if high and not low:
        # 와트가 적혀 있고 소형 변압기 용량 안이면 통과(예: 350W 스탠드믹서). 적혀 있지 않으면 고전력으로 본다
        return "low" if (w and max(w) <= TRANSFORMER_MAX_W) else "high"
    # 저전력 기기라도 제목 와트가 변압기 용량을 넘으면 제외(예: 1000W RMS 서브우퍼 앰프)
    return "high" if (w and max(w) > TRANSFORMER_MAX_W * 2) else "low"
EXCLUDED_TITLE = re.compile(
    r"kindle edition|\bebook\b|digital (code|download|delivery)|gift card|\bsubscription\b|"
    r"\b(dewalt|milwaukee|ryobi|makita|craftsman|husky|kobalt|bosch tools?|hart)\b|impact driver|drill bit|"
    r"socket set|\bsander\b|circular saw|motor oil|wiper blade|\btires?\b|dog food|cat litter|cat food|"
    r"toilet paper|paper towels?|laundry detergent|dish soap|protein (bar|powder)|vitamin|supplement", re.I)
AGGREGATOR_SOURCES = ("slickdeals", "dealnews", "dealsofamerica", "techbargains", "woot")

# 발행 최소 실질 할인(H8). 이 미만은 카테고리 불문 '핫딜'이 아니다.
# 예외: 강한 코드딜(50%+)·큐레이션 유명브랜드·역대최저가.
# 사용자 방침: 5~20%대 저할인 잡음을 근본 차단.
MIN_PUBLISH_DISCOUNT = float(os.environ.get("RADAR_MIN_PUBLISH_DISCOUNT", "25"))

# 편집자가 딜을 엄선하는 '큐레이션 애그리게이터'. 이런 곳의 유명 브랜드 딜은
# 할인율 표기가 없어도(제목이 "for $X" 형태) 신뢰할 만하므로 할인 문턱을 면제하고
# 최소 점수를 보장한다. 단 유명 브랜드 요건은 유지(패션은 여전히 유명 브랜드만).
CURATED_SOURCES = {"dealnews", "techbargains"}
CURATED_FLOOR = int(os.environ.get("RADAR_CURATED_FLOOR", "55"))

# 커뮤니티 투표(슬릭딜 Thumb Score)가 이 값 이상이면 crowd-검증 핫딜로 보고 점수 하한 부여.
VOTE_FLOOR_MIN = int(os.environ.get("RADAR_VOTE_FLOOR_MIN", "30"))


# 슬릭딜 Hot Deals 초기 반응 기준(시간당 추천 증가). 처음 값은 경험치 — deals.json 의 signals 로 보정해 간다.
SD_RISE_VEL = float(os.environ.get("RADAR_SD_RISE_VEL", "12"))      # 급상승
SD_SURGE_VEL = float(os.environ.get("RADAR_SD_SURGE_VEL", "30"))    # 폭발
SD_RISE_MIN_VOTES = int(os.environ.get("RADAR_SD_RISE_MIN_VOTES", "5"))
SD_RISE_MAX_AGE_MIN = int(os.environ.get("RADAR_SD_RISE_MAX_AGE_MIN", "180"))


def sd_rising(deal) -> str:
    """'surge' / 'rise' / '' — 올라온 지 3시간 안에 추천이 빠르게 붙는 슬릭딜 글인가."""
    s = getattr(deal, "signals", None) or {}
    if not s.get("sd_hot_origin"):
        return ""
    v, votes, age = s.get("sd_velocity") or 0, s.get("sd_votes") or 0, s.get("sd_age_min") or 9999
    if votes < SD_RISE_MIN_VOTES or age > SD_RISE_MAX_AGE_MIN:
        return ""
    if v >= SD_SURGE_VEL:
        return "surge"
    if v >= SD_RISE_VEL:
        return "rise"
    return ""


def is_curated(deal: Deal) -> bool:
    # source가 "techbargains:amazon" 처럼 벤더가 붙는 경우가 있어 접두 매칭한다.
    src = getattr(deal, "source", "")
    return any(src == c or src.startswith(c + ":") for c in CURATED_SOURCES)


# ---------------------------------------------------------------------------
# 데이터 모델 — 스펙 "구현 시 데이터 요구사항" 체크리스트와 1:1 대응
# ---------------------------------------------------------------------------
@dataclass
class Deal:
    source: str                       # 예: "dealsofamerica", "slickdeals_api", "nordstromrack"
    source_tier: str                  # "T1" / "T2" / "T3"
    url: str
    title: str
    brand: str = ""
    category: str = ""                # 스펙 3-C 카테고리 라벨
    image: str = ""                   # 상품 썸네일 URL (딜보드 표시용)

    price_current: Optional[float] = None
    price_list: Optional[float] = None       # 리테일러 표기 정가
    price_baseline: Optional[float] = None    # 가격 히스토리 평시가 (없으면 price_list 대체)
    price_alltime_low: Optional[float] = None
    # 사이트별 표시 통화. eBay는 한국 접속 시 KRW로 준다.
    # 할인율은 같은 통화끼리 계산하므로 영향 없지만,
    # H2(국내가 역전) 판정은 원화로 환산해야 하므로 이 값이 필요하다.
    currency: str = "USD"
    # 나라 — "US"(미국 직구, 기본) / "JP"(일본 직구, 12/04 추가). JP 는 jp.score() 가 따로 채점한다.
    country: str = "US"

    coupon_code: str = ""
    coupon_stackable: bool = False
    off_season: bool = False          # 역시즌 여부
    free_gift: bool = False           # 사은품/증정

    community_votes: Optional[int] = None     # Slickdeals
    rating: Optional[float] = None            # Amazon 등 평점
    review_count: Optional[int] = None

    ships_to_kr: bool = True
    forwarding_ok: bool = True        # 배대지 가능 여부
    krw_effective: Optional[float] = None     # 관부가세+배송비 포함 실질 원화가
    kr_lowest_price: Optional[float] = None   # 국내 최저가 (H2 판정용)

    stock_status: str = "in_stock"    # in_stock / low / out_of_stock
    is_refurbished: bool = False
    expires_at: Optional[str] = None

    collection_method: str = "scrape"  # api / rss / scrape / manual_input
    frontpage: bool = False            # Slickdeals Frontpage 진입 여부
    # 이 딜의 근거가 된 코드의 성격 (public / welcome / personal / unknown)
    code_kind: str = ""

    # 파이프라인이 채우는 필드
    brand_tier: str = ""               # premium / known / unknown (스코어링이 채움)
    buy_url: str = ""                  # 제휴 추적이 붙은 구매 링크 (원본 url은 보존)
    discount_pct: Optional[float] = None
    score: int = 0
    score_breakdown: dict = field(default_factory=dict)
    passed_hard_filter: bool = False
    reject_reason: str = ""
    urgency: str = ""                  # FLASH / HOT / STEADY / (미발행)
    # detected_at = 이 딜을 '처음 관측한 시각'(store.apply_first_seen 이 채움).
    #   재수집돼도 갱신되지 않으므로 최신순 정렬·신선도 판단의 기준이 된다.
    detected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_seen: str = ""                # 마지막으로 관측한 시각(딜보드 활성 유지 판단용)
    posted_at: str = ""                # 원 출처(슬릭딜 Hot Deals 등)에 글이 올라온 시각
    # 판정 보조 신호: sd_velocity(시간당 추천 증가), sd_gain, sd_age_min, sd_feeds, reddit_low 등
    signals: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 할인율 계산 — 스펙: 평시가(price_baseline) 대비. 없으면 표기정가로 폴백.
# ---------------------------------------------------------------------------
def compute_discount_pct(deal: Deal) -> Optional[float]:
    base = deal.price_baseline or deal.price_list
    if not base or not deal.price_current or base <= 0:
        return None
    pct = (1 - deal.price_current / base) * 100
    return round(max(pct, 0.0), 1)


# ---------------------------------------------------------------------------
# 2단계. 하드필터 — 하나라도 걸리면 탈락 (H1~H5)
# ---------------------------------------------------------------------------
def hard_filter(deal: Deal) -> tuple[bool, str]:
    # H1: 한국 직배송 불가 + 배대지 불가
    if not deal.ships_to_kr and not deal.forwarding_ok:
        return False, "H1: 한국 직배송/배대지 모두 불가"

    # H2: 관부가세 포함 국내가 역전 (국내 최저가 대비 5% 미만 절감)
    if deal.krw_effective and deal.kr_lowest_price:
        saving = 1 - (deal.krw_effective / deal.kr_lowest_price)
        if saving < 0.05:
            return False, f"H2: 국내가 대비 실질 절감 {saving*100:.1f}% (<5%)"

    # H3: 노브랜드/무명 셀러
    if deal.community_votes is not None and deal.community_votes < 0:
        return False, "H3: Slickdeals 커뮤니티 투표 음수"
    if deal.rating is not None and deal.rating < 4.0:
        return False, f"H3: 평점 {deal.rating} < 4.0"
    if deal.review_count is not None and deal.review_count < 50:
        return False, f"H3: 리뷰 {deal.review_count}개 < 50"

    # H4: 만료/품절
    if deal.stock_status == "out_of_stock":
        return False, "H4: 품절"
    if deal.expires_at:
        try:
            exp = datetime.fromisoformat(deal.expires_at.replace("Z", "+00:00"))
            if exp < datetime.now(timezone.utc):
                return False, "H4: 만료됨"
        except ValueError:
            pass

    # H5: 리퍼/중고 (단, 리퍼 명시 + 60% 이상 할인은 예외 통과)
    # 파서가 is_refurbished를 못 채운 경우가 많다(슬릭딜 RSS 등). 제목에서도 감지한다.
    #   예) "(Used) Backbone Mobile Gaming Controller" → 중고. 8% 할인이면 배제.
    #   'used'는 "(used" 형태로만 잡아 'widely used' 같은 오탐을 피한다.
    _t = (deal.title or "").lower()
    _is_used = deal.is_refurbished or bool(re.search(
        r"\brefurbished\b|\brenewed\b|\bopen[- ]?box\b|\bpre-?owned\b|\(used\b", _t))
    if _is_used:
        pct = deal.discount_pct if deal.discount_pct is not None else compute_discount_pct(deal)
        # 2026-11-20: 알려진 브랜드의 공식 리퍼(시티즌·보스·소니·에이서 등)는 40%부터 — 운영자가 자주 고른 유형
        known = brands.tier(deal.brand) != "unknown" or bool(brands.tech_brand(f"{deal.brand} {deal.title}"))
        floor_ = 40 if known else 60
        if not (pct and pct >= floor_):
            return False, f"H5: 리퍼/중고 ({floor_}% 미만 할인)"

    # H6: 신규가입·개인 전용 코드에 기반한 딜은 발행하지 않는다.
    #
    # 실측에서 발견: 아웃넷 환영 메일이 "70% 세일" 문구를 품고 있어
    # 코드를 제외했는데도 70% 딜로 발행됐다.
    # 환영 메일의 할인 문구는 가입 유도용이라 실제 진행 중인 세일이라는 보장이 없고,
    # 제목도 딜 내용을 설명하지 않는다("...에 오신 것을 환영합니다").
    # 진짜 세일이면 별도 프로모션 메일이 따로 온다.
    if deal.code_kind in ("welcome", "personal"):
        return False, f"H6: {'신규가입' if deal.code_kind == 'welcome' else '개인'} 전용 (공유 불가)"

    # H7: 의류·잡화·시계 = "유명 브랜드 + 충분한 할인"만.
    #
    # 사용자 방침(고도화): 패션·잡화는 유명 브랜드 위주로 구성한다.
    #   - 무명 브랜드는 할인율이 아무리 높아도 제외(예전 85% 예외 폐지 → Adornia류 배제).
    #   - 유명 브랜드는 할인 문턱을 60%까지 낮춰 폭넓게 담는다(프리미엄은 50%).
    #     → "흔치 않은 80%+"에만 의존하지 않고 60%대 유명 브랜드 딜을 적극 편입.
    # 전자제품(electronics)·기타(etc)는 이 게이트를 적용하지 않는다(브랜드 무관).
    # 공개 결제창 코드가 붙은 유명 브랜드 딜은 할인 문턱을 면제(코드가 값이므로).
    if deal.category in brands.BRAND_GATED_CATEGORIES:
        t = brands.tier(deal.brand)
        if t == "unknown" and brands.tech_brand(f"{deal.brand} {deal.title}"):
            t = "known"            # 오우라·하이퍼엑스 같은 테크 브랜드가 잡화 카테고리로 분류된 경우
        _sdc = (deal.signals or {}).get("sd_cat") or ""
        if t == "unknown" and deal.category == "kids" and re.search(r"toy|lego|puzzle|game", _sdc + " " + (deal.title or ""), re.I):
            # 2026-11-20: 운영자는 무명이라도 50%+ 아마존 장난감(자석 블록·기차 세트·그림판)을 자주 골랐다
            pct = deal.discount_pct if deal.discount_pct is not None else compute_discount_pct(deal)
            if pct and pct >= 50:
                t = "toy"
        if t == "unknown":
            return False, f"H7: 무명 브랜드({deal.brand or '미상'}) — 의류·잡화는 유명 브랜드만"
        floor = PREMIUM_MIN_DISCOUNT if t == "premium" else (50 if t == "toy" else KNOWN_MIN_DISCOUNT)
        if (deal.community_votes or 0) >= CROWD_VOTES or deal.frontpage:
            floor = min(floor, CROWD_MIN_DISCOUNT)
        # '강한 코드딜'(공개코드+50%↑) 과 큐레이션 소스(DealNews)만 할인 문턱 면제.
        # 20% 코드 딜은 면제 대상이 아니므로 유명 브랜드 최소 할인(60%)을 그대로 적용받는다.
        if not strong_code_deal(deal) and not is_curated(deal) and not sd_rising(deal):
            pct = deal.discount_pct if deal.discount_pct is not None else compute_discount_pct(deal)
            if not (pct and pct >= floor):
                return False, (f"H7: {deal.brand} 할인 {pct or 0:.0f}% < {floor:.0f}% "
                               f"(유명 브랜드 최소 할인)")

    # H9: 애그리게이터 딜 중 운영자가 고르지 않는 카테고리
    src = (deal.source or "").lower()
    if any(src.startswith(a) for a in AGGREGATOR_SOURCES):
        sdc = (deal.signals or {}).get("sd_cat") or ""
        if (sdc and EXCLUDED_SD_CAT.search(sdc)) or EXCLUDED_TITLE.search(deal.title or ""):
            return False, f"H9: 직구 큐레이션 제외 카테고리({sdc or '제목'})"

    # H12: 미국 전압(120V) 고전력 기기 — 모든 수집 경로에 적용 (12/04, 예전 H9 카테고리 규칙 대체)
    #   저전력 120V 기기는 통과시키고 signals.volt='low' 로 '소형 변압기 필요' 표시만 붙인다
    v = us_voltage(deal)
    if v:
        deal.signals = dict(deal.signals or {})
        deal.signals["volt"] = v
    if v == "high":
        return False, "H12: 미국 전압(120V) 고전력 기기 — 소형 변압기로 감당 어려움"

    # H11: 미국 통신사 신규 개통·요금제 조건 딜(Metro·Visible 등) — 한국에서 쓸 수 없다 (12/04)
    if re.search(r"new lines?\b|\bactivation\b|metro by t-mobile|boost mobile|\bvisible\b|mint mobile|"
                 r"straight talk|tracfone|cricket wireless|total wireless", deal.title or "", re.I) \
            or re.search(r"prepaid phones", (deal.signals or {}).get("sd_cat") or "", re.I):
        return False, "H11: 미국 통신사 개통·요금제 조건 딜"

    # H10: 배대지 배송비보다 싼 단품 (12/04) — 알림 게이트 G4 와 같은 기준을 딜보드에도 적용.
    #   $10 미만은 할인 80%↑, 알려진 브랜드는 60%↑만 남긴다(아디다스 헤어밴드·레고 소품 등은 통과).
    #   예) 크리스마스 포장지 $5.99(무명, 50%) → 제외
    p = deal.price_current
    if p is not None and 0 < p < LOW_PRICE_BOARD and (deal.currency or "USD") == "USD":
        pct = deal.discount_pct if deal.discount_pct is not None else compute_discount_pct(deal)
        known = brands.tier(deal.brand) != "unknown" or bool(brands.tech_brand(f"{deal.brand} {deal.title}"))
        if not (pct and (pct >= 80 or (known and pct >= 60))):
            return False, f"H10: ${p:.2f} 단품 — 배대지 배송비 대비 실익 적음"

    # H8: 사실상 할인이 없는 딜은 '핫딜'이 아니다 — 근본 배제.
    #   사용자 방침: "이딴 허접한 할인율(5%·8%·20%)을 딜이라고 올리지 마라."
    #   원인이던 슬릭딜 '투표만 높은 저할인' 잡동사니(세제 5%, 중고 컨트롤러 8%)를
    #   점수 하한이 끌어올리기 전에 하드필터 단계에서 차단한다.
    #   예외 — 강한 코드딜(공개코드 50%+) / 큐레이션 유명브랜드 / 역대최저가 갱신.
    if not strong_code_deal(deal) and not is_curated(deal) and not sd_rising(deal):
        pct = deal.discount_pct if deal.discount_pct is not None else compute_discount_pct(deal)
        at_low = bool(deal.price_alltime_low and deal.price_current
                      and deal.price_current <= deal.price_alltime_low)
        if not at_low and not (pct and pct >= MIN_PUBLISH_DISCOUNT):
            return False, f"H8: 할인 {pct or 0:.0f}% < {MIN_PUBLISH_DISCOUNT:.0f}% (허접 할인 제외)"

    return True, ""


def has_public_code(deal: Deal) -> bool:
    """공유 가능한(공개) 결제창 프로모션 코드가 붙은 딜인가."""
    return bool(getattr(deal, "coupon_code", "") and deal.code_kind == "public")


# 코드딜이 '핫딜 대접'(문턱 면제 + HOT 하한)을 받으려면 필요한 최소 실질 할인.
# 20% 코드(eBay FIRSTBELL20 류)까지 핫딜로 밀어올려 잡음이 심했다 → 실질 할인이 커야 한다.
CODE_DEAL_MIN_DISCOUNT = float(os.environ.get("RADAR_CODE_DEAL_MIN_DISCOUNT", "50"))


def strong_code_deal(deal: Deal) -> bool:
    """공개 코드 + 실질 할인 50%↑ 이면서, 코드딜 등급이 B 이상인 딜만 핫딜로 인정한다(12/04)."""
    return code_deal_grade(deal)[0] in ("A+", "A", "B")


# ---------------------------------------------------------------------------
# 코드딜 등급 (2026-12-04)
#   예전: '공개코드 + 50%↑' 이면 브랜드·반응과 무관하게 75점(HOT) 하한
#     → 무명 아마존 브랜드 코드딜(정가 부풀림 흔함: 베개·포장지·속옷 6팩)이 폴로·리바이스 위로 올라왔다.
#   지금: 코드 적용 후 할인율 + '누가 검증했나'(브랜드 사전 / 미국 커뮤니티 추천) + 직구 적합성으로 등급을 매긴다.
#     A+ 하한 86(급처) : 알려진 브랜드 + 커뮤니티 강한 반응 + 60%↑ + 면세 가격대($15~한도)
#     A  하한 76(핫딜) : 알려진 브랜드 + (커뮤니티 반응 또는 65%↑)  /  무명이라도 커뮤니티 강한 반응 + 면세 가격대
#     B  하한 62       : 알려진 브랜드 또는 커뮤니티 반응 중 하나 — 브랜드 게이트·저할인 컷은 면제
#     C  상한 64       : 무명 + 반응 없음(정가 부풀림 의심) — 핫딜로 올리지 않는다
#     제외 : 특정 계정·신규 회선·회원 전용 코드, 배대지 항공 제한품(점프스타터·보조배터리), 디지털 코드 — 하한 없음, 상한 64
#   A+·A 라도 $15 미만이면 한 단계 내린다(배대지 배송비가 할인액보다 큼).
# ---------------------------------------------------------------------------
CODE_FLOORS = {"A+": int(os.environ.get("RADAR_CODE_FLOOR_APLUS", "86")),
               "A": int(os.environ.get("RADAR_CODE_FLOOR_A", "76")),
               "B": int(os.environ.get("RADAR_CODE_FLOOR_B", "62"))}
CODE_CAP_UNVERIFIED = int(os.environ.get("RADAR_CODE_CAP_UNVERIFIED", "64"))   # C·제외 코드딜 점수 상한(괜찮은 딜까지만)
CODE_CROWD_STRONG = int(os.environ.get("RADAR_CODE_CROWD_STRONG", "40"))   # 추천 수
CODE_CROWD_OK = int(os.environ.get("RADAR_CODE_CROWD_OK", "15"))
_CODE_TARGETED = re.compile(r"select acc(?:oun)?ts?|new (?:lines?|customers?|members?|subscribers?)|"
                            r"\b(?:sam's club|costco|prime|walmart\+|plus|my best buy) members?\b|members?\s*:|"
                            r"\bin-?store\b|prepaid|activation|student", re.I)   # [AC](=클립 쿠폰 적용가)는 누구나 쓸 수 있어 제외 대상 아님
_CODE_NOSHIP = re.compile(r"jump starter|power ?bank|portable charger|battery pack|power station|lithium|\d{4,6}\s?mah", re.I)
_CODE_DIGITAL = re.compile(r"\bpcdd\b|steam code|digital code|streaming service|\bsubscription\b|gift card|\be-?gift\b", re.I)


def code_deal_grade(deal: Deal) -> tuple[str, str]:
    """(등급, 사유). 등급: 'A+'·'A'·'B'·'C'·'' ('' = 코드딜 아님 또는 제외 대상)"""
    if not has_public_code(deal):
        return "", ""
    pct = deal.discount_pct if deal.discount_pct is not None else compute_discount_pct(deal)
    title = deal.title or ""
    if _CODE_TARGETED.search(title):
        return "", "특정 계정·회원 전용 코드"
    if _CODE_NOSHIP.search(title):
        return "", "배대지 항공 제한품(배터리)"
    if _CODE_DIGITAL.search(title):
        return "", "디지털·구독 코드"
    if not (pct and pct >= CODE_DEAL_MIN_DISCOUNT):
        return "", f"코드 적용 후 {pct or 0:.0f}%"
    sig = deal.signals or {}
    votes = max(deal.community_votes or 0, sig.get("sd_votes") or 0)
    vel = sig.get("sd_velocity") or 0
    # 추천 속도만 빠른 초기 글(예: 베개 51분에 22표)은 '강한 반응'으로 보지 않는다 — 절대 추천 수가 받쳐줘야 함
    strong = votes >= CODE_CROWD_STRONG or (vel >= 20 and votes >= 30) or (deal.frontpage and votes >= 25)
    crowd = strong or votes >= CODE_CROWD_OK or vel >= 10 or deal.frontpage
    brand_ok = brands.tier(deal.brand) != "unknown" or bool(brands.tech_brand(f"{deal.brand} {title}"))
    p = deal.price_current or 0
    limit = 150 if _WIRELESS_FE.search(f"{deal.brand} {title}") else 200
    band = 15 <= p <= limit
    if brand_ok and strong and pct >= 60 and band:
        g = "A+"
    elif (brand_ok and (crowd or pct >= 65)) or (strong and band):
        g = "A"
    elif brand_ok or crowd:
        g = "B"
    else:
        g = "C"
    if g in ("A+", "A") and p < 15:
        g = "A" if g == "A+" else "B"
    # 무명 브랜드의 홈·생활용품은 정가 부풀림 + 부피 큰 물건(베개·담요)이 많다 → 최대 B
    if g in ("A+", "A") and not brand_ok and deal.category in ("home", "etc"):
        g = "B"
    why = [f"코드 적용 후 {pct:.0f}%", "알려진 브랜드" if brand_ok else "무명 브랜드"]
    if votes:
        why.append(f"미국 커뮤니티 추천 {votes}")
    elif not crowd:
        why.append("커뮤니티 반응 없음")
    if not band:
        why.append(f"${p:g} — {'배송비 비중 큼' if p < 15 else '면세한도 초과'}")
    return g, " · ".join(why)


# ---------------------------------------------------------------------------
# 3단계. 스코어링 (100점 만점)
# ---------------------------------------------------------------------------

# 3-C 카테고리 가중치 — 브랜드 키워드로 카테고리 자동 추정할 때도 사용
CATEGORY_SCORES = {
    "premium_fashion": 20,   # Polo RL, Burberry, Theory, Tommy, UGG, North Face ...
    "sports_outdoor": 17,    # Nike, Adidas, NB, Columbia, Oakley, REI ...
    "electronics": 15,
    "kids": 15,
    "watch_misc": 15,        # 2026-11-20 10→15: 운영자 선별 딜의 18%가 가방·시계·잡화(시티즌·샘소나이트·펠리컨)
    "home": 8,               # 주방·홈·가구 (해외직구 인기 분야, 브랜드 무관)
    "etc": 5,
}

CATEGORY_KEYWORDS = {
    # 프리미엄 패션(20점) — 4년 실측 최다 카테고리 + 리테일러에서 실제 관측된 브랜드
    "premium_fashion": [
        "polo", "ralph lauren", "burberry", "theory", "tommy", "ugg",
        "north face", "the row", "maison margiela", "margiela", "lemaire", "max mara",
        "thom browne", "zadig", "kate spade", "michael kors", "coach", "marc jacobs",
        "vince camuto", "versace", "versus versace", "steve madden", "sam edelman",
        "cole haan", "calvin klein", "hugo boss", "lacoste", "diesel", "dkny",
        "club monaco", "j.crew", "jcrew", "madewell", "banana republic", "everlane",
        "acne studios", "ganni", "sandro", "maje", "reiss", "allsaints", "ted baker",
        "brooks brothers", "eileen fisher", "vince", "rag & bone", "rag-bone",
        "helmut lang", "alexander wang", "self-portrait", "stuart weitzman",
        "jimmy choo", "salvatore ferragamo", "ferragamo", "tory burch", "longchamp",
        "furla", "mulberry", "bally", "paul smith", "aquatalia", "naot", "ecco",
        "clarks", "birkenstock", "dr. martens", "frye", "loeffler randall",
        # 실측에서 '기타'로 잘못 분류돼 탈락했던 브랜드들 (2026-07 보완)
        "free people", "7 for all mankind", "blanknyc", "boss", "alexia admor",
        "mia", "vince", "joe's jeans", "paige", "ag jeans", "citizens of humanity",
        "lucky brand", "levi's", "wrangler", "guess", "bcbg", "french connection",
        "karen kane", "nic+zoe", "chaus", "tahari", "adrianna papell", "eliza j",
        "dkny", "anne klein", "jones new york", "nine west", "naturalizer",
        "franco sarto", "lucky", "sanctuary", "bobeau", "gibsonlook", "wit & wisdom",
        "kut from the kloth", "democracy", "hudson", "j brand", "rag and bone",
        "splendid", "velvet", "michael stars", "three dots", "z supply",
    ],
    # 스포츠/아웃도어(17점)
    "sports_outdoor": [
        "nike", "adidas", "new balance", "columbia", "oakley", "rei", "asics",
        "on cloud", "on running", "arc'teryx", "arcteryx", "reebok", "hoka",
        "under armour", "puma", "brooks", "saucony", "salomon", "merrell",
        "patagonia", "the north face", "marmot", "mammut", "keen", "teva",
        "skechers", "converse", "vans", "new era", "champion", "fila",
        "lululemon", "athleta", "gymshark", "carhartt", "timberland", "danner",
        "smartwool", "darn tough", "osprey", "black diamond", "garmin",
    ],
    # 전자기기(15점)
    "electronics": [
        "ssd", "earbuds", "headphone", "headphones", "tablet", "ipad", "monitor",
        "laptop", "gpu", "nvme", "airpods", "samsung", "sony", "bose", "anker",
        "logitech", "lenovo", "dell", "hp ", "asus", "acer", "seagate", "crucial",
        "sandisk", "western digital", "jbl", "harman kardon", "beats", "roku",
        "kindle", "echo dot", "nintendo", "playstation", "xbox", "webcam",
        "keyboard", "mouse", "router", "soundbar", "projector",
        # 한국어 — eBay 등은 접속 지역에 따라 한국어 제목을 준다
        "다이슨", "삼성", "엘지", "소니", "보스", "앤커", "로지텍", "레노버",
        "이어폰", "헤드폰", "무선이어폰", "태블릿", "노트북", "모니터", "충전기",
        "보안 카메라", "카메라", "청소기", "에어컨", "공기청정기", "티비", "tv 스틱",
        "스피커", "키보드", "마우스", "공유기", "계산기", "그래핑",
        # 상품 유형 키워드 — 아마존처럼 제목이 서술형인 사이트 대응.
        # 브랜드 사전만으로는 신규·무명 브랜드를 계속 놓친다.
        "gaming monitor", "robot vacuum", "air purifier", "power station",
        "solar generator", "dash cam", "smart watch", "smartwatch",
        "bluetooth", "wireless charger", "power bank", "ssd drive",
        "mechanical keyboard", "gaming mouse", "microphone", "streaming",
        "security camera", "video doorbell", "smart bulb", "smart plug",
        "vacuum cleaner", "air fryer", "espresso machine", "blender",
        "electric toothbrush", "hair dryer", "flosser", "massager",
        "humidifier", "dehumidifier", "space heater", "tower fan",
    ],
    # 유아/키즈(15점) — 닉네임이 '유아용품'일 만큼 지속 관심
    "kids": [
        "kids", "boys", "girls", "baby", "toddler", "junior", "little kid",
        "big kid", "infant", "youth", "gymboree", "carter's", "hanna andersson",
        "childrens place", "children's place", "stroller", "car seat", "diaper",
        "pottery barn kids", "melissa & doug", "lego", "playmobil",
        # 한국어
        "유아", "아기", "어린이", "키즈", "아동", "주니어", "유모차", "카시트", "기저귀",
        "레고", "장난감", "피규어", "미니피규어", "완구",
        # 2026-11-20 — 운영자가 고른 장난감 딜(멜리사앤더그·플레이도우·자석 블록·기차 세트 등)
        "toy", "toys", "play-doh", "playset", "play set", "dollhouse", "doll", "train set", "building set",
        "magnetic tiles", "magna-tiles", "pretend play", "kidkraft", "fisher-price", "hasbro", "mattel",
        "barbie", "hot wheels", "graco", "chicco",
    ],
    # 시계/잡화(10점)
    "watch_misc": [
        "jomashop", "seiko", "citizen", "watch", "tissot", "casio", "g-shock",
        "fossil", "movado", "bulova", "hamilton", "orient", "swarovski", "pandora",
        "adornia", "sunglasses", "ray-ban", "rayban", "maui jim", "samsonite",
        "tumi", "luggage", "backpack",
    ],
}


# 리테일러별 기본 카테고리.
#
# 브랜드 사전은 아무리 채워도 신상·신진 브랜드를 계속 놓친다.
# 그런데 노드스트롬랙·자포스처럼 '취급 품목이 정해진' 리테일러에서 온 딜은
# 브랜드를 몰라도 카테고리를 상당히 확신할 수 있다.
# 사전에 없는 브랜드가 무조건 '기타 5점'으로 떨어져 좋은 딜이 탈락하던 문제를 막는다.
#
# 단, 키워드로 확인된 것보다는 낮게 본다(아래 SITE_FALLBACK_PENALTY).
SITE_DEFAULT_CATEGORY = {
    "nordstromrack.com": "premium_fashion",
    "nordstrom.com": "premium_fashion",
    "saksoff5th.com": "premium_fashion",
    "saksfifthavenue.com": "premium_fashion",
    "bloomingdales.com": "premium_fashion",
    "macys.com": "premium_fashion",
    "theoutnet.com": "premium_fashion",
    "mytheresa.com": "premium_fashion",
    "ssense.com": "premium_fashion",
    "shopbop.com": "premium_fashion",
    "zappos.com": "sports_outdoor",     # 신발 중심
    "6pm.com": "sports_outdoor",
    "rei.com": "sports_outdoor",
    "backcountry.com": "sports_outdoor",
    "columbia.com": "sports_outdoor",
    "jomashop.com": "watch_misc",
    # 2026-07 재점검으로 새로 크롤 가능해진 사이트들
    "jcrew.com": "premium_fashion",
    "madewell.com": "premium_fashion",
    "ae.com": "premium_fashion",            # American Eagle
    "aeropostale.com": "premium_fashion",
    "arcteryx.com": "sports_outdoor",
    "asics.com": "sports_outdoor",
    "huckberry.com": "sports_outdoor",
    "carhartt.com": "sports_outdoor",       # 워크웨어/아웃도어
    "bestbuy.com": "electronics",
    # 신규로 뚫은 사이트들 (2026-07)
    "shoebacca.com": "sports_outdoor",     # 신발 전문
    "eddiebauer.com": "sports_outdoor",    # 아웃도어 의류
    "endclothing.com": "premium_fashion",  # 스트리트/디자이너 편집숍
    "ssense.com": "premium_fashion",
    "yoox.com": "premium_fashion",       # 명품 아울렛
    "victoriassecret.com": "premium_fashion",
}
# 리테일러 추정은 키워드 확인보다 근거가 약하므로 점수를 조금 깎는다.
SITE_FALLBACK_PENALTY = 4


# 슬릭딜 글 상세의 카테고리(primaryCategory) → 우리 카테고리. 키워드로 못 정할 때 쓴다.
SD_CATEGORY_MAP = [
    (re.compile(r"toy|kids|baby|toddler|car seat|stroller", re.I), "kids"),
    (re.compile(r"computer accessor|phone accessor|camera accessor|tablet accessor|video game accessor|gaming", re.I),
     "electronics"),
    (re.compile(r"watch|jewelry|sunglass|eyewear|luggage|backpack|bag|wallet|accessor", re.I), "watch_misc"),
    (re.compile(r"shoe|sneaker|boot|sandal|activewear|athletic|outdoor", re.I), "sports_outdoor"),
    (re.compile(r"outerwear|clothing|apparel|dress|shirt|sweater|pants|jeans|coat|jacket|hoodie|men's|women's", re.I),
     "premium_fashion"),
    (re.compile(r"headphone|earbud|speaker|computer|laptop|monitor|tv|television|video game|gaming|phone|tablet|"
                r"camera|mice|mouse|keyboard|charger|power bank|storage|memory|sd card|router|networking|audio|"
                r"wearable|smart home|drive|printer|electronics|microphone", re.I), "electronics"),
    (re.compile(r"kitchen|home|furniture|bedding|decor|appliance|lighting|christmas|holiday", re.I), "home"),
]


def _kw_hit(k: str, text: str) -> bool:
    """짧은 키워드(5자 이하)는 단어 경계로 찾는다(복수형 s 허용).
    2026-11-20: 'maje' 가 'majestic' 에, 'lego' 가 'ELEGOO' 에 걸려 레고가 프리미엄 패션(20점)이 되던 문제."""
    if len(k) <= 5:
        return re.search(rf"(?<![a-z]){re.escape(k)}s?(?![a-z])", text) is not None
    return k in text


# 상품 '종류'가 분명한 제목은 브랜드 단어보다 종류를 먼저 본다 (2026-11-25).
#   실측 오분류: 'Jump Starter … Gas & Diesel' → 'diesel' 브랜드 키워드에 걸려 프리미엄 패션,
#   'Polo' 가 들어간 골프공·'Coach' 좌석 같은 경우도 같은 구조. 패션 키워드 표가 맨 앞이라 생긴 문제.
#   공구·자동차는 운영자가 4년간 한 번도 고르지 않은 분야라 '기타'로 둔다(카테고리 점수 최저).
PRODUCT_TYPE_FIRST = [
    (re.compile(r"\b(jump starter|tire inflator|air compressor|dash ?cam|car charger|car mount|"
                r"impact (?:driver|wrench)|drill|socket set|tool set|tool kit|motor oil|wiper blades?)\b", re.I), "etc"),
    (re.compile(r"\b(power bank|portable charger|battery pack|power station|charging station|wireless charger|"
                r"usb-?c (?:hub|cable)|docking station|projector|monitor|soundbar|earbuds|headphones|"
                r"smart ?watch|tablet|laptop(?! (?:case|bag|sleeve|backpack|stand|tote))|ssd|router|webcam)\b", re.I), "electronics"),
    (re.compile(r"\b(air fryer|pressure cooker|multi-?cooker|countertop oven|toaster oven|cookware|skillet|"
                r"dutch oven|knife set|tumbler|water bottle|insulated bottle|travel bottle|coffee maker|"
                r"espresso machine|blender|vacuum cleaner|robot vacuum|stick vacuum|air purifier|humidifier|"
                r"mattress|comforter|sheet set|pillows?)\b", re.I), "home"),
]


def infer_category(deal: Deal) -> tuple[str, bool]:
    """(카테고리, 리테일러추정여부) 반환."""
    text = f"{deal.brand} {deal.title}".lower()
    for rx, cat in PRODUCT_TYPE_FIRST:
        if rx.search(deal.title or ""):
            return cat, False
    for cat, kws in CATEGORY_KEYWORDS.items():
        if any(_kw_hit(k, text) for k in kws):
            return cat, False
    sdc = (getattr(deal, "signals", None) or {}).get("sd_cat") or ""
    if sdc:
        for rx, cat in SD_CATEGORY_MAP:
            if rx.search(sdc):
                return cat, False
    fallback = SITE_DEFAULT_CATEGORY.get(deal.source)
    if fallback:
        return fallback, True
    return "etc", False


def score_discount_depth(pct: Optional[float], category: str = "") -> int:
    """
    할인 깊이 점수. 2026-11-20 운영자 큐레이션 반영:
      · 패션·잡화(브랜드 게이트 카테고리)는 50%대를 한 단계 따로 쳐준다(예전엔 40~59%가 같은 18점).
      · 전자·홈·기타는 패션보다 할인 폭이 원래 작다 — 유명 브랜드 이어폰 45%는 패션 70%만큼 귀하다.
        운영자가 고른 전자·게임 딜 할인 중간값은 약 50%, 30~49%도 꾸준히 있었다.
    """
    if pct is None:
        return 0
    if category in brands.BRAND_GATED_CATEGORIES or not category:
        for cut, pts in ((80, 40), (70, 35), (60, 30), (50, 26), (40, 18), (25, 8)):
            if pct >= cut:
                return pts
        return 0
    for cut, pts in ((70, 40), (60, 36), (45, 30), (30, 20), (20, 8)):
        if pct >= cut:
            return pts
    return 0


def score_price_history(deal: Deal) -> int:
    # 역대최저가/1년/90일 판정. 우리가 자체 축적하는 가격 히스토리에 의존.
    # 데이터가 없으면(신규 상품) 0점 + Slickdeals 투표수 폴백(스펙 v2 후보).
    cur = deal.price_current
    if cur is None:
        return 0
    if deal.price_alltime_low is not None:
        if cur <= deal.price_alltime_low:
            return 25          # 역대 최저가 갱신
    # 폴백: 커뮤니티 투표가 아주 높으면 최저가 근접 신호로 대리 사용
    if deal.price_alltime_low is None and deal.community_votes and deal.community_votes >= 50:
        return 10
    return 0


def score_category(deal: Deal) -> tuple[int, str]:
    if deal.category in CATEGORY_SCORES:
        return CATEGORY_SCORES[deal.category], deal.category
    cat, is_fallback = infer_category(deal)
    score = CATEGORY_SCORES.get(cat, 5)
    if is_fallback:
        score = max(5, score - SITE_FALLBACK_PENALTY)
    return score, cat


# 면세 가격대 가산: 운영자가 고른 슬릭딜 딜의 80%가 $15~$200 (전체 슬릭딜 표본은 49%)
DUTYFREE_BAND_BONUS = int(os.environ.get("RADAR_DUTYFREE_BAND_BONUS", "4"))
_WIRELESS_FE = re.compile(r"\b(bluetooth|wireless|earbuds?|airpods|headphones?|smart ?watch|apple watch|galaxy watch|"
                          r"pixel watch|fitbit|garmin|tws|earphones?|wi-?fi|ipads?|tablets?|kindle|macbooks?|laptops?|speakers?|"
                          r"echo dot|echo show|homepod)\b", re.I)   # 12/03: deal.html·pricing.py 와 같은 목록(복수형 포함)


def score_bonus(deal: Deal) -> int:
    s = 0
    if deal.coupon_stackable:
        s += 8
    if deal.off_season:
        s += 4
    if deal.free_gift:
        s += 3
    p = deal.price_current
    if p and (deal.currency or "USD") == "USD":
        limit = 150 if _WIRELESS_FE.search(f"{deal.brand} {deal.title}") else 200
        if 15 <= p <= limit:
            s += DUTYFREE_BAND_BONUS
    return s


def score_brand(deal: Deal) -> tuple[int, str]:
    """
    브랜드 가치 가산점. 패션·잡화·시계에서만 의미가 있다(전자제품은 0).
    premium +12 / known +6 / unknown 0.  유명 브랜드가 상위로 올라오게 하는 축.
    """
    if deal.category not in brands.BRAND_GATED_CATEGORIES:
        # 2026-11-20: 전자·홈도 '알려진 브랜드'면 가산(무명 잡화와 구분). 운영자 선별 전자 딜은 대부분 소니·보스·JBL·레이저급
        tb = brands.tech_brand(f"{deal.brand} {deal.title}") or (brands.tier(deal.brand) != "unknown" and deal.brand)
        return (6, "known") if tb else (0, "")
    t = brands.tier(deal.brand)
    return brands.TIER_BONUS.get(t, 0), t


# 공개 코드 딜이 확보하는 점수 하한. 사용자가 특히 좋아하는 딜이라 HOT(70+)로 올려
# 딜보드·알림 상단에 오게 한다(코드=실제 적용되는 추가 할인이라 행동가능성이 높다).
LOW_PRICE_BOARD = float(os.environ.get("RADAR_LOW_PRICE", "10"))   # H10 저가 단품 기준(알림 게이트 G4 와 같은 값)
CODE_DEAL_FLOOR = int(os.environ.get("RADAR_CODE_DEAL_FLOOR", "75"))


def has_price_history(deal: Deal) -> bool:
    """B항목을 평가할 근거가 있는가 (자체 가격 이력 DB 축적 여부)."""
    return deal.price_alltime_low is not None


# ---------------------------------------------------------------------------
# 가격 이상치 보정 (2026-11-30)
#   실측 오류 8건(11/30 딜보드):
#     · iPad Pro 1TB $1286 → 현재가 $1 (정가 $2099 와 함께 '할인 100%', 100점 FLASH)
#     · Seiko 5 $299 + $9.80 S&H → 현재가 $9.80 (배송비)
#     · 생필품 $1.48 에 정가 $38.89 (글 상세의 정가가 다른 수량 기준) → 할인 96%
#   ① 제목에 적힌 판매가와 10배 넘게 차이 나면 제목 판매가를 쓴다
#   ② 그래도 판매가가 정가의 5% 미만(할인 95% 초과)이면 정가를 믿지 않고 비운다(할인율 미상으로 처리)
#   보정 내역은 signals["price_fix"] 에 남긴다.
# ---------------------------------------------------------------------------
_TP_AMT = r"\$\s?[\d,]+(?:\.\d+)?"
_TP_NOISE = re.compile("|".join([
    r"\+\s*" + _TP_AMT + r"\s*(?:s\s*&\s*h|shipping|ship(?:ped)?|tax|fees?|delivery|handling)",   # + $9.80 S&H
    r"(?:\bon|\borders?(?:\s+of)?|\bover|\bspend(?:ing)?|\bmin(?:imum)?(?:\s+(?:purchase|order))?(?:\s+of)?|w/|\bwith)\s*"
    + _TP_AMT + r"\s*\+?",                                                       # on $35+
    _TP_AMT + r"\+",                                                              # $35+ (붙어 있을 때만 — "$248 + Free S&H" 는 판매가)
    r"(?:\bwas|\breg(?:ular(?:ly)?)?\.?|\blist(?:\s+price)?|\borig(?:inal(?:ly)?)?\.?|\bmsrp|\bretail|\bvalue|\bcompare\s+at)\s*:?\s*" + _TP_AMT,  # (was $120)
    r"\(\s*" + _TP_AMT + r"\s*(?:each|ea\.?|/\s*\w+|per\s+\w+)\s*\)",                   # ($0.29 Each)
    _TP_AMT + r"\s*(?:/\s*(?:ea|each|unit|ct|oz|lb)\b|each\b|per\s+\w+)",                    # $0.29/ea
    r"(?:\bup\s+to|\bsave|\bextra|\bget|\bearn|\bplus)\s*" + _TP_AMT,               # up to $100, save $50
    _TP_AMT + r"\s*(?:off|back|credit|reward|cash\s*back|gift\s*card|bonus|promo|coupon)\b",  # $50 off
]), re.I)
_TP_PRICE = re.compile(r"\$\s?([\d,]+(?:\.\d+)?)")


def title_price(title: str) -> Optional[float]:
    """제목에서 판매가로 볼 $금액(배송비·최소주문액·할인액 제외 후 마지막 것). 없으면 None."""
    t = _TP_NOISE.sub(" ", title or "")
    found = _TP_PRICE.findall(t)
    if not found:
        return None
    try:
        return float(found[-1].replace(",", ""))
    except ValueError:
        return None


def sanitize_prices(deal: Deal) -> None:
    sig = deal.signals if isinstance(deal.signals, dict) else {}
    tp = title_price(deal.title) if (deal.currency or "USD") == "USD" else None
    p = deal.price_current
    if tp and p and (p < tp / 10 or p > tp * 10):
        sig["price_fix"] = "현재가 %s→%s(제목 기준)" % (p, tp)
        deal.price_current = p = tp
        if deal.price_list and deal.price_list <= tp:
            deal.price_list = None
    base = deal.price_baseline or deal.price_list
    if p and base and p < base * 0.05:
        sig["price_fix"] = (sig.get("price_fix", "") + " 정가 %s 제외(할인 95%% 초과)" % base).strip()
        if deal.price_list == base:
            deal.price_list = None
        if deal.price_baseline == base:
            deal.price_baseline = None
    deal.signals = sig


def score_deal(deal: Deal) -> Deal:
    # 일본 직구 딜은 미국 기준(할인율·브랜드·$ 단가)과 다르게 본다 → jp.score
    if getattr(deal, "country", "US") == "JP" or (deal.currency or "").upper() == "JPY":
        import jp
        return jp.score(deal)
    sanitize_prices(deal)
    deal.discount_pct = compute_discount_pct(deal)

    # 카테고리를 하드필터보다 먼저 확정한다.
    # H7(브랜드 게이트)이 카테고리를 봐야 하는데, 파서가 준 원본 카테고리는
    # 대개 비어 있어 게이트가 헛돈다(실측: 무명 브랜드가 70%대에도 통과했다).
    c, cat = score_category(deal)
    deal.category = cat

    passed, reason = hard_filter(deal)
    deal.passed_hard_filter = passed
    deal.reject_reason = ""
    if not passed:
        deal.reject_reason = reason
        deal.score = 0
        deal.urgency = ""
        return deal

    a = score_discount_depth(deal.discount_pct, deal.category)
    b = score_price_history(deal)
    d = score_bonus(deal)
    e, btier = score_brand(deal)
    deal.brand_tier = btier

    raw = a + b + c + d + e

    # --- 콜드스타트 보정 ---
    # 가격 이력 DB가 비어있는 초기에는 B항목(25점)을 아무도 못 받아
    # 전 딜이 구조적으로 25점 손해를 본다. A·C·D(+브랜드) 만점을 척도로 정규화한다.
    # 브랜드 게이트 카테고리는 브랜드 12점을 더해 87점, 전자제품 등은 75점 척도.
    # (전자제품은 브랜드 점수를 못 얻으므로 75로 나눠야 불이익이 없다.)
    if not has_price_history(deal):
        denom = 87 if deal.category in brands.BRAND_GATED_CATEGORIES else 75
        deal.score = min(100, round(raw * 100 / denom))
        deal.score_breakdown = {"discount_depth": a, "price_history": None,
                                "category": c, "bonus": d, "brand": e,
                                "note": "가격이력 미축적 → 87점 척도 정규화"}
    else:
        deal.score = min(100, raw)
        deal.score_breakdown = {"discount_depth": a, "price_history": b,
                                "category": c, "bonus": d, "brand": e}

    # 공개 결제창 코드 딜 (12/04 개편) — 예전엔 '공개코드+50%↑'면 무조건 75점 하한이었다.
    #   무명 아마존 코드딜(메모리폼 베개 $18.50 81점, 크리스마스 포장지 $5.99 75점)이 폴로·리바이스보다 위에 떠서
    #   등급별 하한으로 바꿨다(위 code_deal_grade 설명). 등급·사유는 딜보드·상세 페이지에 그대로 보여 준다.
    g, why = code_deal_grade(deal)
    if has_public_code(deal):
        deal.signals = dict(deal.signals or {})
        deal.signals["code_grade"] = g
        deal.signals["code_why"] = why
        fl = CODE_FLOORS.get(g)
        if fl:
            deal.score = max(deal.score, fl)
        deal.score_breakdown["code_deal"] = (f"코드딜 {g} · {why}" + (f" → 하한 {fl}" if fl else "")) if g \
            else f"코드 있음 · 가산 없음({why})"
    # C(무명+반응 없음: 정가 부풀림 의심)와 제외 대상(회원 전용·배터리·디지털)은 핫딜로 올라가지 못하게 상한
    #   → 아래 투표·프론트페이지 가점이 다 붙은 뒤 마지막에 적용
    code_cap = has_public_code(deal) and (g == "C" or (g == "" and not why.startswith("코드 적용 후")))

    # 큐레이션 소스(DealNews)의 유명 브랜드 딜은 편집자 검증을 신뢰해 최소 노출 보장.
    if is_curated(deal) and deal.brand_tier in ("premium", "known"):
        deal.score = max(deal.score, CURATED_FLOOR)
        deal.score_breakdown["curated"] = f"DealNews 엄선 → 하한 {CURATED_FLOOR}"

    # 커뮤니티 투표(슬릭딜 Thumb Score)는 '실질 할인이 큰' 딜에서만 점수를 밀어준다.
    # 예전엔 투표수만 높으면 5~8% 할인 잡동사니(세제·중고 컨트롤러)도 55점으로 올라갔다.
    # → 할인 40% 이상일 때만 투표 하한을 적용한다(투표는 좋은 딜을 '증폭'만, '생성'은 안 함).
    v = deal.community_votes or 0
    if v >= VOTE_FLOOR_MIN and (deal.discount_pct or 0) >= 40:
        vote_floor = min(55 + (v - VOTE_FLOOR_MIN) // 10, 82)
        if vote_floor > deal.score:
            deal.score = vote_floor
            deal.score_breakdown["community"] = f"투표 {v}+할인{deal.discount_pct:.0f}% → 하한 {vote_floor}"

    # 슬릭딜 신호 — Hot Deals 초기 반응이 빠르면 점수 하한을 올린다(해외직구는 품절 전 속도가 생명).
    #   폭발(시간당 30표+) → 하한 86(FLASH 즉시) / 급상승(12표+) → 하한 74(HOT)
    #   프론트페이지 진입 → +6 (이미 뜬 딜이라 '확신' 신호. 늦었을 수 있어 가점만)
    r = sd_rising(deal)
    sig = deal.signals or {}
    if r:
        floor_ = 86 if r == "surge" else 74
        if deal.score < floor_:
            deal.score = floor_
        deal.score_breakdown["slickdeals"] = (f"Hot Deals {'폭발' if r == 'surge' else '급상승'} "
                                              f"{sig.get('sd_votes')}표/{sig.get('sd_age_min')}분 → 하한 {floor_}")
    if deal.frontpage:
        deal.score = min(100, deal.score + 6)
        deal.score_breakdown["frontpage"] = "+6"
    # 레딧 과거 가격(보조): 기록 중 최저 이하 +8, 기록보다 25% 넘게 비싸면 −10. 기록이 없으면 손대지 않는다.
    rl = sig.get("reddit_low")
    if rl and deal.price_current:
        if deal.price_current <= rl * 1.02:
            deal.score = min(100, deal.score + 8)
            deal.score_breakdown["reddit"] = f"레딧 기록 최저(${rl}) 이하 +8"
        elif deal.price_current > rl * 1.25:
            deal.score = max(0, deal.score - 10)
            deal.score_breakdown["reddit"] = f"레딧 과거 ${rl} 보다 비쌈 −10"

    if code_cap and deal.score > CODE_CAP_UNVERIFIED:
        deal.score = CODE_CAP_UNVERIFIED
        deal.score_breakdown["code_cap"] = f"코드딜 검증 부족 → 상한 {CODE_CAP_UNVERIFIED}"
    deal.urgency = classify_urgency(deal)
    return deal


# ---------------------------------------------------------------------------
# 4단계. 긴급도 분류
# ---------------------------------------------------------------------------
def classify_urgency(deal: Deal) -> str:
    # 슬릭딜 frontpage를 무조건 FLASH로 하면 매 사이클 알림 폭탄이 된다.
    # 점수(할인·코드·투표가 반영된)만으로 판정한다.
    if deal.score >= 85:
        return "FLASH"      # 즉시 발행 (15분 내)
    if deal.score >= 70:
        return "HOT"        # 다음 정기 슬롯
    if deal.score >= 50:
        return "STEADY"     # 저활동 시간대 채움
    return ""               # 50점 미만 미발행 (로그만)


# ---------------------------------------------------------------------------
# 발행 판정 헬퍼
# ---------------------------------------------------------------------------
def should_publish(deal: Deal) -> bool:
    return deal.passed_hard_filter and deal.score >= 50


def process(deals: list[Deal]) -> list[Deal]:
    return [score_deal(d) for d in deals]

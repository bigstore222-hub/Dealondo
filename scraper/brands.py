"""
brands.py — 브랜드 가치 판정

해외직구 의류·잡화는 "싸고 할인율만 높은" 물건이 좋은 딜이 아니다.
브랜드 가치가 먼저 선행돼야 한다(무명 브랜드 90% 할인 < 유명 브랜드 60% 할인).
반면 전자제품은 브랜드 무관 — 가격·할인·활용도로만 본다.

이 모듈은 운영자가 수년간 공유한 딜 이력에서 실제로 등장한 브랜드를
근거로 만든 사전(config/curation_rules.json 의 brands)을 로드해, 임의의 brand 문자열을
    premium / known / unknown
세 단계로 판정한다.

  - premium : 명품·디자이너·고가 컨템포러리 (점수 크게 가산, 최우선 노출)
  - known   : 대중적으로 인지도 있는 정품 브랜드 (통과, 소폭 가산)
  - unknown : 사전에 없는 무명 브랜드 (패션/잡화면 초고할인일 때만 통과)

사전은 config/curation_rules.json 의 brands·tech_brands 에서 고친다(JS 엔진과 공유).
"""
from __future__ import annotations
import os
import re

import rules

# (match_term, tier, canonical) 목록. 긴 term 우선 매칭을 위해 길이 내림차순 정렬해 둔다.
_TERMS: list[tuple[str, str, str]] = []
_loaded = False


def _norm(s: str) -> str:
    """소문자화 + 공백 정규화. 매칭 정확도를 위한 최소 처리."""
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    for row in rules.R["brands"]:
        for term in row["match_terms"]:
            term = _norm(term)
            if term:
                _TERMS.append((term, row["tier"], row["canonical"]))
    # 긴 별칭이 먼저 매칭되도록(예: "polo ralph"가 "polo"보다 우선)
    _TERMS.sort(key=lambda t: len(t[0]), reverse=True)


def lookup(brand: str) -> tuple[str, str]:
    """
    brand 문자열 → (tier, canonical).
    사전에 없으면 ("unknown", "").
    부분 문자열 매칭: "adidas Originals" → adidas(known),
    "Kate Spade New York" → Kate Spade(premium).
    """
    _load()
    b = _norm(brand)
    if not b:
        return ("unknown", "")
    for term, tier, canon in _TERMS:
        # 단어 경계를 존중해 오탐을 줄인다(예: 'on'이 'wilson'에 걸리지 않게).
        if re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", b):
            return (tier, canon)
    return ("unknown", "")


def clean_title(title: str, brand: str) -> str:
    """제목 앞에 남은 브랜드 조각을 걷어낸다 (2026-12-04).

    예) 별칭 'polo ralph' 로 잘라 'Lauren Mens Classic Fit Polo' 가 남거나,
        같은 처리가 두 번 돌아 'Lauren Lauren Mens …' 가 된 경우 → 'Mens Classic Fit Polo'.
    브랜드 이름에 든 단어가 제목 맨 앞에 이어질 때만 지우고,
    지운 뒤 두 단어 미만이 남으면(예: 'Polo Shirt') 손대지 않는다.
    """
    t = (title or "").strip()
    words = {w for w in re.findall(r"[a-z0-9']+", (brand or "").lower())}
    if not t or not words:
        return t
    toks = t.split()
    i = 0
    while i < len(toks) and re.sub(r"[^a-z0-9']", "", toks[i].lower()) in words:
        i += 1
    if i == 0 or len(toks) - i < 2:
        return t
    return " ".join(toks[i:]).lstrip(" -·,:")


def tier(brand: str) -> str:
    return lookup(brand)[0]


def is_valued(brand: str) -> bool:
    """사전에 있는(premium 또는 known) 브랜드인가."""
    return tier(brand) != "unknown"


# 필터/스코어가 바로 쓰는 상수
TIER_BONUS = rules.R["tier_bonus"]

# 브랜드 게이트를 적용할 카테고리(패션·잡화·시계).
# 전자제품(electronics)과 기타(etc)는 브랜드 무관 — 게이트 예외.
BRAND_GATED_CATEGORIES = set(rules.R["brand_gated_categories"])

# 무명 브랜드라도 통과시키는 '초고할인' 기준(%).
UNKNOWN_BRAND_MIN_DISCOUNT = float(os.environ.get("RADAR_UNKNOWN_BRAND_MIN_DISCOUNT", rules.T["unknown_brand_min_discount"]))


# ---------------------------------------------------------------------------
# 테크·생활·게임 브랜드 (패션 브랜드는 rules 의 brands). 전자제품 등 '브랜드 무관' 카테고리에서
# 브랜드가 확실한지(알림 게이트), 알려진 브랜드 가산점(스코어링)에 쓴다.
# 2026-11-20: 운영자 선별 슬릭딜 252건에서 반복된 브랜드 추가(게이밍·오디오·조명·카메라 가방 등).
# ---------------------------------------------------------------------------
TECH_BRANDS = rules.R["tech_brands"]
_TECH = sorted(TECH_BRANDS, key=len, reverse=True)


# 일반 단어와 겹치는 이름은 문자열 맨 앞에 올 때만 브랜드로 본다(예: 'Ring Light', 'polar fleece')
_GENERIC = set(rules.R["generic_brands"])


def tech_brand(text: str) -> str:
    """제목·브랜드 문자열 안에 알려진 테크·생활 브랜드가 있으면 그 이름."""
    t = _norm(text)
    t = re.sub(r"^(\[[^\]]*\]\s*|\(?(new|used|open box|certified)?\s*refurb(ished)?\)?:?\s*|prime( members?)?:?\s*|"
               r"\$[\d.,]+\*?\s*[:|]\s*|\d+(\.\d+)?\s*(mm|l|\"|in|oz|gb|tb|-?pc|-?piece|-?pack|-?pk|-?ct)\b[\s,-]*)+", "", t)
    for b in _TECH:
        pat = rf"(?<![a-z]){re.escape(b)}(?![a-z])"
        if (re.match(pat, t) if b in _GENERIC else re.search(pat, t)):
            return b
    return ""


# 흔한 낱말이라 제목 첫머리에 있어도 브랜드로 단정하지 않는 이름
_NOT_LEAD = {"energy", "energy speaker", "nothing", "polar", "ring", "echo", "framework", "fellow",
             "brother", "rode", "ember", "lodge", "sigma", "pixel", "galaxy"}


# 딜 제목 앞의 판매처 머리말("Select Stores:")과 수량·규격("6-Pack 28-Oz", '50"')
_PREFIX = re.compile(r"^(?:\[[^\]]*\]\s*|\([^)]*refurb[^)]*\)\s*|\d{1,2}% off\s+|ymmv:?\s+|(?:open box|geek squad refurb)[^:]{0,20}:\s*|(?:micro ?center|harbor freight stores|walmart)\s*:\s*|walmart\s+(?=ozark)|(?:select [^:]{0,40}|prime(?: members)?|(?:[\w'’]+ ){0,3}members|costco|walgreens pickup|"
                     r"best buy open box|scratch (?:&|and) dent|(?:cert\.? )?refurb(?:ished)?|renewed|in-store offer)\s*:\s*|(?:refurb(?:ished)?/[a-z]+|open box)\s+)", re.I)
_QTY = re.compile(r"^(?:\d[\d.,]*\s*(?:[\"”'′]\s*)?(?:x\s*\d[\d.,]*\s*)?(?:[\"”'′]|x\b|-?\s*(?:pk|packs?|ct|count|pcs?|pieces?|pairs?|fl\.? ?oz|oz|lbs?|kg|g|ml|l|gal(?:lon)?|qt|"
                  r"inch|in|ft|cm|mm|gb|tb|w|v|mah|ah|cup|port|tool|outlet)\b\.?)\s*(?:spools?\s+)?[,\s]*|(?:men|women|boy|girl|kid)['’]?s\s+)", re.I)
_LEAD: list[tuple[str, str]] = []


def _lead_terms() -> list[tuple[str, str]]:
    """(소문자 별칭, 대표 이름) — 패션 사전 + 테크 사전 + lead_brands. 긴 것 우선."""
    if not _LEAD:
        _load()
        terms = {b.lower(): "" for b in list(_TECH) + rules.R.get("lead_brands", []) if b.lower() not in _NOT_LEAD}
        terms.update({term: canon for term, _tier, canon in _TERMS})
        _LEAD.extend(sorted(terms.items(), key=lambda x: len(x[0]), reverse=True))
    return _LEAD


def title_brand(title: str) -> str:
    """머리말·수량을 걷어낸 제목 첫머리의 브랜드. 없으면 빈 문자열(중간 이름은 호환 대상일 수 있어 보지 않는다)."""
    t = re.sub(r"\s+", " ", title or "").strip()
    while True:
        cut = _QTY.sub("", _PREFIX.sub("", t, count=1), count=1)
        if cut == t:
            break
        t = cut
    low = t.lower().replace("’", "'")
    for term, canon in _lead_terms():
        if re.match(rf"(?:the )?{re.escape(term)}(?![a-z])", low):
            m = re.match(rf"(?:the )?{re.escape(term)}", low)
            return canon or t[:m.end()]
    return ""


def recognized(name: str) -> bool:
    """사전(패션·테크·lead_brands) 어딘가에 있는 브랜드인가. 딜보드 상한에서 '무명 브랜드'와 구분한다."""
    n = _norm(name).replace("’", "'")
    return bool(n) and (tier(n) != "unknown" or any(n in (term, f"the {term}") for term, _ in _lead_terms()))


def lead_brand(title: str) -> tuple[str, str]:
    """제목 첫머리의 브랜드 → (브랜드, 남은 제목). 없으면 ("", 제목). 중간에 나오는 이름은 호환 대상일 수 있어 보지 않는다."""
    _load()
    t = re.sub(r"\s+", " ", title or "").strip()
    t = re.sub(r"^open box\s+", "", t, flags=re.I)
    low = t.lower().replace("’", "'")
    terms = [(term, canon) for term, _tier, canon in _TERMS] + [(b, "") for b in _TECH if b not in _NOT_LEAD]
    for term, canon in sorted(terms, key=lambda x: len(x[0]), reverse=True):
        m = re.match(rf"(?:the )?{re.escape(term)}(?![a-z])", low)
        if m:
            return canon or t[:m.end()], t[m.end():].lstrip(" -·,:")
    return "", title

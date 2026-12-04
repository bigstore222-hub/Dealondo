"""
deal_writer.py — 딜 하나를 '상품 특성에 맞는 각도'로 소개하는 스레드 글 작성기 (규칙 기반, 비용 0)

왜 바꿨나 (11/6 실측)
  템플릿 하나로 쓴 딜 글 7개 조회수 0~3, 같은 기간 정보성 글은 0~170.
  매번 같은 틀(브랜드 품목 → N% 할인 → 관부가세 없음 → 사이즈 빠져요 → 질문)이라
  읽는 사람이 첫 줄만 보고 넘기고, 딜보드 정보를 옮긴 것뿐이라 '왜 사야 하는지'가 없었다.

원칙
  · 숫자(가격·할인율·원화·면세한도·국내가)는 전부 코드가 계산한다. 문장은 숫자를 '설명'만 한다.
  · 상품마다 소개 각도를 고른다: 속도 / 코드 / 기록 / 국내비교 / 브랜드 / 시즌 / 사이즈 / 실용 / 기본
  · 최근 쓴 각도·첫 문장은 피해서 연달아 같은 느낌이 나지 않게 한다.
  · 근거가 부족한 딜(가격이 안 내렸거나, 무슨 상품인지 모르겠거나)은 problems 로 돌려 게시 전에 막는다.
"""
from __future__ import annotations
import datetime as dt
import hashlib
import html
import re

import kr_names as K

KST = dt.timezone(dt.timedelta(hours=9))
WINTER = re.compile(r"\b(coat|jacket|puffer|parka|down|fleece|sweater|cardigan|hoodie|sweatshirt|beanie|scarf|gloves|"
                    r"boot|boots|bootie|shearling|wool|cashmere|thermal|insulated|vest|ugg|slipper)\b", re.I)
WIRELESS = re.compile(r"\b(bluetooth|wireless|earbuds?|airpods|headphones?|smart ?watch|apple watch|galaxy watch|"
                      r"pixel watch|fitbit|garmin|tws|earphones?|wi-?fi|ipads?|tablets?|kindle|macbooks?|laptops?|speakers?|"
                      r"echo dot|echo show|homepod)\b", re.I)   # 12/03: deal.html·pricing.py 와 같은 목록(복수형 포함)
STORES = {"nordstromrack.com": "Nordstrom Rack", "nordstrom.com": "Nordstrom", "zappos.com": "Zappos", "6pm.com": "6pm",
          "amazon.com": "Amazon", "woot.com": "Woot", "bestbuy.com": "Best Buy", "macys.com": "Macy's", "ebay.com": "eBay",
          "walmart.com": "Walmart", "target.com": "Target", "saksoff5th.com": "Saks OFF 5TH", "ashford.com": "Ashford",
          "bloomingdales.com": "Bloomingdale's", "carhartt.com": "Carhartt", "adidas.com": "adidas", "nike.com": "Nike",
          "a.co": "Amazon", "amzn.to": "Amazon", "amzn.com": "Amazon", "ebay.io": "eBay", "mcys.co": "Macy's"}


# ── 숫자·한국어 도우미 ──────────────────────────────────────────────────────
def usd(v: float) -> str:
    return f"${v:,.2f}".replace(".00", "")


def won(v: float) -> str:
    """69420 → '약 6만 9천 원', 1,234,000 → '약 123만 원'"""
    if v is None:
        return ""
    if v >= 1_000_000:
        return f"약 {round(v / 10000):,}만 원"
    k = round(v / 1000)
    man, chun = divmod(k, 10)
    if man == 0:
        return f"약 {chun}천 원"
    return f"약 {man}만 {chun}천 원" if chun else f"약 {man}만 원"


_DIGIT_BATCHIM = {"0": True, "1": True, "2": False, "3": True, "4": False, "5": False, "6": True, "7": True, "8": True, "9": False}


def _has_batchim(word: str) -> bool:
    w = re.sub(r"[\s)\]\"'.,!?]+$", "", word or "")
    if not w:
        return False
    c = w[-1]
    if "가" <= c <= "힣":
        return (ord(c) - 0xAC00) % 28 != 0
    if c.isdigit():
        return _DIGIT_BATCHIM[c]
    return c.lower() in "lmnr"          # 영문 끝소리 대략: -l, -m, -n, -r(얼/엄/언/어ㄹ)


def josa(word: str, pair: str) -> str:
    """josa('블레이저', '이/가') → '블레이저가'"""
    a, b = pair.split("/")
    return f"{word}{a if _has_batchim(word) else b}"


def pick(options: list, seed: str):
    return options[int(hashlib.md5(seed.encode()).hexdigest(), 16) % len(options)]


# ── 사실 정리 (숫자는 여기서만 만든다) ─────────────────────────────────────────
def facts(d: dict, fx: float | None = None, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(KST)
    fx = fx or 1400.0
    brand = html.unescape(d.get("brand") or "").strip()
    title = re.sub(r"\s*[™®©]\s*", " ", html.unescape(d.get("title") or "")).strip()
    title = re.sub(r"\s{2,}", " ", title)
    item = K.item_kr(title if not brand or not title.lower().startswith(brand.lower()) else title[len(brand):])
    bkr = K.brand_kr(brand) if brand else ""
    p, was = d.get("price_current"), d.get("price_list")
    pct = d.get("discount_pct") or ((1 - p / was) * 100 if p and was and was > p else None)
    limit = 150 if WIRELESS.search(f"{brand} {title}") else 200
    hist = [h[1] for h in (d.get("history") or []) if h and h[1]]
    sig = d.get("signals") or {}
    src = str(d.get("source") or "").split(":")[-1]
    f = {
        "brand": bkr, "item": item, "name": K.headline_name(brand, title), "title": title,
        "kind": K.kind(title), "gender": K.gender(title, d.get("url") or "", d.get("gender") or ""),
        "store": (d.get("store_name") if len(str(d.get("store_name") or "")) > 1 else "")
                 or STORES.get(src, src.split(".")[0].capitalize() if src else "미국 쇼핑몰"),
        "now": p, "was": was if was and p and was > p else None, "pct": round(pct) if pct else None,
        "save_usd": (was - p) if was and p and was > p else None,
        "krw_now": p * fx if p else None, "krw_was": was * fx if was else None,
        "limit": limit, "free": bool(p and p <= limit), "room": (limit - p) if p else None,
        "krw_eff": d.get("krw_effective"), "kr": d.get("kr_lowest_price"),
        "premium": d.get("brand_tier") == "premium",
        "code": d.get("coupon_code") or "",
        "winter": bool(WINTER.search(title)) and now.month in (9, 10, 11, 12, 1, 2),
        "votes": sig.get("sd_votes"), "age_min": sig.get("sd_age_min"),
        "rising": bool(sig.get("sd_hot_origin") and (sig.get("sd_votes") or 0) >= 5 and (sig.get("sd_age_min") or 999) <= 180),
        "reddit_low": sig.get("reddit_low"),
        "hist_max": max(hist) if hist else None, "hist_days": len(hist),
        "was_raw": was,
    }
    # 11/25: 딜을 모아 온 출처(딜 커뮤니티) 이름은 공개하지 않는다 → 판매처를 모르면 '미국 쇼핑몰'
    if SOURCE_NAMES.search(f["store"] or ""):
        f["store"] = "미국 쇼핑몰"
    f["kr_save"] = round((1 - f["krw_eff"] / f["kr"]) * 100) if f["kr"] and f["krw_eff"] else None
    f["kr_diff"] = (f["kr"] - f["krw_eff"]) if f["kr"] and f["krw_eff"] else None          # 원, 관부가세 포함·배대지비 제외
    f["kr_ratio"] = round(f["krw_eff"] / f["kr"] * 100) if f["kr"] and f["krw_eff"] else None
    # '기록 최저'는 실제로 더 비쌌던 기록이 있을 때만 의미가 있다(가격이 그대로였던 상품 제외)
    f["record_low"] = bool(p and f["hist_max"] and f["hist_max"] >= p * 1.05 and min(hist) >= p - 0.01)
    f["reddit_beat"] = bool(p and f["reddit_low"] and p <= f["reddit_low"] * 1.02)
    return f


# ── 시즌 달력 (11/30 추가) ──────────────────────────────────────────────────────
# 11/30 사고: 블프(11/27)가 지났는데 '블프 전인데 벌써 60% 할인'이 올라갔다(시즌 각도 문구가 날짜를 안 봤다).
# 날짜가 들어간 문구는 전부 이 달력을 보고 고른다. 매년 이 표만 고치면 된다.
BF_DAY = {2026: dt.date(2026, 11, 27), 2027: dt.date(2027, 11, 26), 2028: dt.date(2028, 11, 24)}
CM_DAY = {y: d + dt.timedelta(days=3) for y, d in BF_DAY.items()}          # 사이버먼데이


def season_phase(now: dt.datetime | None = None) -> str:
    """'pre'(블프 전 11월) · 'bf'(블프 당일~사이버먼데이) · 'post'(그 뒤 ~1월) · 'off'(그 밖)"""
    n = (now or dt.datetime.now(KST)).astimezone(KST).date()
    bf, cm = BF_DAY.get(n.year), CM_DAY.get(n.year)
    if bf and n.month == 11 and n < bf:
        return "pre"
    if bf and bf <= n <= cm:
        return "bf"
    if n.month in (12, 1) or (bf and n > cm):
        return "post"
    return "off"


# 블프가 아직 안 온 것처럼 말하는 문구 — 블프 당일 이후 글에 들어 있으면 게시를 막는다(마지막 안전장치)
STALE_BF = re.compile(r"블프 ?(전인데|전에|D-\d|까지|때 꺼내|앞두고)|블프가 (곧|다가)|내일이 블프|올해 블프에 (뭐 )?노리|"
                      r"이번 블프에|블프는 11/\d+인데|본격적인 추위 전")


def stale_season(text: str, now: dt.datetime | None = None) -> str | None:
    if season_phase(now) in ("bf", "post") or (now or dt.datetime.now(KST)).month in (12, 1, 2):
        m = STALE_BF.search(text or "")
        if m:
            return f"지난 시즌 문구가 들어 있어요('{m.group(0)}'). 블프가 이미 지났어요."
    return None


SOURCE_NAMES = re.compile(r"slickdeals|dealnews|dealsofamerica|techbargains|reddit|슬릭딜|딜뉴스|레딧", re.I)


# 상품명이 아니라 사이트 이름·차단 페이지·알림 태그가 제목으로 들어온 경우(11/17~18 실제 게시 사고)
#   "A에 Amazon.com 74% 할인 떴어요." / "🏠 프론트페이지, $70에 관부가세 없음."
JUNK_TITLE = re.compile(
    r"^\s*(amazon(\.com)?|amazon\.com\s*:.*|ebay|walmart(\.com)?|target|best ?buy|zappos(\.com)?|6pm(\.com)?|"
    r"nordstrom( rack)?|macy'?s|slickdeals?(\.net)?|page not found|not found|404.*|access denied|robot check|"
    r"just a moment.*|attention required.*|sign in|log ?in|captcha.*|error.*|untitled)\s*$", re.I)
TAG_WORDS = re.compile(r"프론트페이지|Hot Deals|레딧|역대최저|쿠폰중복|역시즌|사은품|딜 보러가기|[🏠⚡📊🎟❄🎁📉⏰🔥⭐]")


def name_problem(f: dict) -> str | None:
    t = (f.get("title") or "").strip()
    if not t or len(re.sub(r"[^0-9A-Za-z가-힣]", "", t)) < 3:
        return "상품명이 비어 있어요."
    if JUNK_TITLE.match(t) or TAG_WORDS.search(t) or TAG_WORDS.search(f.get("name") or ""):
        return f"상품명이 아니라 사이트·알림 문구가 들어왔어요('{t[:30]}')."
    if len((f.get("store") or "").strip()) <= 1:
        return "판매처 이름을 읽지 못했어요."
    return None


def problems(f: dict) -> list[str]:
    """
    게시 전에 막아야 할 문제 — 자동 게시를 멈추고 미리보기(✅)로 묻는다. 추천 딜 자동 선정에서도 제외한다.
    11/18 강화: 깨진 상품명 · 브랜드 없음 · 가격이 안 내렸거나 오른 딜.
    """
    out = []
    if not f["now"]:
        out.append("가격을 모르는 딜이에요.")
    if f.get("was_raw") and f["now"] and f["was_raw"] <= f["now"]:
        out.append(f"정가({usd(f['was_raw'])})보다 싸지 않아요. 가격이 안 내렸거나 올랐어요.")
    elif f["pct"] is None and not f["code"] and not f["rising"]:
        out.append("정가가 없어 할인 폭을 설명할 수 없어요.")
    np_ = name_problem(f)
    if np_:
        out.append(np_)
    elif not f["item"] and not f["brand"]:
        out.append("무슨 상품인지 제목만으로 알기 어려워요. 본문을 직접 고쳐주세요.")
    if not f["brand"]:
        out.append("브랜드를 몰라요. 무슨 제품인지 첫 줄에서 안 보이는 글이 돼요.")
    return out


# ── 각도 고르기 ───────────────────────────────────────────────────────────────
ANGLE_ORDER = ["speed", "code", "compare", "record", "brand", "season", "size", "practical", "basic"]


def eligible(f: dict) -> list[str]:
    ok = []
    if f["rising"]:
        ok.append("speed")
    if f["code"]:
        ok.append("code")
    if f["kr_save"] is not None and f["kr_save"] >= 15:
        ok.append("compare")
    if f["record_low"] or f["reddit_beat"]:
        ok.append("record")
    if f["brand"] and (f["premium"] or (f["krw_was"] or 0) >= 200_000) and (f["pct"] or 0) >= 50:
        ok.append("brand")
    if f["winter"] and f["kind"] in ("clothes", "shoes"):
        ok.append("season")
    if f["kind"] in ("clothes", "shoes") and (f["pct"] or 0) >= 40:
        ok.append("size")
    if f["kind"] in ("electronics", "etc", "bags"):
        ok.append("practical")
    ok.append("basic")
    return ok


def choose_angle(f: dict, recent: list[str] | None = None) -> str:
    recent = recent or []
    el = eligible(f)
    for a in el:                       # 강한 근거(speed·code·compare·record)는 최근에 썼어도 우선
        if a in ("speed", "code", "compare") :
            return a
    fresh = [a for a in el if a not in recent[:2]]
    return (fresh or el)[0]


# ── 문장 조각 ────────────────────────────────────────────────────────────────
def _price_line(f: dict, seed: str) -> str:
    if f["was"]:
        return pick([f"정가 {usd(f['was'])} → {usd(f['now'])} ({f['pct']}% 할인)",
                     f"{usd(f['was'])}짜리가 {usd(f['now'])}, {f['pct']}% 할인",
                     f"{f['pct']}% 할인해서 {usd(f['now'])} (정가 {usd(f['was'])})"], seed + "p")
    return f"지금 가격 {usd(f['now'])}"


def _duty_line(f: dict, seed: str) -> str:
    if f["free"]:
        base = pick([f"${f['limit']} 아래라 관부가세 없이 받아요.",
                     f"면세한도 ${f['limit']} 안이라 세금 걱정 없어요.",
                     f"관부가세 없음(미국발 ${f['limit']} 이하)."], seed + "d")
        if f["room"] is not None and f["room"] < 25:
            base += f" 다만 한도까지 {usd(f['room'])}밖에 안 남아서, 다른 걸 같이 담으면 세금이 붙어요."
        return base
    eff = f" 관부가세까지 {won(f['krw_eff'])}." if f["krw_eff"] else ""
    return f"면세한도 ${f['limit']}을 넘어서 관부가세가 붙어요.{eff}"


def _won_line(f: dict, seed: str) -> str:
    return pick([f"원화로 {won(f['krw_now'])}, 여기에 배대지 배송비만 더하면 돼요.",
                 f"환율 계산하면 {won(f['krw_now'])}이에요.",
                 f"한국 돈으로 {won(f['krw_now'])}쯤이에요."], seed + "w")


QUESTIONS = {
    "brand": ["{brand} 입어보신 분, 사이즈 어떻게 나와요?", "{brand}는 이 가격 아니면 손이 안 가던데, 다들 어떠세요?",
              "이 가격이면 선물로도 괜찮겠죠?"],
    "season": ["올겨울 {item} 아직 안 사셨어요?", "겨울 {item}, 이 가격이면 하나 더 있어도 되겠죠?",
               "다들 겨울옷은 언제 사세요?"],
    "size": ["미국 사이즈, 평소보다 반 치수 작게 사세요 크게 사세요?", "직구할 때 사이즈 실패해본 적 있으세요?",
             "사이즈 고르는 본인만의 기준 있으세요?"],
    "practical": ["이 정도면 직구할 만한가요, 국내에서 사는 게 나을까요?", "이런 건 국내가랑 비교해보고 사시죠?",
                  "직구할 때 제일 먼저 보는 게 뭐예요?"],
    "speed": ["이런 딜, 몇 분 만에 결정하세요?", "품절 전에 잡아본 딜 있으세요?"],
    "code": ["결제창 코드 넣는 거 깜빡해본 적 있으세요?", "코드 딜은 놓치면 아깝죠, 다들 챙기세요?"],
    "compare": ["국내가랑 이 정도 차이면 직구하시겠어요?", "직구로 아낀 돈, 제일 크게 아낀 게 얼마였어요?"],
    "record": ["가격 오를 때까지 기다리시나요, 바로 사시나요?", "최저가 찍을 때 사는 편이세요?"],
    "basic": ["이 정도면 장바구니 담으시겠어요?", "이 가격, 직구해볼 만할까요?"],
}


def verdict(f: dict, angle: str = "") -> str | None:
    """
    딜온도 판단 한 줄 (11/25 추가). 딜보드 정보를 옮기는 데서 그치지 않고 '사도 되는지'를 말해준다.
    근거: 반응이 좋았던 글은 판단·맥락이 있는 글이었다(폴로 아동 스웨터 410회 vs 상품명+가격만 쓴 글 2~6회).
    숫자 근거가 있는 것만 말한다. 국내가는 네이버 최저가가 잡힌 딜만 비교한다(배대지 배송비는 별도).
    """
    pct = f.get("pct") or 0
    if not f.get("free"):
        if f.get("kr") and f.get("krw_eff"):
            cheaper = f["krw_eff"] < f["kr"] * 0.95
            return ("딜온도 판단: 관부가세를 넣어도 국내 최저가보다 싸요. 배대지 배송비만 확인하고 사세요." if cheaper else
                    "딜온도 판단: 관부가세까지 넣으면 국내 최저가와 비슷하거나 비싸요. 국내 구매가 나아요.")
        return "딜온도 판단: 세금이 붙는 딜이라, 국내 가격과 먼저 비교해보고 사세요."
    if f.get("kr_save") is not None and angle != "compare":
        if f["kr_save"] >= 15:
            return f"딜온도 판단: 국내 최저가보다 {f['kr_save']}% 싸서 직구할 만해요."
        if f["kr_save"] < 5:
            return "딜온도 판단: 국내 최저가와 차이가 거의 없어요. 배대지 배송비까지 생각하면 국내 구매가 나아요."
    if f.get("record_low") and angle != "record":
        return "딜온도 판단: 딜온도가 기록한 가격 중 가장 싸서, 살 생각이 있었다면 지금이 좋아요."
    if pct >= 60:
        return "딜온도 판단: 할인 폭이 크고 관부가세도 없어서 직구할 만해요."
    if pct >= 40:
        return "딜온도 판단: 괜찮은 가격이에요. 급하지 않다면 가격을 조금 더 지켜봐도 되는 할인 폭이에요."
    if pct:
        return "딜온도 판단: 할인 폭은 크지 않아요. 원래 사려던 사람에게만 추천해요."
    return None


def _q(angle: str, f: dict, seed: str) -> str:
    q = pick(QUESTIONS[angle], seed + "q")
    return q.format(brand=f["brand"] or "이 브랜드", item=f["item"] or "아이템")


# ── 각도별 글 ────────────────────────────────────────────────────────────────
def write(angle: str, f: dict, seed: str) -> str:
    name, item, brand = f["name"], f["item"] or "이 상품", f["brand"]
    g = f" ({f['gender']})" if f["gender"] else ""
    L: list[str] = []
    if angle == "speed":
        L = [f"미국 딜 커뮤니티에 올라온 지 {f['age_min']}분 만에 추천 {f['votes']}개 붙은 딜.", "",
             f"{name}{g} · {f['store']}", _price_line(f, seed), _duty_line(f, seed), "",
             pick(["추천이 이렇게 빨리 붙는 딜은 재고도 빨리 빠지는 편이에요.",
                   "반응이 빠른 딜이라 늦게 보면 품절일 수 있어요."], seed + "s"),
             _q(angle, f, seed)]
    elif angle == "code":
        L = [f"결제할 때 코드 {f['code']} 하나 넣으면 {usd(f['now'])}.", "",
             f"{name}{g} · {f['store']}",
             "코드 없이 사면 이 가격이 안 나와요" + (" (정가 " + usd(f["was"]) + ")" if f["was"] else "") + ".",
             _duty_line(f, seed), "", _q(angle, f, seed)]
    elif angle == "compare":
        L = [pick([f"{name}, 국내 최저가보다 {f['kr_save']}% 싸요.",
                   f"국내에서 {won(f['kr'])} 하는 {name}, 직구하면 {won(f['krw_eff'])}."], seed + "c"), "",
             f"{f['store']} {_price_line(f, seed)}", _duty_line(f, seed),
             "국내가는 네이버 쇼핑 최저가 기준이고, 배대지 배송비는 별도예요.", "", _q(angle, f, seed)]
    elif angle == "record":
        first = (f"{josa(name, '이/가')} 딜온도가 기록한 가격 중 오늘 제일 싸요."
                 if f["record_low"] else
                 f"{name}, 레딧에 올라온 과거 최저가 {usd(f['reddit_low'])}보다 지금이 싸거나 같아요.")
        L = [first, "", f"{f['store']} · {_price_line(f, seed)}",
             f"최근 기록 중 최고가는 {usd(f['hist_max'])}였어요." if f["record_low"] and f["hist_max"] else None,
             _duty_line(f, seed), "", _q(angle, f, seed)]
    elif angle == "brand":
        first = pick([f"정가 {usd(f['was'])}짜리 {name}, 지금 {usd(f['now'])}." if f["was"] else f"{name} {usd(f['now'])}.",
                      f"{josa(brand, '이/가')} 이 가격에 나오는 건 흔치 않아요.",
                      f"{name}{g}, 한국 돈으로 {won(f['krw_now'])}이에요."], seed + "b")
        L = [first, "",
             (f"{name}{g} · " if name not in first else "") + f"{f['store']}에서 {f['pct']}% 할인 중이에요.",
             _won_line(f, seed) if "한국 돈" not in first else None, _duty_line(f, seed), "",
             pick(["할인 폭이 큰 브랜드 딜은 인기 사이즈부터 빠져요.",
                   "이런 가격은 시즌 재고가 정리될 때 잠깐 나와요."], seed + "b2"),
             _q(angle, f, seed)]
    elif angle == "season":
        ph = season_phase()
        opts = [f"겨울 {josa(item, '을/를')} {f['pct']}% 할인에 살 수 있는 타이밍이에요."]
        if ph == "pre":
            opts += [f"지금 주문하면 본격적인 추위 전에 받는 {item}.", f"{name}{g}, 블프 전인데 벌써 {f['pct']}% 할인."]
        elif ph == "bf":
            opts += [f"{name}{g}, 블프·사이버먼데이 가격 {f['pct']}% 할인.", f"이번 주 지나면 다시 보기 힘든 겨울 {item} 가격."]
        else:
            opts += [f"블프 끝났는데도 {name}{g} {f['pct']}% 할인 중이에요.",
                     f"블프 놓쳤어도 괜찮아요. {name}{g}, 지금 {f['pct']}% 할인.",
                     f"한겨울에 바로 입을 {item}, 지금 주문하면 2주 안팎이면 받아요."]
        L = [pick(opts, seed + "se"), "",
             f"{f['store']} · {_price_line(f, seed)}", _duty_line(f, seed),
             "배대지를 거쳐도 보통 2주 안팎이면 받아요.", "", _q(angle, f, seed)]
    elif angle == "size":
        L = [pick([f"{item} 직구는 사이즈가 반이에요.",
                   f"{name}{g}, {f['pct']}% 할인이면 사이즈 모험해볼 만해요.",
                   f"{usd(f['now'])}짜리 {name}, 사이즈만 맞으면 이득이에요."], seed + "sz"), "",
             f"{f['store']} · {_price_line(f, seed)}", _duty_line(f, seed),
             pick(["미국 사이즈는 브랜드마다 달라서, 상품 페이지 사이즈표를 꼭 보고 고르세요.",
                   "신발은 US 사이즈를 mm로 바꿔서 확인하세요. 같은 US 8도 브랜드마다 달라요.",
                   "후기에 'runs small/large'가 있는지 먼저 보면 실패가 줄어요."], seed + "sz2"), "",
             _q(angle, f, seed)]
    elif angle == "practical":
        L = [pick([f"{name}, {usd(f['now'])}에 관부가세 {'없음' if f['free'] else '포함 ' + won(f['krw_eff'])}.",
                   f"{name} 살 때 볼 건 두 가지예요. 가격이랑 면세한도.",
                   f"{_price_line(f, seed)}, {name}."], seed + "pr"), "",
             f"{f['store']} 판매가예요.", _duty_line(f, seed), _won_line(f, seed),
             "무선 기능이 있는 기기는 미국발이어도 면세한도가 $150이에요." if f["limit"] == 150 else None, "",
             _q(angle, f, seed)]
    else:  # basic
        L = [pick([f"{name}{g}, {_price_line(f, seed)}.",
                   f"{f['store']}에 {name} {f['pct']}% 할인 떴어요." if f["pct"] else f"{f['store']}에 {name} 떴어요.",
                   f"{usd(f['now'])}에 {name}."], seed + "ba"), "",
             _duty_line(f, seed), _won_line(f, seed), "", _q(angle, f, seed)]
    # 판단 한 줄은 마지막 질문 바로 앞에 넣는다(질문은 답글을 부르는 장치라 맨 끝에 둔다)
    v = verdict(f, angle)
    if v and L:
        L = L[:-1] + [v, L[-1]]
    text = "\n".join(x for x in L if x is not None)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > 500 and v:          # 스레드 500자 — 넘치면 질문이 잘리지 않게 판단 줄을 뺀다
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(x for x in L if x is not None and x != v)).strip()
    return text


# ── 첫 줄 훅 (11/28 추가) ─────────────────────────────────────────────────────
# 타임라인에서 손가락을 멈추게 하는 첫 줄 10종. 각도(angle)가 '무슨 얘기를 할지'라면 훅은 '첫 줄을 어떻게 던질지'.
# 원칙
#   · 숫자는 facts() 값만 쓴다. 조건이 맞을 때만 그 훅을 쓴다(사실과 어긋나는 첫 줄은 절대 안 나가게).
#   · krw_effective 는 '관부가세 포함·배대지 배송비 제외' 추정가다. 그래서 '배송비까지 다 넣고도' 같은 말은 쓰지 않는다.
#     배송비 통념 훅(shipmyth)만 예외: 국내가와 차이가 SHIP_MYTH_MIN원 이상이고 옷·신발·가방일 때만
#     '배대지 배송비 내도 남아요'라고 말한다(이 품목들의 배대지비는 보통 이보다 훨씬 적다는 가정 — 추정).
#   · 국내가 비교 훅은 본문에 '네이버 쇼핑 최저가 기준 · 배대지 배송비 별도' 줄을 반드시 붙인다.
#   · 최근 HOOK_AVOID 개 글에 쓴 훅은 피한다. 쓸 훅이 없으면 각도의 원래 첫 줄을 쓴다(그것도 다양성의 일부).
#   · 결제 코드 각도는 코드가 첫 줄에 있어야 해서 훅을 쓰지 않는다.
#   · 끄려면 THREADS_HOOKS=0
import os as _os
HOOKS_ON = (_os.environ.get("THREADS_HOOKS") or "1").strip() not in ("0", "off", "false")
HOOK_AVOID = int(_os.environ.get("THREADS_HOOK_AVOID", "4"))
SHIP_MYTH_MIN = int(_os.environ.get("THREADS_SHIP_MYTH_MIN", "50000"))
HOOK_KR = {"diff": "국내가 차액", "assert": "단정(손해)", "ratio": "국내가 대비 %", "shipmyth": "통념 뒤집기(배송비)",
           "dutymyth": "통념 뒤집기(관부가세)", "trap": "할인율 함정 경고", "hot": "미국 반응", "won": "원화 가격",
           "pct": "할인율 반전", "calc": "계산 결론"}
KR_HOOKS = {"diff", "assert", "ratio", "shipmyth", "dutymyth", "trap"}     # 국내 최저가가 있어야 쓰는 훅


def hook_eligible(f: dict, angle: str, has_verdict: bool) -> list[str]:
    """쓸 수 있는 훅 — 근거가 강한 순서. 조건이 사실을 보장한다."""
    if angle in ("code", "record"):           # 코드·기록 최저가는 원래 첫 줄이 가장 강한 근거
        return []
    pct, d, s = f.get("pct") or 0, f.get("kr_diff"), f.get("kr_save")
    big = f["premium"] or (f.get("krw_was") or 0) >= 200_000
    ok = []
    if d and s is not None and s >= 15 and d >= 50_000:
        ok.append("diff")
    if d and s is not None and s >= 30 and d >= 50_000:      # '손해'라고 단정하려면 차이가 커야 한다
        ok.append("assert")
    if f.get("kr_ratio") and f["kr_ratio"] <= 70:
        ok.append("ratio")
    if d and d >= SHIP_MYTH_MIN and f["kind"] in ("clothes", "shoes", "bags"):
        ok.append("shipmyth")
    if not f["free"] and d and s is not None and s >= 10:
        ok.append("dutymyth")
    if f.get("kr") and f.get("krw_eff") and pct >= 40 and s is not None and s < 5:
        ok.append("trap")
    if f["rising"] and f.get("votes") and f.get("age_min") is not None:
        ok.append("hot")
    if f.get("krw_eff") and big and pct >= 40:
        ok.append("won")
    if pct >= 50 and f.get("krw_eff"):
        ok.append("pct")
    if has_verdict:
        ok.append("calc")
    if angle == "compare":                     # 국내가 비교 글은 국내가 훅만
        ok = [h for h in ok if h in KR_HOOKS]
    elif angle == "speed":                     # 속도 글은 미국 반응 훅만
        ok = [h for h in ok if h == "hot"]
    return ok


def hook_text(h: str, f: dict, seed: str) -> str:
    """
    첫 줄 훅. 12/04: 후킹 문형 100선(경고·반전·비밀·질문형)을 딜 사실에 맞춰 옮겼다.
    문형은 바꿔도 숫자·주장은 hook_eligible 조건이 보장하는 것만 쓴다(과장·없는 사실 금지).
    """
    name, pct = f["name"], f.get("pct")
    d = f.get("kr_diff") or 0
    kr = f.get("kr")
    # 면세 딜은 본문 원화 줄(_won_line)과 같은 환율 값으로 맞춘다(숫자가 글 안에서 달라 보이지 않게)
    eff = won(f.get("krw_now") if f["free"] else f.get("krw_eff"))
    duty = "관부가세 없이" if f["free"] else "관부가세까지 넣고"
    if h == "diff":
        return pick([f"국내 최저가보다 {won(d)} 싸요. 관부가세까지 넣고도.",
                     f"설마 아직도 {name}, 국내 최저가 주고 사세요? 직구가 {won(d)} 싸요.",       # 설마 아직도 ~?
                     f"이게 국내 {won(kr)}짜리랑 같은 상품이라고요? {name}, 직구로 {won(f.get('krw_eff'))}."],  # 이게 ~랑 똑같다고?
                    seed + "hd")
    if h == "assert":
        return pick([f"지금 국내에서 {name} 사면 {won(d)} 더 내는 거예요.",
                     f"국내 최저가만 보고 결제하지 마세요. {name}, 직구가 {won(d)} 쌉니다."],   # ~만 보고 ~하지 마세요
                    seed + "ha")
    if h == "ratio":
        return pick([f"{name}, 국내 최저가의 {f['kr_ratio']}% 가격이에요({'관부가세 없음' if f['free'] else '관부가세 포함'}).",
                     f"사람들이 잘 모르는 {name} 진짜 가격: 국내 최저가의 {f['kr_ratio']}%."], seed + "hr")
    if h == "shipmyth":
        return pick([f"직구는 배송비 때문에 손해라고요? {josa(name, '은/는')} 국내보다 {won(d)} 싸서, 배대지 배송비를 내도 남아요.",
                     f"배송비 무서워서 직구 안 하셨죠? {josa(name, '은/는')} 배대지비를 내도 국내보다 {won(d)} 남아요."],
                    seed + "hs")
    if h == "dutymyth":
        return pick([f"관부가세 무서워서 직구 안 하셨죠? {josa(name, '은/는')} 세금 다 내도 국내보다 {won(d)} 싸요.",
                     f"면세한도 넘는다고 넘기지 마세요. {josa(name, '은/는')} 관부가세 내도 국내보다 싸요.",
                     f"관부가세 붙는다고 그냥 넘기셨나요? '국내가'도 계산해 보셨나요? 세금 내도 {won(d)} 싸요."],
                    seed + "hm")
    if h == "trap":
        how = "원화로" if f["free"] else "관부가세까지 넣고"
        tail = ("국내 최저가가 더 싸요." if f["krw_eff"] >= f["kr"] else f"국내 최저가랑 {won(d)} 차이예요.")
        return pick([f"할인율 {pct}%에 혹하지 마세요. {how} 따지면 {tail}",
                     f"'{pct}% 할인' 함부로 믿지 마세요. {how} 따지면 {tail}",                    # 함부로 믿지 마세요
                     f"이래서 할인율만 보고 사면 안 됩니다. {pct}% 할인인데 {how} 따지면 {tail}"],   # 이래서 ~하면 안 됩니다
                    seed + "ht")
    if h == "hot":
        return pick([f"미국에서 올라온 지 {f['age_min']}분 만에 추천 {f['votes']}개 붙은 딜. 한국 돈으로는 {eff}.",
                     f"미국에서 지금 난리 난 딜: {f['age_min']}분 만에 추천 {f['votes']}개. 한국 돈 {eff}."],   # 해외에서 난리 난
                    seed + "hh")
    if h == "won":
        return pick([f"{name}, {duty} {eff}.",
                     f"{name}, 한국 돈으로 {eff}({'관부가세 없음' if f['free'] else '관부가세 포함'}).",
                     f"빨리 알았으면 좋았을 {name} 직구 가격, {duty} {eff}."], seed + "hw")              # 빨리 알았으면 좋았을
    if h == "pct":
        return pick([f"{pct}% 할인. 근데 진짜 볼 숫자는 한국 돈 {eff}.",
                     f"-{pct}%. 할인율보다 중요한 건 원화 가격, {eff}.",
                     f"할인율만 보고 결정하지 마세요. {name} {pct}% 할인, 진짜 볼 숫자는 {eff}."], seed + "hp")
    if h == "calc":
        return pick(["관부가세·환율 계산 끝냈어요. 결론은 아래에.",
                     f"{name}, 직구할 만한지 계산해봤어요.",
                     f"{name}, 이 가격이면 직구하는 게 맞나요? 계산해봤어요."], seed + "hc")             # 이거 이렇게 하는 거 맞나요?
    return ""


def choose_hook(f: dict, angle: str, has_verdict: bool, recent: list[str] | None, seed: str) -> str | None:
    if not HOOKS_ON:
        return None
    el = hook_eligible(f, angle, has_verdict)
    used = set((recent or [])[:HOOK_AVOID])
    fresh = [h for h in el if h not in used]
    if not fresh:
        return None
    # 근거가 강한 것 앞쪽 2개 중에서 골라, 같은 조건의 딜이 연달아 와도 첫 줄이 조금씩 달라지게
    return pick(fresh[:2], seed + "hk")


KR_NOTE = "국내가는 네이버 쇼핑 최저가(조회 시점) 기준이고, 배대지 배송비는 별도예요."


def apply_hook(text: str, h: str, f: dict, seed: str) -> str:
    """각도 글의 첫 줄을 훅으로 바꾸고, 상품명·국내가 기준 줄이 빠지지 않게 보탠다."""
    lines = text.split("\n")
    rest = lines[1:]
    head = hook_text(h, f, seed)
    if not head:
        return text
    body = "\n".join(rest)
    out = [head]
    if f["name"] not in head and f["name"] not in body:
        g = f" ({f['gender']})" if f["gender"] else ""
        out += ["", f"{f['name']}{g} · {f['store']}"]
        rest = rest[1:] if rest and rest[0] == "" else rest
    out += rest
    if h in KR_HOOKS and "네이버 쇼핑" not in body:
        q = len(out) - 1                       # 질문(맨 끝) 바로 앞
        out.insert(q, KR_NOTE)
    t = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    if len(t) > 500:                           # 넘치면 판단 줄부터 뺀다(질문이 잘리지 않게)
        t = "\n".join(x for x in t.split("\n") if not x.startswith("딜온도 판단:"))
    return t


REPLY_TAILS = ["팔로우해두면 이런 딜을 피드에서 바로 볼 수 있어요.",
               "이런 딜을 매일 골라서 계속 올려요.",
               "가격은 수시로 바뀌니 결제 전에 한 번 더 확인하세요.",
               "다른 사이즈·색상은 링크에서 확인하세요."]


def compose(d: dict, fx: float | None = None, recent_angles: list[str] | None = None,
            recent_openers: list[str] | None = None, now: dt.datetime | None = None,
            recent_hooks: list[str] | None = None) -> dict:
    f = facts(d, fx, now)
    angle = choose_angle(f, recent_angles)
    day = (now or dt.datetime.now(KST)).strftime("%Y%m%d")
    seed = f"{f['title']}{day}"
    hook = choose_hook(f, angle, bool(verdict(f, angle)), recent_hooks, seed)
    text = write(angle, f, seed)
    if hook:
        text = apply_hook(text, hook, f, seed)
    # 최근 글과 첫 문장이 같으면 다른 문형으로 다시 쓴다
    for i in range(3):
        if not recent_openers or text.split("\n")[0] not in recent_openers:
            break
        text = write(angle, f, seed + str(i))
        if hook:
            text = apply_hook(text, hook, f, seed + str(i))
    link = d.get("buy_url") or d.get("url")
    reply = f"상품 링크: {link}\n{pick(REPLY_TAILS, seed + 'r')}"
    if d.get("buy_url") and d.get("buy_url") != d.get("url"):
        reply = "이 링크는 제휴 링크로, 구매 시 일정액의 수수료를 제공받습니다.\n" + reply
    probs = problems(f)
    st = stale_season(text + "\n" + reply, now)
    if st:
        probs.append(st)
    return {"text": text[:500], "reply": reply[:500], "angle": angle, "hook": hook or "",
            "problems": probs, "facts": f}


def roundup(deals: list[dict], fx: float | None = None, now: dt.datetime | None = None) -> dict:
    """비슷한 시간에 승인된 딜 여러 개를 '모아보기' 글 하나로 (최대 5개 — 답글 링크 5개 제한)."""
    now = now or dt.datetime.now(KST)
    fs = [facts(d, fx, now) for d in deals[:5]]
    kinds = {f["kind"] for f in fs}
    label = {"shoes": "신발", "clothes": "옷", "bags": "가방·잡화", "electronics": "전자기기"}.get(next(iter(kinds)), "") \
        if len(kinds) == 1 else ""
    allfree = all(f["free"] for f in fs)
    head = pick([f"아는 사람만 담아가는 직구 {label + ' ' if label else ''}딜 {len(fs)}개.",             # 아는 사람만 몰래 쟁이는
                 f"오늘 들어온 직구 {label + ' ' if label else ''}딜 {len(fs)}개, 한 번에 볼게요.",
                 f"{'관부가세 없는 ' if allfree else ''}{label + ' ' if label else ''}딜 {len(fs)}개 모아봤어요.",
                 f"지금 살 만한 직구 {label + ' ' if label else ''}딜 {len(fs)}개."], now.strftime("%Y%m%d%H"))
    lines = [head, ""]
    for i, f in enumerate(fs, 1):
        price = f"{usd(f['was'])} → {usd(f['now'])}" if f["was"] else usd(f["now"])
        pct = f" ({f['pct']}%)" if f["pct"] else ""
        lines.append(f"{i}. {f['name']} {price}{pct}")
    lines += ["", "모두 미국발 면세한도 안이라 관부가세 없어요." if allfree else "면세한도는 상품마다 달라요. 카드 이미지에서 확인하세요.",
              "", pick(["이 중에 하나만 고른다면 몇 번이에요?", "다들 몇 번이 제일 끌려요?",
                        "몇 번이 가장 베스트인가요?"], now.strftime("%Y%m%d"))]
    links = [f"{i}. {d.get('buy_url') or d.get('url')}" for i, d in enumerate(deals[:5], 1)]
    reply = "\n".join(links)
    if any(d.get("buy_url") and d.get("buy_url") != d.get("url") for d in deals[:5]):
        reply = "일부 링크는 제휴 링크로, 구매 시 일정액의 수수료를 제공받습니다.\n" + reply
    return {"text": "\n".join(lines)[:500], "reply": reply[:500], "angle": "roundup"}

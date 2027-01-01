"""
deal_writer.py — 딜 하나를 '상품 특성에 맞는 각도'로 소개하는 스레드 글 작성기 (규칙 기반, 비용 0)

왜 바꿨나 (11/6 실측)
  템플릿 하나로 쓴 딜 글 7개 조회수 0~3, 같은 기간 정보성 글은 0~170.
  매번 같은 틀(브랜드 품목 → N% 할인 → 관부가세 없음 → 사이즈 빠져요 → 질문)이라
  읽는 사람이 첫 줄만 보고 넘기고, 딜보드 정보를 옮긴 것뿐이라 '왜 사야 하는지'가 없었다.

원칙
  · 숫자(가격·할인율·원화·면세한도·국내가)는 전부 코드가 계산한다. 문장은 숫자를 '설명'만 한다.
  · 말투(VOICES)별로 통째 쓴 글을 고르고, 장면·팁·질문은 품목군(GROUPS)에서 뽑아 상품과 어긋나지 않게 한다.
  · 최근 쓴 글·말투·첫 줄은 피해서 연달아 같은 느낌이 나지 않게 한다.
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
          "a.co": "Amazon", "amzn.to": "Amazon", "amzn.com": "Amazon", "ebay.io": "eBay", "mcys.co": "Macy's",
          "shop.simon.com": "Simon", "dkny.com": "DKNY",
          # 수집기 내부 이름(slickdeals:xxx, laptop:xxx)
          "macys_sale": "Macy's", "woot": "Woot", "merrell": "Merrell", "greatclips": "Great Clips",
          "shopsimon": "Simon", "dickssportinggoods": "Dick's", "puma": "PUMA", "googlestore": "Google Store",
          "als.com": "Al's"}


def internal_name(src: str) -> bool:
    """판매처를 알 수 없는 내부 분류 이름."""
    return src in ("deals", "camelcamelcamel") or ("_" in src and src not in STORES)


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
                 or STORES.get(src, src.split(".")[0].capitalize() if src and not internal_name(src) else "미국 쇼핑몰"),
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
    # 국내가 비교는 도착 총액 상한(배대지비 포함). 총액이 없으면 관부가세 포함·배대지비 제외 금액
    cmp = f["total"] = d.get("total_krw_max")
    cmp = cmp or f["krw_eff"]
    f["kr_save"] = round((1 - cmp / f["kr"]) * 100) if f["kr"] and cmp else None
    f["kr_diff"] = (f["kr"] - cmp) if f["kr"] and cmp else None
    f["kr_ratio"] = round(cmp / f["kr"] * 100) if f["kr"] and cmp else None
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


MAX_USD = 5000


def problems(f: dict) -> list[str]:
    """
    게시 전에 막아야 할 문제 — 자동 게시를 멈추고 미리보기(✅)로 묻는다. 추천 딜 자동 선정에서도 제외한다.
    11/18 강화: 깨진 상품명 · 브랜드 없음 · 가격이 안 내렸거나 오른 딜.
    """
    out = []
    if not f["now"]:
        out.append("가격을 모르는 딜이에요.")
    elif f["now"] > MAX_USD:      # 12/12 사고: 쇼핑몰이 원화(68,400원)를 주면 달러로 읽어 '약 1억 원' 글이 올라갔다
        out.append(f"가격이 {usd(f['now'])}로 읽혔어요. 원화 등 다른 통화일 수 있으니 상품 페이지에서 확인하세요.")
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


# ── 품목군 (12/12): 사이즈 팁·질문·장면이 상품과 어긋나지 않게 큰 분류(kind)보다 잘게 나눈다 ───────────
GROUP_ITEMS = {
    "outer": ("블레이저", "수트 재킷", "수트 세트", "수트", "패딩", "롱패딩", "다운 재킷", "다운 코트", "파카", "트렌치코트",
              "피코트", "오버코트", "코트", "재킷", "셔츠 재킷", "베스트", "레인 재킷", "바람막이", "플리스 재킷", "트랙 재킷", "아노락"),
    "knit": ("가디건", "스웨터", "풀오버", "터틀넥", "후드티", "맨투맨", "모크넥 상의", "크루넥 상의", "반집업"),
    "top": ("폴로셔츠", "티셔츠", "셔츠", "블라우스", "상의", "나시", "바디수트", "헨리넥 티"),
    "bottom": ("스웨트팬츠", "조거팬츠", "레깅스", "청바지", "치노팬츠", "슬랙스", "바지", "반바지", "스커트", "미니스커트", "미디스커트"),
    "dress": ("원피스", "맥시 원피스", "점프수트"),
    "sneaker": ("러닝화", "트레일 러닝화", "스니커즈", "운동화", "신발", "축구화"),
    "boot": ("등산화", "첼시부츠", "롱부츠", "앵클부츠", "부츠"),
    "sandal": ("샌들", "슬리퍼", "뮬", "클로그"),
    "shoe": ("로퍼", "옥스퍼드화", "더비슈즈", "펌프스", "메리제인 슈즈", "발레 플랫", "플랫슈즈", "힐", "웨지힐"),
    "bag": ("크로스백", "숄더백", "토트백", "호보백", "사첼백", "클러치", "벨트백", "백팩", "더플백", "여행 가방", "가방"),
    "luggage": ("기내용 캐리어", "캐리어"),
    "wallet": ("지갑", "카드지갑"),
    "acc": ("벨트", "머플러", "비니", "모자", "장갑"),
    "eyewear": ("선글라스",),
    "jewel": ("시계", "목걸이", "팔찌", "귀걸이", "반지"),
    "basics": ("양말", "속옷", "속옷 상의", "잠옷 세트", "로브"),
    "electronics": ("무선 이어폰", "헤드폰", "스피커", "스마트워치", "태블릿", "노트북", "모니터", "SSD", "키보드", "마우스",
                    "미니PC", "데스크톱 PC", "컴퓨터"),
}


def group(f: dict) -> str:
    it = f.get("item") or ""
    best, length = "etc", 0
    for g, items in GROUP_ITEMS.items():
        for x in items:                      # 가장 긴 품목명 우선: '셔츠 재킷'은 셔츠가 아니라 재킷
            if len(x) > length and (it == x or it.endswith(" " + x)):
                best, length = g, len(x)
    return best


# (장면 한 줄, 팁, 질문) — 장면은 사실 주장이 아닌 '상황'만 말한다(재고·인기 같은 근거 없는 말 금지)
GROUPS = {
    "outer": (["겉옷 하나 바꾸면 겨울 사진이 다 달라져요. 오늘 후보는 {name}.",
               "매일 같은 겉옷만 입고 나가는 분, {name} 보고 가세요.",
               "옷장 앞에서 '입을 게 없네' 했다면 {name} 차례예요."],
              ["겉옷은 안에 니트까지 입을 걸 생각해 어깨·가슴 실측을 보세요.", "미국 사이즈는 품이 넉넉한 편이라 실측표 확인이 먼저예요."],
              ["겉옷은 정사이즈로 가세요, 한 치수 올리세요?", "올겨울 겉옷, 새로 장만하셨어요?"]),
    "knit": (["집에서도 밖에서도 손이 가는 옷, 결국 이런 거예요. {name}.",
              "아침에 고민하기 싫은 날 그냥 꺼내 입을 {name}.",
              "보풀 난 거 아직 입고 계시면 {name} 한번 보세요."],
             ["니트·맨투맨은 총장과 소매 길이를 지금 입는 옷과 비교해 보세요.", "소재 혼용률은 상품 페이지에서 꼭 확인하세요."],
             ["딱 맞게 입는 편이세요, 넉넉하게 입는 편이세요?", "이런 건 색 고르는 게 더 어렵죠, 무슨 색 사세요?"]),
    "top": (["기본템은 한 번 잘 사두면 일주일이 편해요. {name}.",
             "목 늘어난 티셔츠 버릴 때 됐다면 {name}.",
             "출근룩 고민 줄여주는 쪽으로 {name} 하나 골라봤어요."],
            ["상의는 가슴 단면 실측이 제일 정확해요.", "건조기를 쓰신다면 면 소재는 줄어들 수 있어 여유 있게 고르세요."],
            ["같은 옷 색깔별로 사는 편이세요?", "상의는 국내 사이즈에서 몇 치수 내려 사세요?"]),
    "bottom": (["바지는 핏 하나 맞으면 몇 년 가죠. {name}.",
                "맨날 입는 바지 무릎 나왔다면 {name} 보세요."],
               ["하의는 허리(W)와 기장(L) 표기를 따로 확인하세요.", "기장이 길면 수선비까지 계산해 두세요."],
               ["직구 바지, 기장 수선 감수하세요?", "허리 사이즈 실패해본 적 있으세요?"]),
    "dress": (["약속 전날 '뭐 입지' 하는 분, {name} 먼저 보세요.",
               "위아래 고를 필요 없이 한 벌로 끝. {name}."],
              ["원피스는 총장을 내 키에 대보는 게 제일 중요해요.", "모델 키와 착용 사이즈를 같이 보면 실패가 줄어요."],
              ["원피스 직구, 기장 때문에 망설인 적 있으세요?", "이건 출근용일까요, 약속용일까요?"]),
    "sneaker": (["신발장에 하나 더 놓을 자리 있죠? {name}.",
                 "밑창 닳은 운동화 아직 신고 계시면 {name}.",
                 "많이 걷는 날 뭐 신을지 정해드릴게요. {name}."],
                ["신발은 US 사이즈를 mm로 바꿔 확인하세요. 같은 US 8도 브랜드마다 달라요.", "발볼이 넓으면 D·2E 같은 폭 표기를 꼭 보세요."],
                ["운동화는 반 치수 크게 사세요, 딱 맞게 사세요?", "몇 mm 신으세요? 직구 사이즈 팁 있으면 나눠 주세요."]),
    "boot": (["발 시린 계절에 신발장에서 제일 먼저 꺼낼 {name}.",
              "코트에 뭐 신을지 애매하면 답은 {name}."],
             ["부츠는 두꺼운 양말까지 생각해 사이즈를 고르세요.", "신발은 US 사이즈를 mm로 바꿔 확인하세요."],
             ["부츠는 한 치수 크게 사세요?", "겨울 신발 몇 켤레로 버티세요?"]),
    "sandal": (["문 앞에 두고 제일 자주 신게 되는 건 결국 {name}.",
                "편한 거 하나면 충분한 분께 {name}."],
               ["US 사이즈만 있고 반 치수가 없는 모델이 많아요. mm 환산표를 보세요."],
               ["집 앞용으로 쓰세요, 외출용으로 쓰세요?", "이런 신발은 딱 맞게 신으세요?"]),
    "shoe": (["신발 하나로 옷차림이 달라 보이는 날, {name}.",
              "갖춰 입어야 하는 날 꺼낼 {name}."],
             ["구두류는 발볼 표기(M·W)와 길들이는 시간을 생각하세요.", "신발은 US 사이즈를 mm로 바꿔 확인하세요."],
             ["구두는 딱 맞게 사서 늘리는 편이세요?", "이런 신발, 어떤 옷에 신으실 거예요?"]),
    "bag": (["가방 안에서 뭐 찾다 지친 분, {name} 보세요.",
             "지금 드는 가방 모서리 해졌으면 {name}.",
             "선물로 가방 고민 중이라면 {name} 하나만 보고 가세요."],
            ["가방은 가로·세로 치수를 cm로 바꿔 지금 드는 가방과 비교해 보세요.", "노트북·A4가 들어가야 하면 내부 치수를 꼭 확인하세요."],
            ["가방은 큰 게 좋으세요, 작은 게 좋으세요?", "내가 들 건가요, 선물할 건가요?"]),
    "luggage": (["바퀴 덜컹거리는 캐리어로 또 여행 가실 거예요? {name}.",
                 "다음 여행 잡았다면 짐가방부터. {name}."],
                ["캐리어는 부피 배송비가 붙어 배대지비를 먼저 계산해야 해요.", "기내용은 항공사 허용 규격(3변 합)을 확인하세요."],
                ["캐리어는 직구할 만하다고 보세요?", "다음 여행 어디로 가세요?"]),
    "wallet": (["계산할 때 꺼내기 민망한 지갑이라면 {name}.",
                "부담 없이 좋아할 선물 찾는 분, {name}."],
               ["카드 칸 수와 지폐 수납 여부를 먼저 보세요. 원화 지폐는 달러보다 커요."],
               ["장지갑파세요, 반지갑파세요?", "지갑은 직접 사세요, 선물 받으세요?"]),
    "acc": (["같은 옷도 달라 보이게 하는 제일 싼 방법, {name}.",
             "작은 선물 하나 필요할 때 {name}."],
            ["작은 잡화는 다른 물건과 같이 담아 배송비를 아끼세요(합산 면세한도는 확인)."],
            ["이런 건 어떤 색으로 사세요?", "본인용이에요, 선물용이에요?"]),
    "eyewear": (["얼굴에 맞는 하나 찾으면 사진이 달라져요. {name}.",
                 "운전할 때 눈 찡그리는 분, {name} 보고 가세요."],
                ["선글라스는 렌즈 너비(mm)를 지금 쓰는 안경과 비교하세요.", "아시안 핏(코받침 높은 모델) 여부를 확인하세요."],
                ["선글라스는 써보고 사야 한다파세요, 직구파세요?", "큰 프레임, 작은 프레임 어느 쪽이세요?"]),
    "jewel": (["매일 차는 거 하나 바꾸고 싶었다면 {name}.",
               "기념일이 다가온다면 {name} 적어두세요."],
              ["크기(mm)와 길이는 상품 페이지 치수를 자로 재보고 고르세요.", "보증이 국내에서 되는지는 사기 전에 확인하세요."],
              ["이건 나를 위한 선물인가요, 누구 줄 건가요?", "액세서리는 골드파세요, 실버파세요?"]),
    "basics": (["구멍 나기 전엔 안 바꾸게 되는 것, {name}.",
                "살 때 몰아서 사두면 편한 {name}."],
               ["묶음 상품은 개당 가격으로 비교하세요."],
               ["이런 건 몰아서 사두는 편이세요?", "속옷·양말도 직구해 보셨어요?"]),
    "electronics": (["살까 말까 장바구니에 넣어만 뒀다면, {name}.",
                     "지금 쓰는 게 버벅거리기 시작했다면 {name}.",
                     "책상 위 장비 바꿀 때 됐나요? {name}."],
                    ["전자제품은 국내 AS 가능 여부와 전원 규격(프리볼트)을 먼저 확인하세요.", "모델명 끝자리까지 맞춰 국내가와 비교하세요."],
                    ["이런 건 직구파세요, 국내 정발파세요?", "지금 쓰는 건 몇 년 되셨어요?"]),
    "etc": (["장바구니에 담아두고 잊기 전에 한 번 보세요. {name}.",
             "필요했던 분은 여기서 멈추세요. {name}."],
            ["결제 전에 구성·크기·전압을 상품 페이지에서 확인하세요."],
            ["이 가격, 직구해볼 만할까요?", "이런 건 국내랑 직구 중 어디서 사세요?"]),
}
KIDS = (["금방 크는 아이 옷, 정가 주기 아까웠다면 {name}.", "아이 것 먼저 챙기는 분, {name} 보고 가세요."],
        ["아동 사이즈는 나이보다 키·몸무게 기준표를 보세요. 한 치수 크게가 오래 입어요."],
        ["아이 옷은 몇 치수 크게 사세요?", "아이 것 직구해 보셨어요?"])


# 질문을 더해 같은 품목이 연달아 와도 덜 겹치게
MORE_QUESTIONS = {
    "outer": ["이거 색 뭐가 제일 무난할까요?", "겉옷에 얼마까지 쓰세요?", "패딩파세요, 코트파세요?"],
    "knit": ["겨울에 니트 몇 벌로 버티세요?", "후드파세요, 맨투맨파세요?", "이건 안에 받쳐 입을까요, 단독일까요?"],
    "top": ["흰색이랑 검정 중에 뭐 먼저 사세요?", "이런 건 몇 장씩 쟁이세요?", "오버핏이세요, 정핏이세요?"],
    "bottom": ["와이드세요, 슬림이세요?", "바지 살 때 제일 먼저 뭐 보세요?"],
    "dress": ["이건 코트 안에 입을 만할까요?", "원피스에는 운동화세요, 부츠세요?"],
    "sneaker": ["흰 운동화 때 타는 거 감당되세요?", "지금 신는 건 몇 년 됐어요?", "이 색 어때요?"],
    "boot": ["부츠에 양말 뭐 신으세요?", "첫눈 오기 전에 장만하는 편이세요?"],
    "sandal": ["겨울에 여름 신발 사두는 편이세요?", "이건 집사람이세요, 밖사람이세요?"],
    "shoe": ["구두 신을 일 한 달에 몇 번이세요?", "발 편한 게 먼저세요, 모양이 먼저세요?"],
    "bag": ["이 색 질릴까요, 오래 들까요?", "가방에 뭐 그렇게 많이 넣고 다니세요?", "미니백에 핸드폰만 들어가면 되시나요?"],
    "luggage": ["캐리어는 하드세요, 소프트세요?", "여행 갈 때 짐 많은 편이세요?"],
    "wallet": ["아직 현금 들고 다니세요?", "지갑 몇 년 쓰세요?"],
    "acc": ["이런 거 하나로 분위기 바꾸는 편이세요?", "받으면 좋아할 사람 떠오르세요?"],
    "eyewear": ["이 테 얼굴형 탈까요?", "선글라스 몇 개 돌려 쓰세요?"],
    "jewel": ["매일 차는 편이세요, 특별한 날만이세요?", "받는 게 좋으세요, 직접 고르는 게 좋으세요?"],
    "basics": ["양말 구멍 나면 바로 버리세요?", "이런 건 언제 바꾸세요?"],
    "electronics": ["지금 뭐 쓰고 계세요?", "세일 때만 바꾸세요, 고장 나야 바꾸세요?", "이 급이면 충분할까요?"],
    "etc": ["이거 쓸 데 있는 분?", "살까 말까 할 때 기준 있으세요?"],
}


def group_text(f: dict) -> tuple:
    if f.get("gender") == "아동용":
        return KIDS
    g = group(f)
    scenes, tips, questions = GROUPS[g]
    return scenes, tips, questions + MORE_QUESTIONS[g]


# ── 글 모음 (12/12 2차) ────────────────────────────────────────────────────────
# 조각을 틀에 끼우면 글마다 뼈대가 같아 자동 게시로 읽힌다 → 말투(VOICES)별로 '통째로 쓴 글'을 두고 고른다.
# 길이·줄 수·반말/존댓말·질문 유무가 글마다 다르다. 가격 외 세부(관부가세·확인 시각)는 카드 이미지에도 있다.
# 원칙: 숫자는 facts() 값만. 사 봤다·써 봤다 같은 없는 경험, 근거 없는 재고·인기 말은 쓰지 않는다.
# 자리표: {name} {name은} {name이} {name을} {brand} {now} {was} (달러) {nowb} {wasb} (불) {pct} {tenth}
#         {won}(약 n만 n천 원) {wonr}(n만 원대) {save}(원화 절약) {off}(달러 절약) {store} {scene} {tip} {q}
#         {gap}(국내가 차이) {kr_ratio} {code} {age} {votes}
# 각 글 앞의 문자열은 쓸 수 있는 조건(모두 만족해야 함). '' 는 언제나.
import os as _os
HOOK_AVOID = int(_os.environ.get("THREADS_HOOK_AVOID", "25"))     # 최근 이만큼 쓴 글은 다시 안 쓴다
VOICE_AVOID = 3
SHIP_MYTH_MIN = int(_os.environ.get("THREADS_SHIP_MYTH_MIN", "50000"))

VOICES: dict[str, list[tuple[str, str]]] = {
    "혼잣말": [
        ("was p50", "아니 {name} {wasb}짜리가 {nowb}이네\n가격표 두 번 봄"),
        ("was p70", "{pct}%는 좀 세다\n{name} 얘기임. {wasb} → {nowb}"),
        ("krw", "{name} {wonr}면\n음.. 장바구니에 넣어두는 게 맞지 않나"),
        ("was", "{brand}는 정가면 그냥 지나치는데\n{nowb}이면 한 번 멈추게 됨\n\n{name}"),
        ("krw free", "세금 안 붙는 금액이고\n원화로 {won}\n{name}\n이 정도면 괜찮은데?"),
        ("", "살 생각 없었는데 {nowb} 보고 상품 페이지 열어보게 되는 {name}"),
        ("was", "오늘 본 것 중에 이건 적어둠\n{name}\n{wasb}에서 {nowb}"),
        ("p50 was", "{wasb} 주고 사는 사람도 있을 텐데\n지금은 {nowb}\n타이밍이 반이다 진짜\n\n({name})"),
    ],
    "친구": [
        ("was", "혹시 {name} 보고 있던 분 있어요?\n지금 {store}에서 {now}예요. 원래 {was}짜리."),
        ("krw", "이거 그냥 지나치기 아까워서 올려요.\n{name}, 원화로 {won} 정도예요."),
        ("was p50", "저만 이 가격 놀라운가요\n{name}이 {was}에서 {now}까지 내려왔어요"),
        ("", "{brand} 좋아하는 분만 보세요.\n{name} {now}에 나왔어요."),
        ("krw free", "{name} {wonr}에 가져올 수 있어요.\n$200 안 넘어서 세금 걱정도 없고요.\n{shipline}"),
        ("was", "{name} 찾던 분 계시면 지금 한번 보세요.\n{off} 빠져서 {now}예요."),
        ("was p70", "이건 좀 말해줘야 할 것 같아서요.\n{name}, {pct}% 할인 중이에요."),
        ("", "방금 가격 확인한 건데요, {name} {now}예요.\n\n{q}"),
    ],
    "한줄": [
        ("was", "{name}. {was} 말고 {now}."),
        ("krw", "{won}짜리 고민, {name}."),
        ("was p50", "{name}, 반값 밑으로 내려옴."),
        ("", "{name} {nowb}. 끝."),
        ("was p70", "{pct}% 빠진 {name}. 설명 더 필요해요?"),
        ("krw", "{name} {wonr}. 어때요"),
        ("", "오늘의 눈길: {name} {now}"),
        ("was", "{wasb} → {nowb}\n{name}"),
    ],
    "장면": [
        ("", "{scene}\n\n{store}에서 {now}."),
        ("was", "{scene}\n\n마침 {was}짜리가 {now}예요."),
        ("krw", "{scene}\n원화로는 {won}쯤.\n\n{q}"),
        ("winter was", "아침에 문 열었다가 다시 들어와서 옷 바꿔 입는 계절.\n{name} {was} → {now}."),
        ("winter krw", "추워지고 나서 검색하면 늘 한 발 늦죠.\n{name}, 지금 {wonr}예요."),
        ("", "장바구니만 채우고 결제는 못 누르는 밤에.\n{name} {now}.\n\n{q}"),
        ("krw", "월급날 전인데 눈에 들어온 {name}.\n{won}이면 참을 수 있을까요."),
        ("was", "누가 '그거 얼마 주고 샀어?' 하면\n{wasb}짜리를 {nowb}에 가져왔다고 말할 수 있는 {name}."),
    ],
    "팁": [
        ("", "{name} 보시는 분들, 결제 전에 이것만요.\n{tip}\n지금 가격은 {now}."),
        ("", "직구는 가격보다 실패 안 하는 게 먼저예요.\n\n{tip}\n\n오늘 예시는 {name} ({now})"),
        ("was", "{name} {pct}% 할인인데, 싸다고 바로 누르진 마세요.\n{tip}"),
        ("krw", "{tip}\n\n이거만 확인되면 {name} {won}은 괜찮은 값이라고 봐요."),
        ("was", "싼 거 사서 안 쓰면 그게 제일 비싸요.\n{name} {was} → {now}, 대신 {tip}"),
        ("free", "$200 안쪽이라 세금은 신경 안 써도 되고, 볼 건 하나예요.\n{tip}\n\n{name} {now}"),
    ],
    "질문": [
        ("", "{q}\n\n{name} {now}에 나온 거 보다가 궁금해졌어요."),
        ("was", "{name}, {was}이면 안 사고 {now}이면 사는 사람 손?"),
        ("krw", "{name} {wonr}. 사요, 말아요?"),
        ("was p50", "할인율 몇 %부터 지갑이 열리세요?\n참고로 {name}은 지금 {pct}%예요."),
        ("", "이 가격 국내에서 본 적 있는 분?\n{name} {now}."),
        ("krw", "{won} 생기면 뭐 사실래요?\n후보 하나 던집니다. {name}."),
        ("was", "고민 상담 받아요.\n{name}, {wasb}에서 {nowb}. 색 고르다가 하루 가는 타입이면 댓글로."),
    ],
    "계산": [
        ("was krw", "계산기 두드려 봤어요.\n{was} → {now}\n원화 {won}\n아낀 돈 {save}\n\n{name예}."),
        ("krw free", "{name} {now} → {won}\n세금 0원, {shiptail}\n끝!"),
        ("was krw", "정가로 샀으면 {save} 더 나갔을 {name}.\n그 돈이면 배대지비 내고도 남죠?"),
        ("was", "{was}의 {pct}%가 빠지면 {now}.\n산수는 제가 했고 고르는 건 여러분 몫.\n({name})"),
        ("was p70", "비율로 치면 10만 원짜리를 {tenth}만 원에 사는 셈.\n{name}, {was} → {now}."),
        ("krw", "원화로 바꿔야 감이 오죠.\n{name} {won}."),
    ],
    "메모": [
        ("was", "메모\n· {name}\n· {now} (원래 {was})\n· {store}"),
        ("krw free", "{name}\n{now} / {wonr} / 세금 없음"),
        ("was", "오늘 건진 거.\n{name}, {pct}% 내려서 {now}."),
        ("", "나중에 찾지 말고 저장.\n{name} — {store}, {now}"),
        ("winter was", "겨울 장보기 목록에 한 줄 추가.\n{name} {now} (정가 {was})"),
    ],
    "국내비교": [
        ("kr_cheap", "{name} 국내에서 결제하기 전에 잠깐만요.\n직구가 {gap} 싸요."),
        ("kr_cheap", "같은 건데 {gap} 차이면\n기다릴 만하다고 생각해요.\n{name}"),
        ("kr_ratio", "{name}, 국내 최저가의 {kr_ratio}% 값이네요.\n이러니 직구를 못 끊죠."),
        ("ship", "배송비 때문에 직구 손해라는 말,\n{name}은 해당 없어요. 국내랑 {gap} 차이."),
        ("dutymyth", "관세 붙는다고 바로 닫지 마세요.\n{name은} 세금 다 내도 {gap} 싸요."),
    ],
    "솔직": [
        ("trap", "{name} {pct}% 할인이라길래 계산해봤는데\n국내가랑 별 차이 없어요. 급한 거 아니면 국내에서 사세요."),
        ("trap", "할인율에 속으면 안 되는 예.\n{name} {pct}% 빠졌어도 원화로 따지면 국내랑 비슷해요."),
        ("trap", "이건 굳이 직구 안 해도 될 듯.\n{name}, 국내 최저가랑 붙어봤는데 매력이 없네요."),
    ],
    "코드": [
        ("code", "{name}, 결제창에 {code} 안 넣으면 손해예요.\n넣으면 {now}."),
        ("code", "코드 복붙 한 번이면 {now}.\n{code}\n({name})"),
        ("code", "{code}\n이거 적어두세요. {name} {now} 만드는 코드예요."),
    ],
    "최저가": [
        ("record", "{name}, 딜온도에 쌓인 가격 기록 중에선 지금이 제일 낮아요."),
        ("record", "가격 지켜보던 분들 주목.\n{name} {now}, 기록상 최저예요."),
        ("record", "이 가격은 기록에서 처음 보네요.\n{name} {nowb}."),
    ],
    "속보": [
        ("hot", "{name}, 미국에서 올라온 지 {age}분 만에 추천 {votes}개.\n다들 보는 눈이 비슷한가 봐요."),
        ("hot", "지금 미국 사람들이 달려든 딜\n{name} {now}\n({age}분 만에 추천 {votes})"),
    ],
}
FORCED = ("코드", "솔직")            # 코드는 모르면 그 가격이 안 나오고, 국내가가 비슷하면 '싸다'고 하면 안 된다
PRIORITY = ("속보", "최저가")        # 드문 근거는 있으면 먼저
KR_NEEDS = {"kr_cheap", "kr_ratio", "ship", "dutymyth", "trap"}
KR_NOTE = "(국내가는 조회 시점 네이버 최저가, 배대지비는 별도)"
KR_NOTE_TOTAL = "(국내가는 조회 시점 네이버 최저가, 직구가는 배대지비 포함 예상)"


def flags(f: dict) -> set[str]:
    """이 딜에 사실인 조건들."""
    pct, d, s = f.get("pct") or 0, f.get("kr_diff"), f.get("kr_save")
    out = {""}
    if f["was"] and pct:
        out.add("was")
        out |= {k for k, v in (("p50", 50), ("p70", 70)) if pct >= v}
    if f["total"] or (f["krw_now"] if f["free"] else f["krw_eff"]):
        out.add("krw")
    if f["free"]:
        out.add("free")
    if f["winter"] and group(f) in ("outer", "knit", "boot", "acc"):
        out.add("winter")
    if f["code"]:
        out.add("code")
    if f["record_low"]:
        out.add("record")
    if f["rising"] and f.get("votes") and f.get("age_min") is not None:
        out.add("hot")
    if d and s is not None and s >= 15 and d >= 50_000:
        out.add("kr_cheap")
    if f.get("kr_ratio") and f["kr_ratio"] <= 70:
        out.add("kr_ratio")
    if f["total"] and d and d >= SHIP_MYTH_MIN and f["kind"] in ("clothes", "shoes", "bags"):
        out.add("ship")
    if not f["free"] and d and s is not None and s >= 10:
        out.add("dutymyth")
    if f.get("kr") and (f["total"] or f.get("krw_eff")) and pct >= 40 and s is not None and s < 5:
        out.add("trap")
    return out


def eligible(f: dict) -> list[tuple[str, str]]:
    """쓸 수 있는 (말투, 글 ID)."""
    have = flags(f)
    ok = [(v, f"{v}{i}") for v, posts in VOICES.items() for i, (need, _) in enumerate(posts)
          if all(n in have for n in need.split())]
    for forced in (("코드",) if "code" in have else ("솔직",) if "trap" in have else ()):
        return [x for x in ok if x[0] == forced]
    return ok


def choose(f: dict, recent_voices: list[str] | None, recent_ids: list[str] | None, seed: str) -> tuple[str, str]:
    el = eligible(f)
    used = list(recent_ids or [])[:HOOK_AVOID]
    fresh = [x for x in el if x[1] not in used] or el
    voices = list(dict.fromkeys(v for v, _ in fresh))
    calm = [v for v in voices if v not in list(recent_voices or [])[:VOICE_AVOID]]
    first = [v for v in calm if v in PRIORITY]
    voice = first[0] if first else pick(calm or voices, seed + "v")     # 말투를 먼저 골라 글 수 많은 말투에 안 쏠리게
    return voice, pick([i for v, i in fresh if v == voice], seed + "t")


def write(post_id: str, f: dict, seed: str) -> str:
    voice = post_id.rstrip("0123456789")
    need, tpl = VOICES[voice][int(post_id[len(voice):])]
    scenes, tips, questions = group_text(f)
    name = f["name"].rstrip("…")                 # 영어 상품명을 줄인 말줄임표는 기계 티가 난다
    total = f["total"]
    krw = total or (f["krw_now"] if f["free"] else f["krw_eff"]) or 0
    money = lambda v: usd(v) if v else ""
    bul = lambda v: f"{v:,.2f}".replace(".00", "") + "불" if v else ""
    vals = {"name": name, "name은": josa(name, "은/는"), "name이": josa(name, "이/가"), "name을": josa(name, "을/를"),
            "name예": name + ("이에요" if _has_batchim(name) else "예요"),
            "brand": f["brand"], "now": money(f["now"]), "was": money(f["was"]), "nowb": bul(f["now"]), "wasb": bul(f["was"]),
            "off": money(f["save_usd"]) if f["was"] else "", "pct": f["pct"], "tenth": round((100 - (f["pct"] or 0)) / 10),
            "won": won(krw) if krw else "", "wonr": f"{int(krw // 10000):,}만 원대" if krw >= 10000 else "만 원 아래",
            "save": won(f["krw_was"] - f["krw_now"]) if f["was"] else "", "store": f["store"],
            "scene": pick(scenes, seed + "sc").format(name=name), "tip": pick(tips, seed + "tip"),
            "q": pick(questions, seed + "q"), "gap": won(f.get("kr_diff")), "kr_ratio": f.get("kr_ratio"),
            "code": f["code"], "age": f.get("age_min"), "votes": f.get("votes"),
            "shipline": "배대지비까지 넣은 금액이에요!" if total else "배대지비는 따로!",
            "shiptail": "배대지비까지 포함." if total else "배대지비만 더하기."}
    parts = tpl.format(**vals).split("\n\n")
    extra = []
    if not f["free"] and "관부가세" not in tpl:       # 세금 붙는 딜은 글에서 반드시 말한다
        extra.append(_tax_line(f, seed))
    if f["gender"] and f["gender"] not in name:
        extra.append(pick(["{g}이에요.", "참고로 {g}.", "※ {g}"], seed + "g").format(g=f["gender"]))
    said = "{shipline}" in tpl or "{shiptail}" in tpl or any("배대지비까지" in x for x in extra)
    if total and ("{won}" in tpl or "{wonr}" in tpl) and not said:
        extra.append("(원화는 배대지비까지 넣은 도착 예상이에요)")
    if set(need.split()) & KR_NEEDS:
        extra.append(KR_NOTE_TOTAL if total else KR_NOTE)
    elif voice not in ("한줄", "질문", "메모") and "{q}" not in tpl and int(hashlib.md5((seed + post_id).encode()).hexdigest(), 16) % 2:
        extra.append(vals["q"])                     # 질문은 글 두 개에 하나꼴로만 — 매번 붙으면 자동 글 티가 난다
    text = "\n\n".join(parts + extra)
    return text if len(text) <= 500 else "\n\n".join(parts)[:500]


def _tax_line(f: dict, seed: str) -> str:
    if f["total"]:
        eff = f" 배대지비까지 {won(f['total'])}쯤."
    else:
        eff = f" 다 합쳐 {won(f['krw_eff'])}쯤." if f["krw_eff"] else ""
    return pick([f"${f['limit']} 넘어서 관부가세 붙어요.{eff}",
                 f"이건 면세(${f['limit']}) 초과라 관부가세 있어요.{eff}",
                 f"주의: 관부가세 내는 금액대예요.{eff}"], seed + "tax")


REPLY_TAILS = ["", "가격은 수시로 바뀌니 결제 전에 한 번 더 보세요.", "사이즈·색은 링크에서 골라보세요.",
               "품절이면 댓글로 알려주세요.", "이런 거 매일 주워 옵니다.", "놓치기 싫으면 팔로우!",
               "가격 달라졌으면 말해주세요.", "링크 여기요."]


def compose(d: dict, fx: float | None = None, recent_angles: list[str] | None = None,
            recent_openers: list[str] | None = None, now: dt.datetime | None = None,
            recent_hooks: list[str] | None = None) -> dict:
    f = facts(d, fx, now)
    day = (now or dt.datetime.now(KST)).strftime("%Y%m%d")
    seed = f"{f['title']}{day}"
    voice, post_id = choose(f, recent_angles, recent_hooks, seed)
    text = write(post_id, f, seed)
    for i in range(3):                           # 최근 글과 첫 줄이 같으면 다시 고른다
        if not recent_openers or text.split("\n")[0] not in recent_openers:
            break
        voice, post_id = choose(f, recent_angles, [post_id] + list(recent_hooks or []), seed + str(i))
        text = write(post_id, f, seed + str(i))
    link = d.get("buy_url") or d.get("url")
    reply = f"상품 링크: {link}\n{pick(REPLY_TAILS, seed + 'r')}".strip()
    if d.get("buy_url") and d.get("buy_url") != d.get("url"):
        reply = "이 링크는 제휴 링크로, 구매 시 일정액의 수수료를 제공받습니다.\n" + reply
    probs = problems(f)
    st = stale_season(text + "\n" + reply, now)
    if st:
        probs.append(st)
    return {"text": text[:500], "reply": reply[:500], "angle": voice, "hook": post_id,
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

"""
deal_writer.py — 딜 하나를 '상품 특성에 맞는 각도'로 소개하는 스레드 글 작성기 (규칙 기반, 비용 0)

왜 바꿨나 (11/6 실측)
  템플릿 하나로 쓴 딜 글 7개 조회수 0~3, 같은 기간 정보성 글은 0~170.
  매번 같은 틀(브랜드 품목 → N% 할인 → 관부가세 없음 → 사이즈 빠져요 → 질문)이라
  읽는 사람이 첫 줄만 보고 넘기고, 딜보드 정보를 옮긴 것뿐이라 '왜 사야 하는지'가 없었다.

원칙
  · 숫자(가격·할인율·원화·면세한도·국내가)는 전부 코드가 계산한다. 문장은 숫자를 '설명'만 한다.
  · 첫 줄(훅)과 본문 짜임(스타일)을 따로 고르고, 팁·질문은 품목군(GROUPS)에서 뽑아 상품과 어긋나지 않게 한다.
  · 최근 쓴 훅·스타일·첫 문장은 피해서 연달아 같은 느낌이 나지 않게 한다.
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
          "shop.simon.com": "Simon", "dkny.com": "DKNY"}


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


def group_text(f: dict) -> tuple:
    return KIDS if f.get("gender") == "아동용" else GROUPS[group(f)]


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


def _won_line(f: dict, seed: str) -> str | None:
    if not (f["free"] and f["krw_now"]):     # 과세 딜의 원화는 _duty_line 이 '관부가세까지'로 말한다
        return None
    return pick([f"원화로 {won(f['krw_now'])}, 여기에 배대지 배송비만 더하면 돼요.",
                 f"환율 계산하면 {won(f['krw_now'])}이에요.",
                 f"한국 돈으로 {won(f['krw_now'])}쯤이에요."], seed + "w")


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


# ── 첫 줄 훅 ──────────────────────────────────────────────────────────────────
# 첫 줄에는 항상 상품명이 들어간다(성과 분석이 첫 줄로 브랜드를 읽는다). 숫자는 facts() 값만, 조건이 맞을 때만.
# krw_effective 는 '관부가세 포함·배대지 배송비 제외' 추정가라 '배송비까지 넣고도'라고 말하지 않는다.
# 배송비 통념 훅(shipmyth)만 예외: 국내가 차이가 SHIP_MYTH_MIN원 이상인 옷·신발·가방(배대지비가 그보다 적다는 추정).
import os as _os
HOOKS_ON = (_os.environ.get("THREADS_HOOKS") or "1").strip() not in ("0", "off", "false")
HOOK_AVOID = int(_os.environ.get("THREADS_HOOK_AVOID", "6"))
STYLE_AVOID = 4
SHIP_MYTH_MIN = int(_os.environ.get("THREADS_SHIP_MYTH_MIN", "50000"))
HOOK_KR = {"scene": "상황 공감", "drop": "가격 낙차", "save": "아낀 금액", "tenth": "할인 폭 환산", "brandlove": "브랜드 공감",
           "winter": "겨울 타이밍", "won": "원화 가격", "diff": "국내가 차액", "ratio": "국내가 대비 %",
           "shipmyth": "통념 뒤집기(배송비)", "dutymyth": "통념 뒤집기(관부가세)", "trap": "할인율 함정 경고",
           "hot": "미국 반응", "code": "결제 코드", "record": "기록 최저가"}
KR_HOOKS = {"diff", "ratio", "shipmyth", "dutymyth", "trap"}     # 국내 최저가가 있어야 쓰는 훅


def _krw_show(f: dict) -> str:
    return won(f["krw_now"] if f["free"] else f["krw_eff"])     # 본문 원화 줄과 같은 값


def hook_eligible(f: dict) -> list[str]:
    """쓸 수 있는 훅. 조건이 사실을 보장한다."""
    if f["code"]:                               # 코드는 모르면 그 가격이 안 나와서 첫 줄에 있어야 한다
        return ["code"]
    pct, d, s = f.get("pct") or 0, f.get("kr_diff"), f.get("kr_save")
    ok = []
    if f["rising"] and f.get("votes") and f.get("age_min") is not None:
        ok.append("hot")
    if f["record_low"]:
        ok.append("record")
    if d and s is not None and s >= 15 and d >= 50_000:
        ok.append("diff")
    if f.get("kr_ratio") and f["kr_ratio"] <= 70:
        ok.append("ratio")
    if d and d >= SHIP_MYTH_MIN and f["kind"] in ("clothes", "shoes", "bags"):
        ok.append("shipmyth")
    if not f["free"] and d and s is not None and s >= 10:
        ok.append("dutymyth")
    if f.get("kr") and f.get("krw_eff") and pct >= 40 and s is not None and s < 5:
        return ok + ["trap"]                    # 국내가가 더 낫거나 비슷하면 '싸다'는 첫 줄을 쓰지 않는다
    if f["was"] and pct >= 50:
        ok.append("drop")
    if f["was"] and f["krw_was"] and f["krw_was"] - f["krw_now"] >= 30_000:
        ok.append("save")
    if f["was"] and pct >= 70:
        ok.append("tenth")
    if f["brand"] and f["premium"] and pct >= 40:
        ok.append("brandlove")
    if f["winter"] and pct >= 30 and group(f) in ("outer", "knit", "boot", "acc"):
        ok.append("winter")
    if _krw_show(f):
        ok.append("won")
    ok.append("scene")
    return ok


def hook_text(h: str, f: dict, seed: str) -> str:
    name, pct, brand = f["name"], f.get("pct"), f["brand"]
    d = f.get("kr_diff") or 0
    now_, was = (usd(f["now"]) if f["now"] else ""), (usd(f["was"]) if f["was"] else "")
    eff = _krw_show(f)
    duty = "관부가세 없이" if f["free"] else "관부가세까지 넣고"
    if h == "scene":
        return pick(group_text(f)[0], seed + "hs").format(name=name)
    if h == "drop":
        return pick([f"{was} → {now_}. {name}, 잘못 본 거 아니에요.",
                     f"{name} 정가가 {was}인데, 지금 {now_}예요.",
                     f"잠깐만요. {name}, {was}에서 {now_}로 {pct}%가 빠졌어요."], seed + "hd")
    if h == "save":
        gap = won(f["krw_was"] - f["krw_now"])
        return pick([f"{josa(name, '을/를')} 정가에 샀다면 {gap} 더 냈어요.",
                     f"{name}, 정가에서 {gap}이 통째로 빠졌어요."], seed + "hv")
    if h == "tenth":
        tenth = round((100 - pct) / 10)
        return pick([f"{name}, 정가의 10분의 {tenth} 값이 됐어요.",
                     f"정가표 보고 한 번, 지금 가격 보고 두 번 놀란 {name}."], seed + "ht")
    if h == "brandlove":
        return pick([f"{brand} 좋아하는데 정가가 늘 걸렸다면, {name} 지금 보세요.",
                     f"{brand}는 정가 주고 사기 망설여지죠. {name}, {pct}% 내렸어요."], seed + "hb")
    if h == "winter":
        return pick([f"추워지고 나서 사면 늦어요. {name}, 지금 {pct}% 할인.",
                     f"올겨울 {name}, 정가 다 주고 사지 마세요."], seed + "hw")
    if h == "won":
        return pick([f"{name}, {duty} {eff}.",
                     f"{eff}. {name} 한 벌 값이에요." if group(f) in ("outer", "knit", "top", "dress")
                     else f"{eff}이면 {josa(name, '이/가')} 와요({'관부가세 없음' if f['free'] else '관부가세 포함'}).",
                     f"이 가격 맞혀보실래요? {name}, {duty} {eff}."], seed + "hn")
    if h == "diff":
        return pick([f"{name}, 국내 최저가보다 {won(d)} 싸요. 관부가세까지 넣고도.",
                     f"{name} 국내에서 결제하기 직전이라면 멈추세요. 직구가 {won(d)} 싸요."], seed + "hf")
    if h == "ratio":
        return pick([f"{name}, 국내 최저가의 {f['kr_ratio']}% 가격이에요({'관부가세 없음' if f['free'] else '관부가세 포함'}).",
                     f"같은 {name}, 국내 최저가의 {f['kr_ratio']}%면 살 수 있어요."], seed + "hr")
    if h == "shipmyth":
        return pick([f"직구는 배송비 때문에 손해라고요? {josa(name, '은/는')} 배대지비를 내도 국내보다 남아요.",
                     f"배송비 무서워 직구 안 하셨죠? {josa(name, '은/는')} 국내보다 {won(d)} 싸요(배대지비 별도)."], seed + "hm")
    if h == "dutymyth":
        return pick([f"관부가세 붙는다고 넘기지 마세요. {josa(name, '은/는')} 세금 내도 {won(d)} 싸요.",
                     f"면세한도 넘으면 손해? {name}, 세금 다 내도 국내보다 {won(d)} 싸요."], seed + "hu")
    if h == "trap":
        how = "원화로" if f["free"] else "관부가세까지 넣고"
        tail = "국내 최저가가 더 싸요." if f["krw_eff"] >= f["kr"] else f"국내 최저가랑 {won(d)} 차이예요."
        return pick([f"{name} {pct}% 할인에 혹하지 마세요. {how} 따지면 {tail}",
                     f"{name}, {pct}% 할인인데 {how} 따지면 {tail}"], seed + "hp")
    if h == "hot":
        return f"{name}, 올라온 지 {f['age_min']}분 만에 미국에서 추천 {f['votes']}개가 붙었어요."
    if h == "code":
        return f"{name}, 코드 {f['code']} 하나 넣으면 {now_}."
    if h == "record":
        return f"{josa(name, '이/가')} 딜온도가 기록한 가격 중 오늘 제일 싸요."
    return ""


def choose_hook(f: dict, recent: list[str] | None, seed: str) -> str:
    if not HOOKS_ON:
        return ""
    el = hook_eligible(f)
    used = list(recent or [])[:HOOK_AVOID]
    strong = [h for h in el if h in ("code", "hot", "record", "trap")]   # 드문 근거는 있으면 우선
    if strong and (strong[0] in ("code", "trap") or strong[0] not in used):
        return strong[0]
    fresh = [h for h in el if h not in used]
    if not fresh:                                # 전부 썼으면 가장 오래전에 쓴 것
        fresh = [max(el, key=used.index)]
    return pick(fresh, seed + "hk")


# ── 글 스타일(본문 짜임) ──────────────────────────────────────────────────────
ANGLE_ORDER = ["short", "check", "tip", "math", "judge", "story", "ask"]


def eligible_styles(f: dict) -> list[str]:
    return [s for s in ANGLE_ORDER if s != "judge" or verdict(f)]


def choose_angle(f: dict, recent: list[str] | None, seed: str) -> str:
    el = eligible_styles(f)
    used = list(recent or [])[:STYLE_AVOID]
    return pick([s for s in el if s not in used] or el, seed + "st")


def write(style: str, hook: str, f: dict, seed: str) -> str:
    _, tips, questions = group_text(f)
    g = f" ({f['gender']})" if f["gender"] else ""
    head = hook_text(hook, f, seed) if hook else f"{f['name']}{g}, {_price_line(f, seed)}."
    price = None if hook == "drop" else _price_line(f, seed)
    product = f"{f['name']}{g} · {f['store']}"
    duty, q, tip = _duty_line(f, seed), pick(questions, seed + "q"), pick(tips, seed + "tip")
    # 훅이 원화 가격을 이미 말했으면 원화 줄을 되풀이하지 않는다
    krw = None if hook == "won" else _won_line(f, seed)
    if style == "short":
        L = [head, "", product if g else f['store'] + " 기준", price, duty, "", q]
    elif style == "check":
        L = [head, "", product,
             f"✔ {usd(f['was'])} → {usd(f['now'])} ({f['pct']}% 할인)" if f["was"] else f"✔ 지금 {usd(f['now'])}",
             f"✔ {'관부가세 없음' if f['free'] else '관부가세 포함 ' + won(f['krw_eff'])}",
             f"✔ 원화 {won(f['krw_now'])} + 배대지 배송비" if f["free"] and f["krw_now"] else "✔ 배대지 배송비 별도", "", q]
    elif style == "tip":
        L = [head, "", product, price, duty, "", "직구 팁: " + tip, "", q]
    elif style == "math":
        L = [head, "", "계산해 보면 이래요.", product, price, krw, duty, "", q]
    elif style == "judge":
        L = [head, "", product, price, duty, "", verdict(f), "", q]
    elif style == "story":
        L = [head, "", f"{f['store']}에서 {f['pct']}% 내린 가격이에요." if f["pct"] else f"{f['store']} 판매가예요.",
             None if hook == "drop" or not f["was"] else f"{usd(f['was'])} → {usd(f['now'])}",
             krw, duty, "", tip, "", q]
    else:  # ask: 질문을 앞세워 답글을 부른다
        L = [head, "", q, "", product, price, duty]
    if hook == "trap":
        L.insert(-2, verdict(f) if style != "judge" else None)
    if hook in KR_HOOKS:
        L += ["", KR_NOTE]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(x for x in L if x is not None)).strip()
    if len(text) > 500:                          # 넘치면 팁·판단 줄부터 뺀다
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(x for x in text.split("\n")
                                                   if not x.startswith(("직구 팁:", "딜온도 판단:"))))
    return text


KR_NOTE = "국내가는 네이버 쇼핑 최저가(조회 시점) 기준이고, 배대지 배송비는 별도예요."


REPLY_TAILS = ["팔로우해두면 이런 딜을 피드에서 바로 볼 수 있어요.",
               "이런 딜을 매일 골라서 계속 올려요.",
               "가격은 수시로 바뀌니 결제 전에 한 번 더 확인하세요.",
               "다른 사이즈·색상은 링크에서 확인하세요."]


def compose(d: dict, fx: float | None = None, recent_angles: list[str] | None = None,
            recent_openers: list[str] | None = None, now: dt.datetime | None = None,
            recent_hooks: list[str] | None = None) -> dict:
    f = facts(d, fx, now)
    day = (now or dt.datetime.now(KST)).strftime("%Y%m%d")
    seed = f"{f['title']}{day}"
    angle = choose_angle(f, recent_angles, seed)
    hook = choose_hook(f, recent_hooks, seed)
    text = write(angle, hook, f, seed)
    for i in range(3):                           # 최근 글과 첫 문장이 같으면 다른 문형으로 다시 쓴다
        if not recent_openers or text.split("\n")[0] not in recent_openers:
            break
        text = write(angle, hook, f, seed + str(i))
    link = d.get("buy_url") or d.get("url")
    reply = f"상품 링크: {link}\n{pick(REPLY_TAILS, seed + 'r')}"
    if d.get("buy_url") and d.get("buy_url") != d.get("url"):
        reply = "이 링크는 제휴 링크로, 구매 시 일정액의 수수료를 제공받습니다.\n" + reply
    probs = problems(f)
    st = stale_season(text + "\n" + reply, now)
    if st:
        probs.append(st)
    return {"text": text[:500], "reply": reply[:500], "angle": angle, "hook": hook,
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

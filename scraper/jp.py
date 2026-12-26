"""
jp.py — 일본 직구(아마존 재팬 등) 딜 (2026-12-04 추가)

하는 일
  1) 나라 판정     country_of() — 주소·판매처 이름·제목으로 미국(US)/일본(JP)을 가른다
  2) 수집          fetch_all() — 국내 커뮤니티 모음 사이트의 '일본 딜'과 일본 딜 기사
                   · 딜바고(dealbago.com)   검색 + 상세(판매처 주소)
                   · 알구몬(algumon.com)    검색 결과 카드(¥ 가격·판매처 이름)
                   · 핫딜모음(hotdeal.zip)  검색 결과 + 상세
                   · 窓の杜「本日みつけたお買い得情報」 RSS + 기사 안 아마존 재팬 주소
  3) 판정          score() — 미국 엔진(할인율·브랜드 중심) 대신 일본 기준으로 채점
  4) 글            compose() — 스레드 '🇯🇵 일본직구' 글, card_rows() — 카드 이미지 표

원칙
  - 웹사이트·글에 모아 온 사이트 이름은 드러내지 않는다(11/25 결정). source 는 'jp:<판매처 도메인>'.
  - 사람(커뮤니티)이 이미 고른 딜이라 할인율을 몰라도 받되, 한국으로 못 오는 물건은 막는다.
  - 막히는 사이트(봇 확인 화면)는 그 회차만 건너뛴다. 다른 수집에 영향 없음.
"""
from __future__ import annotations

import html as _html
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

UA = "DealondoBot/1.0 (+https://bigstore222-hub.github.io/Dealondo/bot.html)"   # 12/04: 브라우저 위장 금지
KST = timezone(timedelta(hours=9))

# ── 1. 나라 판정 ────────────────────────────────────────────────────────────
JP_DOMAINS = ("amazon.co.jp", "amzn.asia", "rakuten.co.jp", "yodobashi.com", "biccamera.com",
              "zozo.jp", "shopping.yahoo.co.jp", "joshinweb.jp", "uniqlo.com/jp", "muji.com/jp",
              "mercari.com", "jp.mercari.com")
STORE_KR = {"amazon.co.jp": "아마존 재팬", "amzn.asia": "아마존 재팬", "rakuten.co.jp": "라쿠텐",
            "yodobashi.com": "요도바시", "biccamera.com": "빅카메라", "zozo.jp": "조조타운",
            "shopping.yahoo.co.jp": "야후 쇼핑", "joshinweb.jp": "조신", "mercari.com": "메루카리"}
# 커뮤니티에서 쓰는 판매처 표기 — '일마존'은 일본 아마존 줄임말
JP_SHOP = re.compile(r"일마존|아마존\s*재팬|아마존\s*jp|일본\s*아마존|amazon\s*(?:\.co\.)?(?:jp|japan)|"
                     r"라쿠텐|rakuten|요도바시|빅카메라|조조\s*타운|zozotown|야후\s*재팬|일본\s*유니클로", re.I)
# '일본직구' 문구가 있어도 쿠팡 로켓직구처럼 국내몰이 파는 건 일본 딜이 아니다
KR_SHOP = re.compile(r"쿠팡|coupang|g마켓|지마켓|옥션|11번가|네이버|ssg|롯데온|무신사|29cm|오늘의집|컬리|알리|테무", re.I)
YEN = re.compile(r"[¥￥]\s?(\d[\d,]*)|(\d[\d,]*)\s?(?:엔|円|yen)(?![가-힣a-z])", re.I)
KRW = re.compile(r"(\d[\d,]{2,})\s?원")


def host(u: str) -> str:
    m = re.match(r"https?://(?:www\.|m\.)?([^/?#]+)", u or "", re.I)
    return m.group(1).lower() if m else ""


def jp_domain(u: str) -> str:
    """일본 쇼핑몰 주소면 대표 도메인('amazon.co.jp' 등), 아니면 ''."""
    h = host(u)
    full = (u or "").lower()
    for d in JP_DOMAINS:
        if "/" in d:
            if d in full:
                return d
        elif h == d or h.endswith("." + d):
            return "mercari.com" if "mercari" in d else d
    return ""


def country_of(url: str = "", shop: str = "", title: str = "") -> str:
    if jp_domain(url):
        return "JP"
    if shop and JP_SHOP.search(shop) and not KR_SHOP.search(shop):
        return "JP"
    return "US"


def deal_country(d) -> str:
    """dict·Deal 어느 쪽이든. 예전 기록(country 없음)은 주소로 추정한다."""
    g = (lambda k: d.get(k)) if isinstance(d, dict) else (lambda k: getattr(d, k, None))
    c = (g("country") or "").upper()
    if c in ("US", "JP"):
        return c
    if (g("currency") or "").upper() == "JPY":
        return "JP"
    return country_of(g("buy_url") or g("url") or "")


def parse_yen(text: str) -> float | None:
    for m in YEN.finditer(text or ""):
        v = (m.group(1) or m.group(2) or "").replace(",", "")
        if v.isdigit() and 50 <= int(v) <= 5_000_000:
            return float(v)
    return None


def parse_krw(text: str) -> float | None:
    m = KRW.search(text or "")
    if m:
        v = int(m.group(1).replace(",", ""))
        if 500 <= v <= 50_000_000:
            return float(v)
    return None


def canonical(u: str) -> str:
    """아마존 재팬 상품 주소는 /dp/ASIN 으로 줄인다(추적 태그 제거 → 중복 판정이 맞는다)."""
    u = _html.unescape(u or "").strip()
    m = re.search(r"amazon\.co\.jp/(?:[^\s\"'<>?#]*/)?(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})", u)
    if m:
        return f"https://www.amazon.co.jp/dp/{m.group(1)}"
    return u.split("#")[0]


def store_kr(url: str) -> str:
    return STORE_KR.get(jp_domain(url), "일본 쇼핑몰")


# ── 2. 가격 (한국 도착가) ───────────────────────────────────────────────────
FREE_SHIP_MIN = float(os.environ.get("JP_FREE_SHIP_MIN", "9000"))   # 아마존 재팬 한국 무료배송 프로모션 기준(엔)
SHIP_BASE = float(os.environ.get("JP_SHIP_BASE", "700"))           # 이코노미 기본(엔, 2026-08 정리 기준)
SHIP_PER_KG = float(os.environ.get("JP_SHIP_PER_KG", "550"))
DEFAULT_KG = float(os.environ.get("JP_DEFAULT_KG", "1"))
DUTY_FREE_USD = 150.0                                               # 일본발 목록통관 면세한도


def landed(price_jpy: float, url: str = "", tax_included: bool = False, category: str = "etc",
           jpy_krw: float | None = None, usd_krw: float | None = None) -> dict:
    """
    한국 도착가 추정.
      - 아마존 재팬 직배송은 일본 소비세 10%가 빠진다(표시가 ÷ 1.1). 커뮤니티 글 가격은 이미 결제가인 경우가 많아
        tax_included=False 로 그대로 쓴다(더 비싸게 잡히는 쪽 = 보수적).
      - 9,000엔 이상이면 무료배송(프로모션, 대상 상품만), 아니면 700엔 + 1kg당 550엔(1kg 가정).
      - 상품가가 $150 를 넘으면 (상품+배송) 전체에 관세·부가세.
    """
    import pricing
    jk = jpy_krw or pricing.jpy_krw()
    uk = usd_krw or pricing.usd_krw()
    dom = jp_domain(url)
    amazon = dom in ("amazon.co.jp", "amzn.asia") or not dom
    net = price_jpy / 1.1 if (tax_included and amazon) else price_jpy
    if amazon and net >= FREE_SHIP_MIN:
        ship, ship_note = 0.0, "직배송 무료(9,000엔↑·대상 상품)"
    elif amazon:
        ship, ship_note = SHIP_BASE + SHIP_PER_KG * DEFAULT_KG, "직배송비 포함(추정)"
    else:
        ship, ship_note = SHIP_BASE + SHIP_PER_KG * DEFAULT_KG, "배송비 포함(추정·배대지 필요할 수 있음)"
    goods_usd = net * jk / uk
    duty_free = goods_usd <= DUTY_FREE_USD
    krw = (net + ship) * jk
    if not duty_free:
        rate = pricing.DUTY_RATES.get(category, pricing.DUTY_RATES["etc"])
        krw = krw * (1 + rate) * (1 + pricing.VAT_RATE)
    return {"krw": round(krw), "net_jpy": round(net), "ship_jpy": round(ship), "ship_note": ship_note,
            "duty_free": duty_free, "goods_usd": round(goods_usd, 1), "direct": amazon}


# ── 3. 판정 ─────────────────────────────────────────────────────────────────
BATTERY = re.compile(r"모바일\s*배터리|보조\s*배터리|파워\s*뱅크|power\s*bank|モバイルバッテリー|ポータブル電源|"
                     r"파워\s*스테이션|portable power", re.I)
LIQUOR = re.compile(r"사케|위스키|소주|맥주|와인|하이볼|whisk(?:e)?y|sake\b|日本酒|焼酎|ビール|ウイスキー|ワイン", re.I)
DIGITAL = re.compile(r"스팀|steam\b|psn|e[- ]?shop|기프트\s*카드|gift\s*card|상품권|다운로드|구독|"
                     r"adobe|creative cloud|microsoft 365|ダウンロード版|オンラインコード|プリペイド", re.I)
QUARANTINE = re.compile(r"(?<![가-힣])쌀(?![가-힣])|新米|お米|コシヒカリ|무세미|생화|씨앗|種子|肉|육포", re.I)
HIGH_POWER = re.compile(r"드라이어|드라이기|밥솥|전기\s*포트|커피\s*머신|에어\s*프라이어|토스터|전자레인지|히터|"
                        r"전기\s*난로|청소기|헤어\s*아이론|고데기|ドライヤー|炊飯器|ケトル|トースター|電子レンジ|ヒーター|"
                        r"掃除機|ヘアアイロン|オーブン", re.I)
ELEC = re.compile(r"mac\s*mini|macbook|ipad|iphone|ssd|hdd|nvme|ddr\d|ram\b|gpu|rtx|모니터|노트북|태블릿|이어폰|헤드폰|"
                  r"키보드|마우스|트랙볼|카메라|렌즈|스피커|공유기|허브|충전기|케이블|스마트\s*워치|밴드|"
                  r"イヤホン|ヘッドホン|タブレット|マウス|トラックボール|キーボード|モニター|カメラ|ハブ|スマートウォッチ|"
                  r"カードリーダー|ルーター|ノートPC|充電器", re.I)
ROUNDUP = re.compile(r"추천|모음|정리|세일\s*시작|할인\s*행사|기획전|まとめ|セール開始", re.I)


def hard_cut(title: str) -> str:
    t = title or ""
    if BATTERY.search(t):
        return "J1: 리튬배터리 단품 — 국제 발송 불가"
    if LIQUOR.search(t):
        return "J2: 주류 — 직배송·통관 제한"
    if DIGITAL.search(t):
        return "J3: 디지털·상품권 — 직구 대상 아님"
    if QUARANTINE.search(t):
        return "J4: 검역 대상(쌀·육류 등) 가능성"
    if HIGH_POWER.search(t):
        return "J5: 일본 전압(100V) 고전력 기기"
    return ""


def score(deal):
    """일본 딜 채점. 미국 엔진(filter_engine.score_deal)이 country=='JP' 면 여기로 넘긴다."""
    import filter_engine as fe
    sig = dict(deal.signals or {})
    deal.signals = sig
    deal.country = "JP"
    deal.reject_reason = ""
    if deal.price_current and deal.price_list and deal.price_list > deal.price_current:
        deal.discount_pct = round((1 - deal.price_current / deal.price_list) * 100, 1)
    try:
        _, cat = fe.score_category(deal)
        deal.category = cat
    except Exception:
        deal.category = deal.category or "etc"
    if deal.category in ("etc", "") and ELEC.search(deal.title or ""):
        deal.category = "electronics"          # 관세 0%(부가세만) 계산·전압 안내에 쓰인다

    # 카테고리가 정해진 뒤 도착가를 다시 계산한다(전자제품은 관세 0%, 부가세만)
    if deal.price_current:
        try:
            shop = deal.url if jp_domain(deal.url) else ""
            info = landed(deal.price_current, shop, tax_included=bool(sig.get("jp_tax_included")),
                          category=deal.category or "etc")
            deal.krw_effective = info["krw"]
            sig.update(jp_free_ship=bool(info["ship_jpy"] == 0 and info["direct"]), jp_duty_free=info["duty_free"],
                       jp_ship_note=info["ship_note"], jp_net=info["net_jpy"])
        except Exception as e:
            print(f"[일본] 도착가 계산 실패 {type(e).__name__}: {e}")

    why = ""
    if not deal.price_current:
        why = "J0: 가격 모름"
    elif ROUNDUP.search(deal.title or "") and not sig.get("single_item"):
        why = "J0: 모음·추천 글(상품 하나로 특정 안 됨)"
    else:
        why = hard_cut(deal.title or "")
    if deal.stock_status == "out_of_stock":
        why = "J0: 품절"
    if why:
        deal.passed_hard_filter, deal.reject_reason, deal.score, deal.urgency = False, why, 0, ""
        return deal

    deal.passed_hard_filter = True
    base = 60 if sig.get("via") == "community" else 55        # 사람이 이미 고른 딜 vs 기사 큐레이션
    likes, comments = sig.get("likes") or 0, sig.get("comments") or 0
    pts = {"base": base}
    if likes >= 10:
        pts["likes"] = 12
    elif likes >= 3:
        pts["likes"] = 6
    if comments >= 10:
        pts["comments"] = 4
    pct = deal.discount_pct or 0
    if pct >= 50:
        pts["discount"] = 15
    elif pct >= 30:
        pts["discount"] = 10
    elif pct >= 15:
        pts["discount"] = 5
    if sig.get("jp_free_ship"):
        pts["free_ship"] = 5
    if sig.get("jp_duty_free"):
        pts["duty_free"] = 5
    try:
        import brands
        t = brands.tier(deal.brand) if deal.brand else "unknown"
        if t == "unknown" and brands.tech_brand(f"{deal.brand} {deal.title}"):
            t = "known"
        deal.brand_tier = t
        if t in ("premium", "known"):
            pts["brand"] = 5
    except Exception:
        deal.brand_tier = deal.brand_tier or "unknown"
    deal.score = min(95, sum(pts.values()))
    deal.score_breakdown = {"jp": pts, "note": "일본 딜 기준(커뮤니티 반응·할인·무료배송·면세)"}
    deal.urgency = fe.classify_urgency(deal)
    return deal


# ── 3-1. 한국어 제목 · 구매 링크 (12/04 추가) ─────────────────────────────────
# 일본어 제목(窓の杜 기사 등)은 한국어로 바꿔 보여준다. 무료 번역(구글 번역 공개 주소, 키 없음)을 쓰고
# 결과는 파일에 저장해 같은 제목을 다시 번역하지 않는다. 번역이 막히면 원래 제목을 그대로 쓴다.
JA = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")          # 히라가나·가타카나·한자
HANGUL = re.compile(r"[가-힣]")
TR_URL = "https://translate.googleapis.com/translate_a/single?client=gtx&dt=t&sl={sl}&tl={tl}&q={q}"
_tr: dict | None = None


def _tr_path() -> str:
    return os.path.join(os.path.dirname(_cache_path()), "jp_translate.json")


def translate(text: str, sl: str = "ja", tl: str = "ko") -> str:
    """번역(실패하면 '' ). 캐시: jp_translate.json"""
    global _tr
    text = (text or "").strip()
    if not text or os.environ.get("JP_TRANSLATE", "1").strip() in ("0", "off", "false"):
        return ""
    if _tr is None:
        try:
            with open(_tr_path(), encoding="utf-8") as f:
                _tr = json.load(f)
        except Exception:
            _tr = {}
    key = f"{sl}>{tl}:{text}"
    if key in _tr:
        return _tr[key]
    try:
        req = urllib.request.Request(TR_URL.format(sl=sl, tl=tl, q=urllib.parse.quote(text)), headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=8) as r:
            j = json.loads(r.read().decode("utf-8"))
        out = "".join(seg[0] for seg in (j[0] or []) if seg and seg[0]).strip()
    except Exception as e:
        print(f"[일본] 번역 실패 {type(e).__name__}")
        return ""
    if out:
        _tr[key] = out
        if len(_tr) > 5000:
            _tr = dict(list(_tr.items())[-4000:])
        try:
            with open(_tr_path() + ".tmp", "w", encoding="utf-8") as f:
                json.dump(_tr, f, ensure_ascii=False)
            os.replace(_tr_path() + ".tmp", _tr_path())
        except Exception:
            pass
    return out


# 가격·세일 문구 — 제목에서 걷어내고 상품 이름만 남긴다
_JA_NOISE = [r"【[^】]*】", r"［[^］]*］", r"\[[^\]]*\]",
             r"(?:が|は|の)?\s*(?:最安で|最大)?\s*\d[\d,]*\s*円(?:から|に|～|~)?", r"\d{1,2}\s*[%％]\s*OFF(?:の)?",
             r"(?:が|も)?(?:お買い得|安い|セール中|タイムセール中|値下げ中|実施中)", r"[!！?？]+",
             r"[¥￥]\s?[\d,]+", r"\d[\d,]*\s?(?:엔|円)(?![가-힣])", r"배송비[^/]*$|무료\s*배송|무배"]


def clean_title(t: str) -> str:
    t = _html.unescape(t or "")
    for pat in _JA_NOISE:
        t = re.sub(pat, " ", t)
    t = re.sub(r"[「」『』]", " ", t)
    t = re.sub(r"\s*[/|·,、]\s*$", "", re.sub(r"\s{2,}", " ", t)).strip(" /|-·,、が")
    return t


def title_kr(title: str) -> str:
    """딜보드·글에 보일 한국어 제목. 일본어가 섞여 있으면 번역, 아니면 가격 조각만 걷어낸다."""
    t = clean_title(title) or (title or "")
    if JA.search(t) and not HANGUL.search(t):
        k = translate(t, "ja", "ko")
        if k:
            return k
    return t


def _tokens(t: str) -> set:
    t = clean_title(t).lower()
    return {w for w in re.findall(r"[a-z0-9]+|[가-힣]{2,}|[\u3040-\u30ff\u4e00-\u9fff]{2,}", t) if len(w) >= 2}


def similar(a: str, b: str) -> float:
    x, y = _tokens(a), _tokens(b)
    return len(x & y) / max(1, min(len(x), len(y))) if x and y else 0.0


# ── 4. 수집 ─────────────────────────────────────────────────────────────────
# 12/04 법적 분쟁 예방 원칙(사용자 결정)
#   · 요청 규칙은 polite.py — 실명 UA(DealondoBot)·robots.txt·수집 거부 목록·사이트별 간격·차단 시 6~48시간 물러남
#   · 국내 모음 사이트(알구몬·딜바고·핫딜모음)는 '발견용'. 판매처(일본 쇼핑몰) 상품 주소를 찾은 딜만 공개한다.
#     주소가 없으면 게시하지 않는다(검색 링크·커뮤니티 원문 링크로 대신하지 않는다).
#   · 공개하는 것은 사실 정보(상품명·가격·판매처 주소) + 딜온도 자체 계산(도착가·관부가세)뿐.
#     모음 사이트의 이미지·추천 수·순위·원문 주소는 공개 데이터(deals.json)에 넣지 않는다.
#   · 알구몬은 바깥 링크(/n/d/)를 따라가지 않는다 → 알구몬 글은 '같은 상품이 여기도 있다'는 신호로만 쓴다.
#   · 모음 사이트 출신 딜은 하루 공개 상한(JP_COMMUNITY_DAY_MAX)을 둔다 — '반복·체계적 대량 복제'가 되지 않게.
#   · 사이트 하나를 끄려면 JP_SOURCES 에서 빼거나 data/optout.txt 에 도메인 한 줄.
BUDGET_SEC = float(os.environ.get("JP_BUDGET_SEC", "240"))
DETAIL_MAX = int(os.environ.get("JP_DETAIL_MAX", "15"))         # 회차당 상세 페이지 최대
MAX_AGE_H = float(os.environ.get("JP_MAX_AGE_HOURS", "72"))      # 이보다 오래된 커뮤니티 글은 받지 않는다
COMMUNITY_DAY_MAX = int(os.environ.get("JP_COMMUNITY_DAY_MAX", "10"))
SOURCES = [x.strip() for x in os.environ.get("JP_SOURCES", "dealbago,algumon,hotdealzip,mado,impress").split(",") if x.strip()]
KEYWORDS = [k.strip() for k in os.environ.get(
    "JP_KEYWORDS", "일마존,아마존재팬,일본아마존,라쿠텐,일본직구").split(",") if k.strip()]
STATS: dict = {}
SIGNALS: list = []        # 공개하지 않는 글(판매처 주소 없음·가격 통화 애매) — 같은 상품이 다른 곳에 있으면 반응 신호로만


def _get(url: str, timeout: int = 15, referer: str = "", conditional: bool = False) -> tuple[int, str, str]:
    """polite.get — 막힘·금지·쉬는 중이면 음수/4xx 상태로 돌려준다."""
    import polite
    return polite.get(url, timeout=timeout, conditional=conditional)


def _cache_path() -> str:
    db = os.environ.get("RADAR_DB") or ""
    base = os.path.dirname(db) if db else os.path.join(os.path.expanduser("~"), ".cache", "dealondo")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "jp_cache.json")


def _load_cache() -> dict:
    try:
        with open(_cache_path(), encoding="utf-8") as f:
            c = json.load(f)
    except Exception:
        c = {}
    cut = time.time() - 7 * 86400
    return {k: v for k, v in c.items() if not isinstance(v, dict) or v.get("ts", time.time()) >= cut}


def _save_cache(c: dict) -> None:
    try:
        p = _cache_path()
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
        os.replace(p + ".tmp", p)
    except Exception as e:
        print(f"[일본] 캐시 저장 실패 {type(e).__name__}")


def _shop_links(text: str) -> list[str]:
    out = []
    for u in re.findall(r"https?://[^\s\"'<>\\]+", _html.unescape(text or "")):
        u = u.rstrip(").,;")
        if jp_domain(u) and canonical(u) not in out:
            out.append(canonical(u))
    # 상품 주소(/dp/, 라쿠텐 item 등)를 앞으로 — 검색·카테고리 주소는 상품이 특정되지 않는다
    return sorted(out, key=lambda u: 0 if re.search(r"/dp/|item\.rakuten|/product/", u) else 1)


def _make(title: str, price_jpy: float, url: str, *, via: str, posted_at: str = "",
          likes: int = 0, comments: int = 0, tax_included: bool = False,
          price_list: float | None = None, store: str = ""):
    """공개용 딜. 판매처 상품 주소가 없으면 None(게시하지 않음)."""
    import filter_engine as fe
    shop_url = canonical(url) if jp_domain(url) else ""
    if not shop_url or not re.search(r"/dp/|item\.rakuten|/product/|/item/", shop_url):
        return None
    dom = jp_domain(shop_url)
    d = fe.Deal(source=f"jp:{dom}", source_tier="T2", url=shop_url,
                title=_html.unescape(title).strip()[:160], image="",
                price_current=price_jpy, price_list=price_list, currency="JPY",
                collection_method="scrape", posted_at=posted_at)
    d.country = "JP"
    try:
        info = landed(price_jpy, shop_url, tax_included=tax_included)
        d.krw_effective = info["krw"]
    except Exception:
        info = {}
    # 공개 JSON 에 들어가는 값 — 모음 사이트 고유 정보(원문 주소·이미지·순위)는 넣지 않는다.
    #   likes 는 점수 계산에만 쓰고 딜보드·글에는 표시하지 않는다.
    d.signals = {"country": "JP", "via": via, "likes": likes, "comments": comments,
                 "store_kr": store_kr(shop_url), "jp_tax_included": tax_included,
                 "jp_free_ship": info.get("ship_jpy") == 0 and info.get("direct"),
                 "jp_duty_free": info.get("duty_free"), "jp_ship_note": info.get("ship_note", ""),
                 "jp_net": info.get("net_jpy")}
    return d


def _fresh(iso: str) -> bool:
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - t).total_seconds() / 3600 <= MAX_AGE_H
    except Exception:
        return True


def _blocked(name: str, st: int) -> bool:
    if st == 200:
        return False
    why = {-1: "robots 금지", -2: "수집 거부 목록", -3: "차단 후 쉬는 중", 304: "변경 없음"}.get(st, f"응답 {st}")
    STATS.setdefault(name, {})["block"] = why
    return True


# 딜바고 ─────────────────────────────────────────────────────────────────────
JP_HINT = re.compile(r"일본|라쿠텐|요도바시|빅카메라|[¥￥]|円|\d\s?엔(?![가-힣a-z])", re.I)
_DB_ITEM = re.compile(r'href="/deal/(\d+)".*?<p class="mt-0\.5 line-clamp-2[^>]*>([^<]+)</p>'
                      r'(.*?)dateTime="([^"]+)"', re.S)


def fetch_dealbago(cache: dict, deadline: float, budget: list) -> list:
    ids: dict[str, tuple] = {}
    # 키워드 검색은 색인이 늦고 글이 드물다 → 최신 글 목록(홈 1~2쪽)도 읽되, 제목에 일본 단서가 있는 글만 받는다(상세 호출 예산 보호).
    pages = [("https://dealbago.com/?q=" + urllib.parse.quote(kw), False) for kw in KEYWORDS] + \
            [("https://dealbago.com/", True), ("https://dealbago.com/?page=2", True)]
    for url, latest in pages:
        if time.time() > deadline:
            break
        st, body, _ = _get(url)
        if _blocked("dealbago", st):
            break
        for m in _DB_ITEM.finditer(body):
            did, title, mid, when = m.group(1), _html.unescape(m.group(2)), m.group(3), m.group(4)
            if latest and not (JP_SHOP.search(title) or JP_HINT.search(title)):
                continue
            st_db = STATS.setdefault("dealbago", {})
            st_db["parsed"] = st_db.get("parsed", 0) + 1
            if did not in ids and _fresh(when):
                spans = re.findall(r">([^<>]{1,40})</span>", mid)
                ids[did] = (title, when, spans)
    out = []
    for did, (title, when, spans) in ids.items():
        key = f"dealbago:{did}"
        info = cache.get(key)
        if not info:
            if budget[0] <= 0 or time.time() > deadline:
                continue
            budget[0] -= 1
            st, body, _ = _get(f"https://dealbago.com/deal/{did}")
            if _blocked("dealbago", st):
                break
            info = {"ts": time.time(), "shops": _shop_links(body), "price": None, "cur": "", "seller": "", "desc": ""}
            for blk in re.findall(r'<script type="application/ld\+json">(.*?)</script>', body, re.S):
                try:
                    j = json.loads(blk)
                except Exception:
                    continue
                if j.get("@type") == "Product":
                    of = j.get("offers") or {}
                    info.update(price=of.get("price"), cur=of.get("priceCurrency") or "",
                                seller=((of.get("seller") or {}).get("name") or ""),
                                desc=(j.get("description") or "")[:600])
            cache[key] = info
        shop = (info.get("shops") or [""])[0]
        seller = info.get("seller") or ""
        is_jp = bool(shop) or (JP_SHOP.search(seller + " " + title) and not KR_SHOP.search(seller))
        if not is_jp:
            continue
        yen = parse_yen(title) or parse_yen(info.get("desc") or "")
        if not yen and info.get("price") and "엔" in title:
            yen = float(info["price"])
        krw = None if yen else (float(info["price"]) if info.get("price") and info.get("cur") == "KRW" else parse_krw(title))
        if not yen and krw and re.search(r"\d\s*(만|원)", title):          # 원화는 제목에 '원·만'이 적힌 경우만 믿는다
            import pricing
            yen = round(krw / pricing.jpy_krw())
        nums = [int(x) for x in re.findall(r"\b(\d{1,4})\b", " ".join(spans))]
        likes = nums[0] if nums else 0
        d = _make(title, yen, shop, via="community", posted_at=when, likes=likes, store=seller) if yen else None
        if d:
            out.append(d)
        else:
            SIGNALS.append({"title": title, "likes": likes})
    STATS.setdefault("dealbago", {})["n"] = len(out)
    return out


# 알구몬 — 신호 전용(바깥 링크를 따라가지 않으므로 판매처 주소가 없다) ─────────────────
_AG_CARD = re.compile(r'<div id="deal-(\d+)"(.*?)(?=<div id="deal-\d+"|</main>|$)', re.S)


def _txt(s: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", " ", s or "")).strip()


def fetch_algumon(cache: dict, deadline: float, budget: list) -> list:
    n = 0
    for kw in KEYWORDS:
        if time.time() > deadline:
            break
        st, body, _ = _get("https://www.algumon.com/n/deal?keyword=" + urllib.parse.quote(kw))
        if _blocked("algumon", st):
            break
        for m in _AG_CARD.finditer(body):
            card = m.group(2)
            store = _txt((re.search(r'class="deal-card-store[^"]*"[^>]*>(.*?)</div>', card, re.S) or [None, ""])[1])
            title = _txt((re.search(r'class="deal-title-text[^"]*">(.*?)</span>', card, re.S) or [None, ""])[1])
            if title and JP_SHOP.search(store) and not KR_SHOP.search(store):
                likes = int((re.search(r'원문 좋아요\s*</span>\s*(\d+)', card) or [None, "0"])[1])
                SIGNALS.append({"title": title, "likes": likes})
                n += 1
    STATS.setdefault("algumon", {})["signals"] = n
    return []


# 핫딜모음 ───────────────────────────────────────────────────────────────────
def fetch_hotdealzip(cache: dict, deadline: float, budget: list) -> list:
    out, slugs = [], []
    for kw in KEYWORDS[:3]:
        if time.time() > deadline:
            break
        st, body, _ = _get("https://hotdeal.zip/search/" + urllib.parse.quote(kw))
        if _blocked("hotdealzip", st):
            return []
        for sl in re.findall(r'href="/([^"/?#]+-[0-9a-z]{4})"', body):
            if sl not in slugs:
                slugs.append(sl)
    for sl in slugs[:30]:
        key = f"hotdealzip:{sl}"
        info = cache.get(key)
        if not info:
            if budget[0] <= 0 or time.time() > deadline:
                continue
            budget[0] -= 1
            st, body, _ = _get("https://hotdeal.zip/" + sl)
            if _blocked("hotdealzip", st):
                break
            info = {"ts": time.time(), "shops": _shop_links(body)}
            for blk in re.findall(r'<script type="application/ld\+json">(.*?)</script>', body, re.S):
                try:
                    j = json.loads(blk)
                except Exception:
                    continue
                if j.get("@type") == "Product":
                    of = j.get("offers") or {}
                    info.update(title=j.get("name") or "", price=of.get("price"),
                                seller=((of.get("seller") or {}).get("name") or ""), desc=(j.get("description") or "")[:600])
            dt_ = re.search(r'"datePublished"\s*:\s*"([^"]+)"', body) or re.search(r'datetime="([^"]+)"', body)
            info["when"] = dt_.group(1) if dt_ else ""
            cache[key] = info
        title, seller = info.get("title") or "", info.get("seller") or ""
        shop = (info.get("shops") or [""])[0]
        if not title or not (shop or (JP_SHOP.search(seller) and not KR_SHOP.search(seller))):
            continue
        if info.get("when") and not _fresh(info["when"]):
            continue
        yen = parse_yen(title) or parse_yen(info.get("desc") or "")
        d = _make(title, yen, shop, via="community", posted_at=info.get("when", ""), store=seller) if yen else None
        if d:
            out.append(d)
        else:
            SIGNALS.append({"title": title, "likes": 0})
    STATS.setdefault("hotdealzip", {})["n"] = len(out)
    return out


# 窓の杜 ─────────────────────────────────────────────────────────────────────
MADO_RSS = "https://forest.watch.impress.co.jp/data/rss/1.0/wf/feed.rdf"
_PCT = re.compile(r"(\d{1,2})\s*[%％]\s*OFF", re.I)


def mado_price(head: str) -> float | None:
    """제목의 판매가(엔). '6,400円OFF'·'1万円引き' 같은 할인액은 가격이 아니다."""
    m = re.search(rf"({_NUM_JP})円(?!\s*(?:引|値下|オフ|(?i:off)))", head)
    return jp_amount(m.group(1)) if m else None


def fetch_mado(cache: dict, deadline: float, budget: list) -> list:
    st, body, _ = _get(MADO_RSS, conditional=True)
    if st == 304:
        body = cache.get("mado:rss_body") or ""            # 바뀐 게 없으면 지난번 목록을 그대로 쓴다(재요청 없음)
    elif _blocked("mado", st):
        return []
    else:
        cache["mado:rss_body"] = body
    out = []
    for about, blk in re.findall(r'<item rdf:about="([^"]+)">(.*?)</item>', body, re.S):
        if "/serial/goodbuy/" not in about:
            continue
        title = _txt((re.search(r"<title>(.*?)</title>", blk, re.S) or [None, ""])[1])
        when = (re.search(r"<dc:date>(.*?)</dc:date>", blk) or [None, ""])[1]
        if when and not _fresh(when):
            continue
        desc = _txt((re.search(r"<description>(.*?)</description>", blk, re.S) or [None, ""])[1])
        head = re.sub(r"【[^】]*】", "", title).strip()
        yen = mado_price(head)
        if not yen:
            continue
        pm = _PCT.search(head) or _PCT.search(desc)
        pct = int(pm.group(1)) if pm else None
        key = "mado:" + about.split("?")[0]
        info = cache.get(key)
        if not info:
            if budget[0] <= 0 or time.time() > deadline:
                continue
            budget[0] -= 1
            st2, art, _ = _get(about.split("?")[0])
            if _blocked("mado", st2):
                break
            info = {"ts": time.time(), "shops": [u for u in _shop_links(art) if "/dp/" in u]}
            cache[key] = info
        shop = (info.get("shops") or [""])[0]
        price_list = round(yen / (1 - pct / 100)) if pct and pct < 95 else None
        d = _make(head, yen, shop, via="article", posted_at=when, tax_included=True, price_list=price_list)
        if not d:
            continue
        if "から" in head:
            d.signals["from_price"] = True
        d.signals["single_item"] = True
        out.append(d)
    STATS.setdefault("mado", {})["n"] = len(out)
    return out


# 임프레스 와치 계열 '오늘의 특가' 기사 — 단일 상품·엔 가격·아마존 /dp/ 링크가 본문에 있다 ───────────
IMPRESS_FEEDS = ("https://pc.watch.impress.co.jp/data/rss/1.0/pcw/feed.rdf",      # 【本日みつけたお買い得品】
                 "https://game.watch.impress.co.jp/data/rss/1.0/gmw/feed.rdf")    # 【Amazonセール】
_NUM_JP = r"[\d,]+(?:万[\d,]*)?(?:千[\d,]*)?"


def jp_amount(s: str) -> float | None:
    """'1万3,500' '10万4,800' '5千' '1,980' → 엔. 해석할 수 없으면 None."""
    m = re.fullmatch(r"(?:([\d,]+)万)?(?:([\d,]+)千)?([\d,]*)", (s or "").replace(" ", ""))
    if not m or not any(m.groups()):
        return None
    g = [int(x.replace(",", "")) if x and x.replace(",", "") else 0 for x in m.groups()]
    v = g[0] * 10000 + g[1] * 1000 + g[2]
    return float(v) if 50 <= v <= 5_000_000 else None


_IMPRESS_BODY = re.compile(r'<div class="main-contents[^"]*">(.*?)<!-- google_ad_section_end -->', re.S)


def _impress_info(art: str, title: str) -> dict:
    # 본문만 본다 — 옆 순위·최신 목록의 다른 기사 제목('…が5,689円で販売中')과 상품 링크가 섞인다(12/26).
    # 본문 표시가 없으면(페이지 구조 변경) 가격을 비워 게시하지 않는다.
    body = _IMPRESS_BODY.search(art)
    art = body.group(1) if body else ""
    text = _html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", art)))
    m = re.search(rf"({_NUM_JP})円\s*(?:で|にて)(?:販売|買え|入手|購入|発売)", text) or \
        re.search(rf"({_NUM_JP})円(?!\s*(?:引|値下|オフ|OFF))", title)
    off = re.search(rf"(?:直近価格|通常価格|従来価格|日の価格)から({_NUM_JP})円(?:引き|値下)", text)
    price = jp_amount(m.group(1)) if m else None
    off_v = jp_amount(off.group(1)) if off else None
    return {"price": price, "list": price + off_v if price and off_v else None,
            "shops": [u for u in _shop_links(art) if "/dp/" in u]}


def fetch_impress(cache: dict, deadline: float, budget: list) -> list:
    out, seen = [], 0
    for feed in IMPRESS_FEEDS:
        if time.time() > deadline:
            break
        st, body, _ = _get(feed)
        if _blocked("impress", st):
            continue
        for about, blk in re.findall(r'<item rdf:about="([^"]+)">(.*?)</item>', body, re.S):
            title = _txt((re.search(r"<title>(.*?)</title>", blk, re.S) or [None, ""])[1])
            if "/todays_sales/" not in about and not title.startswith("【Amazonセール】"):
                continue
            seen += 1
            when = (re.search(r"<dc:date>(.*?)</dc:date>", blk) or [None, ""])[1]
            if when and not _fresh(when):
                continue
            key = "impress2:" + about.split("?")[0]
            info = cache.get(key)
            if not info:
                if budget[0] <= 0 or time.time() > deadline:
                    continue
                budget[0] -= 1
                st2, art, _ = _get(about.split("?")[0])
                if _blocked("impress", st2):
                    break
                info = {"ts": time.time(), **_impress_info(art, title)}
                cache[key] = info
            if not info.get("price") or not info.get("shops"):
                continue
            head = re.sub(r"^【[^】]*】", "", title).strip()
            d = _make(head, info["price"], info["shops"][0], via="article", posted_at=when,
                      tax_included=True, price_list=info.get("list"))
            if d:
                d.signals["single_item"] = True
                out.append(d)
    STATS.setdefault("impress", {}).update(n=len(out), seen=seen)
    return out


FETCHERS = {"dealbago": ("딜바고", fetch_dealbago), "algumon": ("알구몬", fetch_algumon),
            "hotdealzip": ("핫딜모음", fetch_hotdealzip), "mado": ("窓の杜", fetch_mado),
            "impress": ("임프레스 특가", fetch_impress)}


def parsed_count() -> int:
    """이번 회차에 딜바고 목록에서 구조대로 읽은 글 수(오래된 글 포함). 0 이면 페이지 구조가 바뀌었을 수 있다."""
    return STATS.get("dealbago", {}).get("parsed", 0)


# 아마존 재팬 상품 페이지 → 상품명·브랜드·이미지 (미국 딜처럼 정제된 카드용) ─────────────────────
AMZ_MAX = int(os.environ.get("JP_AMZ_MAX", "10"))       # 회차당 상품 페이지 최대
_AMZ_BRAND = re.compile(r"^(?:ブランド\s*[:：]\s*)?(.+?)(?:\s*のストアを表示|\s*のAmazonストアにアクセス|\s*のストアにアクセス)?$", re.S)


def amazon_info(page: str) -> dict:
    """상품 페이지에서 {name, brand, image}. 못 읽으면 빈 dict(로봇 확인 화면 등)."""
    m = re.search(r'id="productTitle"[^>]*>\s*([^<]+)', page)
    if not m:
        return {}
    name = _html.unescape(m.group(1)).strip()
    name = re.sub(r"【[^】]*】|［[^］]*］", " ", name.split(" | ")[0])
    name = re.sub(r"\s{2,}", " ", name).strip()[:70]
    b = re.search(r'<a[^>]*id="bylineInfo"[^>]*>([^<]+)', page)
    bm = _AMZ_BRAND.match(" ".join(_html.unescape(b.group(1)).split())) if b else None
    brand = bm.group(1).strip() if bm else ""
    img = re.search(r'"hiRes":"(https://m\.media-amazon\.com/images/I/[^"]+)"', page)
    image = re.sub(r"\._AC_S[LXY]\d+_\.", "._AC_SL500_.", img.group(1)) if img else ""
    return {"name": name, "brand": brand[:40], "image": image}


def enrich_amazon(deals: list, cache: dict, deadline: float) -> None:
    """딜 제목을 상품명으로, 브랜드·이미지를 채운다. 실패하면 기사 제목을 그대로 둔다(6시간 뒤 재시도)."""
    left = AMZ_MAX
    for d in deals:
        m = re.search(r"amazon\.co\.jp/dp/([A-Z0-9]{10})", d.url or "")
        if not m:
            continue
        key = f"amz:{m.group(1)}"
        info = cache.get(key)
        if info and info.get("fail") and time.time() - info.get("ts", 0) > 6 * 3600:
            info = None
        if not info:
            if left <= 0 or time.time() > deadline:
                continue
            left -= 1
            st, page, _ = _get(f"https://www.amazon.co.jp/dp/{m.group(1)}")
            info = {"ts": time.time(), **(amazon_info(page) if st == 200 else {})}
            if not info.get("name"):
                info["fail"] = 1
            cache[key] = info
        if info.get("name"):
            d.title = info["name"]
            d.brand = d.brand or info.get("brand", "")
            d.image = d.image or info.get("image", "")


def fetch_all() -> list:
    """일본 딜 수집. 사이트 하나가 막혀도 나머지는 계속한다. 판매처 주소가 있는 딜만 돌려준다."""
    if os.environ.get("JP_ENABLE", "1").strip() in ("0", "off", "false"):
        return []
    STATS.clear()
    SIGNALS.clear()
    cache = _load_cache()
    deadline = time.time() + BUDGET_SEC
    budget = [DETAIL_MAX]
    deals: list = []
    for key in SOURCES:
        if key not in FETCHERS:
            continue
        name, fn = FETCHERS[key]
        if time.time() > deadline:
            print(f"[일본] 시간 상한 — {name} 이후 건너뜀")
            break
        try:
            got = fn(cache, deadline, budget)
            print(f"[일본] {name} {len(got)}건")
            deals += got
        except Exception as e:
            print(f"[일본] {name} 오류 {type(e).__name__}: {e}")
    # 같은 판매처 주소는 하나로
    by: dict[str, object] = {}
    for d in deals:
        if d.url in by:
            o = by[d.url]
            o.signals["seen_in"] = o.signals.get("seen_in", 1) + 1
            o.signals["likes"] = max(o.signals.get("likes") or 0, d.signals.get("likes") or 0)
        else:
            by[d.url] = d
    out = list(by.values())
    enrich_amazon(out, cache, deadline)
    # 공개하지 않는 글(알구몬 등)은 같은 상품이 있으면 '여러 곳에 올라옴' 신호로만
    for a in SIGNALS:
        twin = next((k for k in out if similar(k.title, a["title"]) >= 0.7), None)
        if twin:
            twin.signals["seen_in"] = twin.signals.get("seen_in", 1) + 1
            twin.signals["likes"] = max(twin.signals.get("likes") or 0, a.get("likes") or 0)
    for d in out:
        if (d.signals.get("seen_in") or 1) >= 2:
            d.signals["likes"] = (d.signals.get("likes") or 0) + 3
    # 모음 사이트 출신 딜 하루 공개 상한 — 이미 오늘 공개한 주소는 계속 갱신, 새 주소는 상한까지만
    today = datetime.now(KST).strftime("%Y%m%d")
    pub = set(cache.get(f"pub:{today}") or [])
    kept = []
    for d in sorted(out, key=lambda x: -(x.signals.get("likes") or 0)):
        if d.signals.get("via") != "community" or d.url in pub:
            kept.append(d)
        elif len(pub) < COMMUNITY_DAY_MAX:
            pub.add(d.url)
            kept.append(d)
    cache[f"pub:{today}"] = sorted(pub)
    for k in [k for k in cache if k.startswith("pub:") and k != f"pub:{today}"]:
        if k < f"pub:{(datetime.now(KST) - timedelta(days=3)).strftime('%Y%m%d')}":
            cache.pop(k, None)
    _save_cache(cache)
    blocked = {k: v["block"] for k, v in STATS.items() if v.get("block")}
    if blocked:
        print(f"[일본] 요청 안 함/막힘(우회하지 않음): {blocked}")
    return kept


# ── 5. 스레드 글 · 카드 ─────────────────────────────────────────────────────
def yen(v) -> str:
    return f"¥{int(round(v)):,}" if v is not None else ""


def _won(v) -> str:
    import deal_writer as W
    return W.won(v)


def facts(d: dict) -> dict:
    sig = d.get("signals") or {}
    url = d.get("url") or ""
    p = d.get("price_current")
    info = {}
    if p:
        try:
            info = landed(p, url if jp_domain(url) else "", tax_included=bool(sig.get("jp_tax_included")),
                          category=d.get("category") or "etc")
        except Exception:
            info = {}
    return {"store": d.get("store_name") or sig.get("store_kr") or store_kr(url), "info": info,
            "krw": info.get("krw") or d.get("krw_effective"), "p": p, "was": d.get("price_list"),
            "pct": d.get("discount_pct")}


def card_rows(d: dict, seen_kst) -> list[tuple[str, str]]:
    f = facts(d)
    i = f["info"]
    rows = [("관부가세", "$150 이하 · 없음(일본발)" if i.get("duty_free") else "$150 초과 · 있음(포함 계산)"),
            ("배송", i.get("ship_note") or "결제 화면에서 확인"),
            ("한국 도착 예상", f"₩{int(f['krw']):,}" if f["krw"] else "—"),
            ("확인 시각", f"{seen_kst:%m/%d %H:%M}")]
    return rows


JP_HOOK_AVOID = int(os.environ.get("THREADS_HOOK_AVOID", "4"))


def _pick(options: list, seed: str):
    import hashlib
    return options[int(hashlib.md5(seed.encode()).hexdigest(), 16) % len(options)]


def hooks_for(f: dict, d: dict, name: str, price: str) -> list[tuple[str, list[str]]]:
    """
    일본 딜 첫 줄 후보 — (훅 이름, 문장들). 근거가 강한 순서.
    후킹 문형 100선 중 사실로 뒷받침되는 것만 옮겼다(조건이 숫자·주장을 보장).
    """
    i, sig = f["info"], d.get("signals") or {}
    krw = _won(f["krw"]) if f["krw"] else ""
    out = []
    if i.get("direct") and i.get("ship_jpy") == 0 and krw:
        out.append(("jp_noforward", [
            f"일본 직구러 한정 꿀팁! 이제 배대지 안 써도 됩니다. {name} {price}",            # {대상} 한정 개꿀팁! 이제 {수고} 안 써도
            f"배대지 신청서 안 씀, 직배송 3~5영업일 컷. {name} {price}",                          # {귀찮은 것} 안 씀, {N} 컷
        ]))
    # 12/04: 커뮤니티 반응을 근거로 한 훅(jp_buzz)은 뺐다 — 모음 사이트의 반응 데이터를 공개 문구로 쓰지 않는다
    if not i.get("duty_free") and krw:
        out.append(("jp_150", [
            f"'$150' 모르면 일본 직구 가격이 거짓말합니다. {name}, 관부가세까지 넣으면 {krw}.",   # '이거' 모르면 {도구}가 거짓말
            f"미국처럼 $200 믿고 사면 안 됩니다. 일본발 면세한도는 $150, {name}은 세금 포함 {krw}.",
        ]))
    if (f["pct"] or 0) >= 20 and krw:
        out.append(("jp_pct", [
            f"할인율만 보고 결정하지 마세요. {name} {round(f['pct'])}% 할인, 진짜 볼 숫자는 한국 도착 {krw}.",
            f"{round(f['pct'])}% 할인? 엔저까지 겹치면 이야기가 달라요. {name}, 한국 도착 {krw}.",
        ]))
    if i.get("direct") and krw:
        out.append(("jp_still", [
            f"일본 직구, 설마 아직도 배대지부터 찾으세요? {name}, 아마존 재팬 한국 도착 {krw}.",     # 설마 아직도 {옛날 방법}?
            f"일본 아마존에 한국 주소 넣으면 생기는 일: 소비세가 빠진 가격. {name}, 한국 도착 {krw}.",  # {엉뚱한 행동}하면 생기는 일
        ]))
    if krw:
        out.append(("jp_won", [f"{name}, 일본에서 사면 한국 도착 {krw}.",
                               f"엔저에 이 가격이면 직구각? {name} {price}, 한국 도착 {krw}."]))
    return out


QUESTIONS_JP = ["이 가격이면 직구해볼 만할까요?", "여러분이라면 지금 사요, 더 기다려요?",
                "국내가랑 비교해 보면 어때요?", "이거 사면 어디에 제일 잘 쓸 것 같아요?"]


def compose(d: dict, recent_hooks: list[str] | None = None) -> dict:
    """스레드 일본 딜 글 — 첫 줄 = 🇯🇵 + 훅. 후속 약속 문구·출처 사이트 이름은 쓰지 않는다."""
    import kr_names as K
    f = facts(d)
    i = f["info"]
    title = (d.get("title_kr") or title_kr(d.get("title") or "")).strip()
    brand = (d.get("brand") or "").strip()
    name = K.headline_name(brand, title) if brand else title
    name = re.sub(r"[¥￥]\s?[\d,]+|\d[\d,]*\s?(?:엔|円)(?![가-힣])|배송비[^/]*$|무료\s*배송|무배", " ", name)
    name = re.sub(r"\s*[/|·,]\s*$", "", re.sub(r"\s{2,}", " ", name)).strip(" /|-·,")[:50] or title[:50]
    price = f"{yen(f['was'])} → {yen(f['p'])}" if f["was"] and f["p"] and f["was"] > f["p"] else yen(f["p"])
    seed = f"{title}{dt_day()}"
    used = set((recent_hooks or [])[:JP_HOOK_AVOID])
    cands = hooks_for(f, d, name, price)
    fresh = [c for c in cands if c[0] not in used] or cands
    hook, head = "", f"{name}, {price}"
    if fresh:
        top = fresh[:2]
        hook, opts = _pick(top, seed + "k")
        head = _pick(opts, seed + "h")
    L = ["🇯🇵 " + head, ""]
    if name not in head:
        L.append(f"{name} · {f['store']} {price}")
    elif price not in head:
        L.append(f"{f['store']} {price}")
    if f["pct"] and "할인" not in head:
        L.append(f"{f['store']}에서 {round(f['pct'])}% 할인 중이에요.")
    if f["krw"] and "한국 도착" not in head and "세금 포함" not in head:
        L.append(f"관부가세 없이 한국 도착 {_won(f['krw'])} 예상이에요." if i.get("duty_free")
                 else f"면세한도($150)를 넘어 관부가세까지 넣으면 한국 도착 {_won(f['krw'])} 예상이에요.")
    elif f["krw"] and i.get("duty_free"):
        L.append("일본발 면세한도($150) 안이라 관부가세는 없어요.")
    if i.get("direct") and hook != "jp_noforward":
        L.append("한국 직배송 대상이면 배대지 없이 받고, 9,000엔 이상이라 무료배송 프로모션도 해당될 수 있어요."
                 if i.get("ship_jpy") == 0 else "한국 직배송 대상이면 배대지 없이 받아요(배송비는 결제 화면에서 확인).")
    elif hook == "jp_noforward":
        L.append("결제 화면에서 '한국 직배송·무료배송' 표시만 확인하세요.")
    if i.get("direct"):
        L.append("엔화(JPY)로 결제해야 환전 수수료가 덜 붙어요.")
    if d.get("category") == "electronics" or ELEC.search(title):
        L.append("전자제품은 일본 전압(100V)·국내 AS 여부를 확인하세요.")
    L += ["", _pick(QUESTIONS_JP, seed + "q")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(L)).strip()[:500]
    link = d.get("buy_url") or d.get("url") or ""
    reply = (f"상품 링크: {link}\n"
             "결제 직전 화면에서 무료배송·관부가세 표시를 꼭 확인하세요. 가격·재고는 금방 바뀌어요.")
    if d.get("buy_url") and d.get("buy_url") != d.get("url"):
        reply = "이 링크는 제휴 링크로, 구매 시 일정액의 수수료를 제공받습니다.\n" + reply
    return {"text": text, "reply": reply[:500], "angle": "jp", "hook": hook}


def dt_day() -> str:
    return datetime.now(KST).strftime("%Y%m%d")


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    got = fetch_all()
    for x in got:
        x = score(x)
        print(f"{'통과' if x.passed_hard_filter else '탈락'} {x.score:>3} {yen(x.price_current):>10} "
              f"₩{x.krw_effective or 0:>9,} {x.title[:50]} | {x.url[:60]} {x.reject_reason}")

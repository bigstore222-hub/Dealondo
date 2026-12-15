"""
sources_reddit.py — 패션·스니커즈 딜 서브레딧(r/frugalmalefashion, r/SneakerDeals)을 공식 OAuth 로 수집

공개 RSS/JSON 은 서버 IP 에서 막힌다(2026-12-15 실측: .rss 404/429, .json 403). 그래서
reddit_price.py 와 같은 공식 앱 인증(client_credentials)만 쓴다.
  REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET   (reddit.com/prefs/apps 의 'script' 앱, 무료)
키가 없으면 빈 리스트 — scheduler 는 키가 있을 때만 이 소스를 부르고 기록도 남긴다(0건 오경보 방지).

글 제목 관례: "[Nordstrom Rack] Nike Air Max 90 - $59.97 (60% off)"
  · 현재가  = 제목의 첫 $ 금액
  · 정가    = "(orig/was/msrp $X)" 가 있으면 그것, 없으면 "N% off" 로 역산, 둘 다 없으면 비움
  · 링크    = 글이 가리키는 쇼핑몰 URL(레딧 글 주소 아님)
  · 거르기  = 추천수 MIN_SCORE 이상, MAX_AGE_HOURS 이내, 가격 있는 링크 글, Expired/Sold Out 플레어 제외
추천수는 Deal.community_votes 에 넣어 filter_engine 이 점수에 반영한다.
"""
from __future__ import annotations
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

SUBS = ("frugalmalefashion", "SneakerDeals")
UA = "dealondo-radar/1.0 (fashion deal reader)"
MIN_SCORE = 10
MAX_AGE_HOURS = 24
LIMIT = 50
REQUEST_TIMEOUT_SEC = 12
PULLPUSH_TIMEOUT_SEC = 20

_PRICE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)")
_PCT = re.compile(r"(\d{1,2})\s?%\s*off", re.I)
_ORIG = re.compile(r"(?:orig(?:inal(?:ly)?)?|was|msrp|reg(?:ular)?)\.?\s*:?\s*\$\s?(\d[\d,]*(?:\.\d{1,2})?)", re.I)
_STORE = re.compile(r"^\s*\[([^\]]{1,40})\]\s*")
_NAME_END = re.compile(r"\s[-–—:]\s*\$|\s+(?:for|from|at)\s+\$|\s+\$")
_DEAD_FLAIR = re.compile(r"expired|sold\s*out|ended", re.I)


def _money(s: str) -> float:
    return float(s.replace(",", ""))


def parse_title(title: str) -> tuple[str, str, float | None, float | None]:
    """(상품명, 쇼핑몰, 현재가, 정가). 가격이 없으면 현재가 None."""
    t = (title or "").strip()
    m = _STORE.match(t)
    store = m.group(1).strip() if m else ""
    rest = t[m.end():] if m else t
    name = _NAME_END.split(rest, maxsplit=1)[0].strip(" -–—:")
    prices = _PRICE.findall(rest)
    cur = _money(prices[0]) if prices else None
    lst = None
    o = _ORIG.search(rest)
    p = _PCT.search(rest)
    if cur and o and _money(o.group(1)) > cur:
        lst = _money(o.group(1))
    elif cur and p and 5 <= int(p.group(1)) <= 90:
        lst = round(cur / (1 - int(p.group(1)) / 100), 2)
    return name, store, cur, lst


def _image(d: dict) -> str:
    try:
        return d["preview"]["images"][0]["source"]["url"]
    except (KeyError, IndexError, TypeError):
        th = d.get("thumbnail") or ""
        return th if th.startswith("http") else ""


def parse_listing(listing: dict, sub: str, now: datetime | None = None) -> list:
    """Reddit 리스팅 JSON → Deal 리스트. 조건에 안 맞는 글은 조용히 건너뛴다."""
    from filter_engine import Deal   # 지연 import(순환참조 방지)
    try:
        import brands
        brand_of = lambda t: brands.lookup(t)[1]   # noqa: E731
    except Exception:
        brand_of = lambda t: ""                    # noqa: E731
    now = now or datetime.now(timezone.utc)
    rows: list = []
    for c in (listing.get("data") or {}).get("children", []):
        d = c.get("data") or {}
        url = d.get("url_overridden_by_dest") or d.get("url") or ""
        host = urllib.parse.urlsplit(url).netloc.lower()
        if (d.get("is_self") or d.get("over_18") or not url.startswith("http")
                or host.endswith(("reddit.com", "redd.it")) or _DEAD_FLAIR.search(d.get("link_flair_text") or "")):
            continue
        if (d.get("score") or 0) < MIN_SCORE:
            continue
        posted = datetime.fromtimestamp(d.get("created_utc") or 0, timezone.utc)
        if now - posted > timedelta(hours=MAX_AGE_HOURS):
            continue
        name, store, cur, lst = parse_title(d.get("title") or "")
        if not (cur and name):
            continue
        rows.append(Deal(
            source=f"reddit:{sub.lower()}",
            source_tier="T3",
            url=url,
            title=f"{store} {name}".strip() if store and store.lower() not in name.lower() else name,
            brand=brand_of(name),
            image=_image(d),
            price_current=cur,
            price_list=lst,
            currency="USD",
            community_votes=int(d.get("score") or 0),
            collection_method="api",
            posted_at=posted.isoformat(),
            signals={"reddit_sub": sub, "reddit_permalink": d.get("permalink") or ""},
        ))
    return rows


def _get_listing(sub: str, token: str) -> dict:
    req = urllib.request.Request(
        f"https://oauth.reddit.com/r/{sub}/new?limit={LIMIT}&raw_json=1",
        headers={"User-Agent": UA, "Authorization": f"bearer {token}"})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as r:
        return json.loads(r.read())


def pullpush_enabled() -> bool:
    return os.environ.get("REDDIT_PULLPUSH") == "1"


def _get_pullpush(sub: str) -> dict:
    """Pullpush(Pushshift 미러, 무인증)의 최신 글을 Reddit 리스팅 모양으로 감싸 parse_listing 을 재사용한다.
    shortcut: 2026-12-15 실측에서 검색 엔드포인트가 응답하지 않았다(루트만 200) → 기본 꺼짐(REDDIT_PULLPUSH=1 로 켠다).
    켠 뒤 source_run 에 posted_at 이 24시간 안인 글이 실제로 들어오는지 확인하고, 계속 0건이면 끈다."""
    q = urllib.parse.urlencode({"subreddit": sub, "size": LIMIT, "sort": "desc", "sort_type": "created_utc"})
    req = urllib.request.Request(f"https://api.pullpush.io/reddit/search/submission/?{q}",
                                 headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=PULLPUSH_TIMEOUT_SEC) as r:
        posts = json.loads(r.read()).get("data") or []
    return {"data": {"children": [{"data": p} for p in posts]}}


def fetch_reddit_fashion() -> list:
    """OAuth 키가 있으면 공식 API, 없고 REDDIT_PULLPUSH=1 이면 Pullpush, 둘 다 아니면 [].
    서브 하나라도 성공하면 그 결과를 쓰고, 전부 실패하면 예외(source_run 에 실패로 남김)."""
    token = None
    if os.environ.get("REDDIT_CLIENT_ID") and os.environ.get("REDDIT_CLIENT_SECRET"):
        import reddit_price
        token = reddit_price._auth_token()
    if token:
        get = lambda sub: _get_listing(sub, token)   # noqa: E731
    elif pullpush_enabled():
        get = _get_pullpush
    else:
        return []
    rows: list = []
    ok, last_err = 0, None
    for sub in SUBS:
        try:
            rows += parse_listing(get(sub), sub)
            ok += 1
        except Exception as e:
            last_err = e
            print(f"[reddit] r/{sub} 실패: {type(e).__name__}: {e}")
        time.sleep(1)   # 레딧 호출 간격
    if not ok and last_err:
        raise last_err
    return rows

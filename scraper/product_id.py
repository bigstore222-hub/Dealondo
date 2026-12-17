"""deal_key(게시글/딜 단위) -> product_id(상품 단위) 규칙. 가격 시계열을 상품별로 잇는 데 쓴다.

우선순위: amz:ASIN > wmt:상품번호 > model:브랜드:코드 > url:해시(판매처 직접 URL일 때만).
슬릭딜·딜뉴스·딜스오브아메리카 같은 모음 사이트의 글 주소는 상품 주소가 아니므로 url: 로 묶지 않는다
(묶으면 글마다 다른 id 가 되어 합쳐지지도 않고 의미도 없다). 확신이 없으면 None.
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlsplit

AGGREGATORS = ("slickdeals.net", "dealnews.com", "dealsofamerica.com", "techbargains.com", "bensbargains.com")
_AMZ_HOST = re.compile(r"(^|\.)(amazon\.[a-z.]+|a\.co|amzn\.to)$", re.I)
_AMZ_PATH = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?]|$)")
_WMT_PATH = re.compile(r"/ip/(?:[^/]+/)?(\d{6,})")
_TRACK = re.compile(r"^(utm_.*|ref|tag|aff_.*|clickid|fbclid|gclid|cmpid|cid|sid|irclickid|subid.*|iref)$", re.I)
_KEEP = {"id", "sku", "pid", "item", "model"}

_TOKEN = re.compile(r"\b[A-Z0-9]+(?:-[A-Z0-9]+)*\b", re.I)
# 용량·연도·사이즈·수량·규격 표현은 모델코드가 아니다. '3-PORT','10-CORE','4-PERSON' 같은 숫자-단어도 제외.
_NOT_CODE = re.compile(
    r"^(\d+(\.\d+)?(GB|TB|MB|W|WH|V|MAH|ML|OZ|LB|LBS|MM|CM|IN|FT|KG|G|L|HZ|GHZ|MHZ|K|PC|PCS|PK|CT|X|OFF|PACK|INCH|MP|FPS|DB)"
    r"|(19|20)\d\d|\d+(ST|ND|RD|TH)|\d+X\d+(FT|IN|MM|CM)?|(SIZE|SZ)-?\d+|USB-?[A-Z0-9]*|HDMI\d*|WI-?FI\d*"
    r"|BLUETOOTH\d*|COVID-?19|[A-Z]{1,2}-?\d{1,2}|\d+[A-Z]{0,2}"
    r"|\d+(RPM|CFM|PSI|SQFT|SQ|LUMENS?|BTU|WATTS?|AMPS?)|(UPF|SPF|MERV|IPX?|USB|HDMI|HDR|DDR|DOLBY)\d+[A-Z]*|\d+X\d+-?(INCH|IN|CM|MM)|\d+-\d+MM|\d+X\d+X\d+"
    r"|I[3579]-\d{4,5}[A-Z]*|(CORE|RYZEN)-?[A-Z0-9]+"
    r"|\d+-[A-Z]+(-\d+)?|[A-Z]+-\d+-[A-Z]+|\d+-?(STRIPES?|PIECES?|PORTS?|CORES?|TIERS?|PERSON|SPEEDS?|COLORS?))$", re.I)


def _asin(host: str, path: str):
    if _AMZ_HOST.search(host):
        m = _AMZ_PATH.search(path)
        return m.group(1) if m else None
    return None


def model_code(title: str):
    for tok in _TOKEN.findall(title or ""):
        t = tok.upper().strip("-")
        if len(re.sub(r"[^A-Z0-9]", "", t)) < 5 or len(t) > 20:
            continue
        if not (re.search(r"[A-Z]", t) and re.search(r"\d", t)):
            continue
        if _NOT_CODE.match(t):
            continue
        return t
    return None


def canon_url(url: str) -> str:
    u = urlsplit(url)
    host = (u.hostname or "").lower().removeprefix("www.")
    q = sorted((k, v) for k, v in parse_qsl(u.query) if k.lower() in _KEEP and not _TRACK.match(k))
    return f"{host}{u.path.rstrip('/')}" + ("?" + "&".join(f"{k}={v}" for k, v in q) if q else "")


_STORE_RE = None


def store_hint(text: str) -> str:
    """제목·본문 문구('Deals at REI', 'at Amazon.com', 'w/ Prime')에서 판매처 도메인을 읽는다. 없으면 ''."""
    global _STORE_RE
    from sources import _STORE_DOMAINS, store_domain   # 지연 import: sources 가 store 를 부른다
    if _STORE_RE is None:
        names = sorted(_STORE_DOMAINS, key=len, reverse=True)
        _STORE_RE = re.compile(r"(?:\bat|@|\bfrom|\bon)\s+(" + "|".join(re.escape(n) for n in names) + r")(?![\w])", re.I)
    t = text or ""
    m = _STORE_RE.search(t)
    if m:
        return store_domain(m.group(1))
    m = re.search(r"\bat\s+([a-z0-9-]+\.(?:com|net|org|co))\b", t, re.I)
    if m:
        return store_domain(m.group(1))
    if re.search(r"w/\s*Prime|free shipping with Prime", t, re.I):
        return "amazon.com"
    return ""


def sibling_keys(con, deal_key: str) -> list:
    """같은 상품의 deal_key 들(자기 포함). 가격 이력·관측 최저 배지를 상품 단위로 잇는 데 쓴다.
    amz:/wmt:/url: 은 상품 id 가 곧 판매처 상품이라 그대로 묶고, model: 은 판매처가 같을 때만 묶는다
    (다른 몰 가격을 한 줄로 섞으면 '최저'가 틀어진다). 모르면 [deal_key]."""
    try:
        r = con.execute("SELECT product_id, store_domain FROM product_map WHERE deal_key=?", (deal_key,)).fetchone()
        if not r or not r[0]:
            return [deal_key]
        pid, dom = r
        if pid.startswith(("amz:", "wmt:", "url:")):
            rows = con.execute("SELECT deal_key FROM product_map WHERE product_id=?", (pid,)).fetchall()
        elif dom:
            rows = con.execute("SELECT deal_key FROM product_map WHERE product_id=? AND store_domain=?",
                               (pid, dom)).fetchall()
        else:
            return [deal_key]
    except Exception:          # product_map 이 없는 DB(옛 DB·테스트)
        return [deal_key]
    keys = [k for (k,) in rows]
    return keys if deal_key in keys else keys + [deal_key]


def link_products(con) -> int:
    """같은 (판매처, 모델코드)에 확정 id(amz:/wmt:)가 정확히 하나뿐이면, 아직 id 가 없거나 model: 인 딜에 그 id 를 준다.
    모음 사이트 3곳이 같은 상품을 다른 글로 올려도 한 상품 시계열로 이어진다. 확정 id 가 둘 이상(색상·옵션 변형)이면 건드리지 않는다."""
    strong = con.execute(
        "SELECT model, store_domain, MIN(product_id) FROM product_map "
        "WHERE model<>'' AND store_domain<>'' AND (product_id LIKE 'amz:%' OR product_id LIKE 'wmt:%') "
        "GROUP BY model, store_domain HAVING COUNT(DISTINCT product_id)=1").fetchall()
    n = 0
    for model, dom, pid in strong:
        n += con.execute(
            "UPDATE product_map SET product_id=? WHERE model=? AND store_domain=? "
            "AND (product_id IS NULL OR product_id LIKE 'model:%')", (pid, model, dom)).rowcount
    return n


def product_id(url: str = "", title: str = "", brand: str = "", direct_url: str = ""):
    """direct_url: 모음 사이트 글에서 찾아낸 판매처 직접 주소(있으면 최우선)."""
    for link in (direct_url, url):
        if not link:
            continue
        try:
            u = urlsplit(link)
        except ValueError:
            continue
        host = (u.hostname or "").lower().removeprefix("www.")
        a = _asin(host, u.path)
        if a:
            return f"amz:{a}"
        if host.endswith("walmart.com"):
            m = _WMT_PATH.search(u.path)
            if m:
                return f"wmt:{m.group(1)}"
    m = model_code(title)
    if m:
        b = re.sub(r"[^A-Z0-9]", "", (brand or "").upper()) or "NA"
        return f"model:{b}:{m}"
    for link in (direct_url, url):
        if not link:
            continue
        host = (urlsplit(link).hostname or "").lower().removeprefix("www.")
        if host and not host.endswith(AGGREGATORS):
            return "url:" + hashlib.sha1(canon_url(link).encode()).hexdigest()[:12]
    return None

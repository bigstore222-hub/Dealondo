"""딜온도 데이터 위키 생성기 (1층: AI 없음, 비용 0)

페이지 두 종류
  브랜드 페이지 (정문)  wiki/brands/<slug>.html
     직구 가치(최근 90일 딜·평균 할인), 판매처 비교 표, 사이즈 경향, 국내가 비교,
     공식몰(adidas.com 등)이 있으면 "공식몰에서 사기" 칸을 여기에 합친다
  몰 페이지 (실행 가이드) wiki/stores/<slug>.html
     배송·관부가세·반품 후기, 이 몰에서 자주 싸게 나오는 브랜드
     공식몰은 몰 페이지를 만들지 않는다 (브랜드 페이지와 중복)
  목록                  wiki/index.html

페이지는 "최근 90일 딜 MIN_DEALS건 이상" 또는 "후기 MIN_REVIEWS건 이상"일 때만 만든다.
조건에서 빠진 페이지 파일은 지운다. 문장은 정해진 틀에 숫자만 끼운다.

실행
  SUPABASE_URL=... SUPABASE_SERVICE_KEY=... python scraper/wiki_build.py
  python scraper/wiki_build.py --fixture scraper/fixtures/wiki_sample.json --out wiki   # 샘플 시험

환경변수
  SUPABASE_URL, SUPABASE_SERVICE_KEY   (service_role 키는 GitHub Secrets 에만)
  WIKI_BASE_URL        사이트 주소 (sitemap·canonical 용)
  WIKI_MIN_REVIEWS     후기 숫자를 보여 줄 최소 건수 (기본 5)
  WIKI_MIN_DEALS       페이지를 만들 최소 딜 수 (기본 5)

표준 라이브러리만 쓴다 (Python 3.9 이상).
"""
import argparse
import glob
import html
import json
import os
import re
import statistics
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
MIN_REVIEWS = int(os.environ.get("WIKI_MIN_REVIEWS", "5"))
MIN_DEALS = int(os.environ.get("WIKI_MIN_DEALS", "5"))
DEAL_WINDOW_DAYS = 90
ARRIVAL_WINDOW_DAYS = 365
RETURN_WINDOW_DAYS = 730
KR_PRICE_WINDOW_DAYS = 30
RECENT_LIMIT = 10

RETURN_METHOD_KO = {"us_direct": "미국으로 직접 반품", "via_forwarder": "배대지 통해 반품",
                    "store_label": "몰 반품 라벨", "not_possible": "반품 불가"}
RETURN_RESULT_KO = {"refunded": "환불 완료", "partial": "부분 환불",
                    "denied": "환불 거부", "pending": "진행 중"}
FIT_KO = {"small": "작게 나옴", "true": "정사이즈", "large": "크게 나옴"}
TAG_KO = {"arrival": "도착 후기", "return": "반품", "kr_price": "국내가 비교"}


# ---------------------------------------------------------------------------
# 데이터 읽기
# ---------------------------------------------------------------------------
class Supabase:
    def __init__(self, url, key):
        self.base = url.rstrip("/") + "/rest/v1/"
        self.headers = {"apikey": key, "Authorization": "Bearer " + key}

    def get_all(self, table, params, page=1000):
        rows, offset = [], 0
        while True:
            q = dict(params)
            q["limit"] = str(page)
            q["offset"] = str(offset)
            url = self.base + table + "?" + urllib.parse.urlencode(q, safe="(),.*:")
            req = urllib.request.Request(url, headers=self.headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                chunk = json.loads(r.read().decode("utf-8"))
            rows.extend(chunk)
            if len(chunk) < page:
                return rows
            offset += page


def iso_days_ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def load_from_db():
    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_SERVICE_KEY")
    if not url or not key:
        sys.exit("SUPABASE_URL / SUPABASE_SERVICE_KEY 가 없습니다 (--fixture 로 시험 가능)")
    db = Supabase(url, key)
    return {
        "stores": db.get_all("stores", {"select": "id,slug,name,domain,ships_to_kr,free_return,policy_note"}),
        "brands": db.get_all("brands", {"select": "id,slug,name,official_store_id"}),
        "forwarders": db.get_all("forwarders", {"select": "id,slug,name"}),
        "deals": db.get_all("deals", {
            "select": "id,store_id,brand_id,price_usd,was_usd,status,posted_at",
            "posted_at": "gte." + iso_days_ago(DEAL_WINDOW_DAYS)}),
        "comments": db.get_all("comments", {
            "select": ("id,tag,body,created_at,helpful_count,store_id,brand_id,"
                       "profiles(nickname),comment_arrival(*),comment_return(*),comment_kr_price(*)"),
            "status": "eq.visible",
            "tag": "in.(arrival,return,kr_price)",
            "parent_id": "is.null",
            "created_at": "gte." + iso_days_ago(RETURN_WINDOW_DAYS),
            "order": "created_at.desc"}),
    }


def first(v):
    """PostgREST 1:1 embed 는 객체 또는 리스트로 올 수 있다."""
    if isinstance(v, list):
        return v[0] if v else None
    return v


def parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# ---------------------------------------------------------------------------
# 통계
# ---------------------------------------------------------------------------
def discount(d):
    try:
        p, w = float(d["price_usd"]), float(d["was_usd"])
    except (TypeError, ValueError, KeyError):
        return None
    if w <= 0 or p >= w:
        return None
    return 1 - p / w


def deal_summary(deals):
    discs = [x for x in (discount(d) for d in deals) if x is not None]
    return {
        "n": len(deals),
        "median_disc": statistics.median(discs) if discs else None,
        "live": sum(1 for d in deals if d.get("status") == "live"),
    }


def logistics(arr, ret, fwd_name):
    """배송·관부가세·반품 통계 (몰 페이지와 브랜드 공식몰 칸이 같이 쓴다)."""
    days = [a["days_to_arrive"] for a in arr if a.get("days_to_arrive")]
    by_fwd = defaultdict(list)
    for a in arr:
        if a.get("days_to_arrive"):
            by_fwd[fwd_name.get(a.get("forwarder_id"), "직배송")].append(a["days_to_arrive"])
    duty = [a["duty_paid_krw"] for a in arr if a.get("duty_paid_krw") is not None]
    results = Counter(r["result"] for r in ret)
    costs = [float(r["cost_usd"]) for r in ret if r.get("cost_usd") is not None]
    return {
        "arrival_n": len(arr),
        "median_days": statistics.median(days) if len(days) >= MIN_REVIEWS else None,
        "by_forwarder": {k: (statistics.median(v), len(v)) for k, v in by_fwd.items() if len(v) >= MIN_REVIEWS},
        "duty_n": len(duty),
        "duty_free_rate": (sum(1 for d in duty if d == 0) / len(duty)) if len(duty) >= MIN_REVIEWS else None,
        "return_n": len(ret),
        "refunded": results.get("refunded", 0),
        "decided": sum(v for k, v in results.items() if k != "pending"),
        "methods": Counter(r["method"] for r in ret),
        "avg_cost": (sum(costs) / len(costs)) if len(costs) >= MIN_REVIEWS else None,
    }


def build_stats(data):
    now = datetime.now(timezone.utc)
    arr_cut = now - timedelta(days=ARRIVAL_WINDOW_DAYS)
    kr_cut = (now - timedelta(days=KR_PRICE_WINDOW_DAYS)).date()
    fwd_name = {f["id"]: f["name"] for f in data["forwarders"]}

    st_arr, st_ret, st_recent = defaultdict(list), defaultdict(list), defaultdict(list)
    br_fit, br_recent, br_kr = defaultdict(Counter), defaultdict(list), defaultdict(list)
    br_reviews = Counter()
    pair_reviews = Counter()                      # (brand, store) 후기 수

    for c in data["comments"]:
        sid, bid = c.get("store_id"), c.get("brand_id")
        t = parse_time(c["created_at"])
        if c["tag"] == "arrival":
            if t < arr_cut:
                continue
            a = first(c.get("comment_arrival"))
            if sid is not None:
                st_recent[sid].append(c)
                if a:
                    st_arr[sid].append(a)
            if bid is not None:
                br_reviews[bid] += 1
                pair_reviews[(bid, sid)] += 1
                if a and (a.get("fit") or a.get("size_ordered")):
                    br_recent[bid].append(c)
                if a and a.get("fit"):
                    br_fit[bid][a["fit"]] += 1
        elif c["tag"] == "return":
            r = first(c.get("comment_return"))
            if sid is not None:
                st_recent[sid].append(c)
                if r:
                    st_ret[sid].append(r)
            if bid is not None:
                pair_reviews[(bid, sid)] += 1
        elif c["tag"] == "kr_price":
            k = first(c.get("comment_kr_price"))
            if bid is not None and k and datetime.fromisoformat(str(k["observed_at"])[:10]).date() >= kr_cut:
                br_kr[bid].append(c)
                br_reviews[bid] += 1

    deals_by_store, deals_by_brand = defaultdict(list), defaultdict(list)
    deals_by_pair = defaultdict(list)
    for d in data["deals"]:
        if d.get("store_id") is not None:
            deals_by_store[d["store_id"]].append(d)
        if d.get("brand_id") is not None:
            deals_by_brand[d["brand_id"]].append(d)
            deals_by_pair[(d["brand_id"], d["store_id"])].append(d)

    stores = {}
    for st in data["stores"]:
        sid = st["id"]
        lg = logistics(st_arr[sid], st_ret[sid], fwd_name)
        top_brands = Counter(d["brand_id"] for d in deals_by_store[sid] if d.get("brand_id") is not None)
        stores[sid] = dict(lg, deals=deal_summary(deals_by_store[sid]),
                           top_brands=top_brands.most_common(5),
                           recent=st_recent[sid][:RECENT_LIMIT])

    brands = {}
    for b in data["brands"]:
        bid = b["id"]
        sellers = []
        for (pb, psid), ds in deals_by_pair.items():
            if pb != bid:
                continue
            s = deal_summary(ds)
            s["store_id"] = psid
            s["reviews"] = pair_reviews[(bid, psid)]
            sellers.append(s)
        sellers.sort(key=lambda s: (-s["n"], -(s["median_disc"] or 0)))
        fit = br_fit[bid]
        fit_total = sum(fit.values())
        kr = []
        for c in br_kr[bid]:
            k = first(c.get("comment_kr_price"))
            kr.append((k["kr_shop"], k["kr_price_krw"], str(k["observed_at"])[:10], c["body"]))
        brands[bid] = {
            "deals": deal_summary(deals_by_brand[bid]),
            "sellers": sellers,
            "fit_total": fit_total,
            "fit": {k: v / fit_total for k, v in fit.items()} if fit_total >= MIN_REVIEWS else None,
            "kr": kr[:5],
            "reviews": br_reviews[bid],
            "recent": br_recent[bid][:RECENT_LIMIT],
        }
    return stores, brands


# ---------------------------------------------------------------------------
# HTML 조각
# ---------------------------------------------------------------------------
CSS = """
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,'Apple SD Gothic Neo','Noto Sans KR',sans-serif;
background:#0f1115;color:#e8eaed;line-height:1.55}
main{max-width:720px;margin:0 auto;padding:20px 16px 48px}
a{color:#7cc4ff}h1{font-size:22px;margin:8px 0 4px}h2{font-size:17px;margin:28px 0 10px}
.sub{color:#9aa0a6;font-size:13px}.badge{display:inline-block;background:#1d3b2a;color:#7ee2a8;
border-radius:6px;padding:2px 8px;font-size:12px;margin-right:6px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
.card{background:#181b22;border:1px solid #262a33;border-radius:12px;padding:14px}
.card .k{color:#9aa0a6;font-size:13px}.card .v{font-size:20px;font-weight:700;margin-top:2px}
.card .n{color:#9aa0a6;font-size:12px}.empty{color:#9aa0a6;font-size:14px}
ul.rev{list-style:none;padding:0;margin:0}ul.rev li{background:#181b22;border:1px solid #262a33;
border-radius:12px;padding:12px;margin-bottom:8px}.chip{display:inline-block;background:#262a33;
border-radius:6px;padding:1px 7px;font-size:12px;margin:4px 4px 0 0}
.meta{color:#9aa0a6;font-size:12px}table{width:100%;border-collapse:collapse;font-size:14px}
td,th{border-bottom:1px solid #262a33;padding:8px 4px;text-align:left}th{color:#9aa0a6;font-weight:400}
.box{background:#141a24;border:1px solid #233046;border-radius:12px;padding:14px;margin-top:10px}
footer{margin-top:36px;color:#6b7078;font-size:12px}
"""


def esc(s):
    return html.escape(str(s if s is not None else ""))


def fmt_days(x):
    return ("%.1f" % x).rstrip("0").rstrip(".") + "일"


def pct(x):
    return "%d%%" % round(x * 100)


def won(n):
    return format(int(n), ",") + "원"


def card(k, v, n):
    return ('<div class="card"><div class="k">%s</div><div class="v">%s</div>'
            '<div class="n">%s</div></div>') % (esc(k), esc(v), esc(n))


def collecting(n):
    return '<p class="empty">후기 모으는 중 (현재 %d건, %d건부터 표시)</p>' % (n, MIN_REVIEWS)


def review_chips(c):
    chips = []
    if c["tag"] == "arrival":
        a = first(c.get("comment_arrival")) or {}
        if a.get("days_to_arrive"):
            chips.append("배송 %d일" % a["days_to_arrive"])
        if a.get("duty_paid_krw") is not None:
            chips.append("관부가세 0원" if a["duty_paid_krw"] == 0 else "관부가세 " + won(a["duty_paid_krw"]))
        if a.get("size_ordered"):
            chips.append("%s %s" % (a["size_ordered"], FIT_KO.get(a.get("fit"), "")))
    elif c["tag"] == "return":
        r = first(c.get("comment_return")) or {}
        if r.get("method"):
            chips.append(RETURN_METHOD_KO.get(r["method"], r["method"]))
        if r.get("result"):
            chips.append(RETURN_RESULT_KO.get(r["result"], r["result"]))
        if r.get("cost_usd") is not None:
            chips.append("비용 $%s" % r["cost_usd"])
    return "".join('<span class="chip">%s</span>' % esc(x) for x in chips)


def review_list(items):
    if not items:
        return '<p class="empty">아직 후기가 없습니다.</p>'
    out = '<ul class="rev">'
    for c in items:
        nick = (first(c.get("profiles")) or {}).get("nickname", "")
        date = parse_time(c["created_at"]).astimezone(KST).strftime("%Y-%m-%d")
        out += '<li><div class="meta">[%s] %s · %s · 도움돼요 %d</div><div>%s</div>%s</li>' % (
            esc(TAG_KO.get(c["tag"], "")), esc(nick), esc(date), c.get("helpful_count", 0),
            esc(c["body"]), review_chips(c))
    return out + "</ul>"


def logistics_html(lg):
    """📦 배송·관부가세 + ↩️ 반품 블록."""
    out = "<h2>📦 배송 · 관부가세</h2>"
    cards = []
    if lg["median_days"] is not None:
        cards.append(card("도착까지 (중간값)", fmt_days(lg["median_days"]), "후기 %d건" % lg["arrival_n"]))
    for fname, (med, n) in sorted(lg["by_forwarder"].items(), key=lambda x: -x[1][1]):
        cards.append(card("%s 이용 시" % fname, fmt_days(med), "후기 %d건" % n))
    if lg["duty_free_rate"] is not None:
        cards.append(card("관부가세 0원으로 받음", pct(lg["duty_free_rate"]), "후기 %d건" % lg["duty_n"]))
    out += '<div class="grid">%s</div>' % "".join(cards) if cards else collecting(lg["arrival_n"])

    out += "<h2>↩️ 반품</h2>"
    if lg["decided"] >= MIN_REVIEWS:
        cards = [card("환불 완료", "%d / %d건" % (lg["refunded"], lg["decided"]), "진행 중 제외")]
        if lg["methods"]:
            m, n = lg["methods"].most_common(1)[0]
            cards.append(card("가장 많이 쓴 방법", RETURN_METHOD_KO.get(m, m), "%d건" % n))
        if lg["avg_cost"] is not None:
            cards.append(card("평균 반품 비용", "$%.0f" % lg["avg_cost"], "비용을 적은 후기 기준"))
        out += '<div class="grid">%s</div>' % "".join(cards)
    else:
        out += collecting(lg["decided"])
    return out


def page_shell(title, desc, body, canonical):
    canon = '<link rel="canonical" href="%s">' % esc(canonical) if canonical else ""
    return ("<!DOCTYPE html><html lang=\"ko\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>%s</title><meta name=\"description\" content=\"%s\">%s"
            "<style>%s</style></head><body><main>%s</main></body></html>") % (
        esc(title), esc(desc), canon, CSS, body)


# ---------------------------------------------------------------------------
# 페이지
# ---------------------------------------------------------------------------
class Ctx:
    def __init__(self, data, stores, brands, made_stores, made_brands, updated, base_url):
        self.store = {s["id"]: s for s in data["stores"]}
        self.brand = {b["id"]: b for b in data["brands"]}
        self.official_of = {b["official_store_id"]: b["id"] for b in data["brands"] if b.get("official_store_id")}
        self.s, self.b = stores, brands
        self.made_stores, self.made_brands = made_stores, made_brands
        self.updated, self.base = updated, base_url.rstrip("/")

    def store_link(self, sid, prefix):
        if sid is None:
            return "판매처 미확인"
        st = self.store.get(sid)
        if not st:
            return ""
        if sid in self.official_of:                      # 공식몰 → 브랜드 페이지로
            bid = self.official_of[sid]
            if bid in self.made_brands:
                return '<a href="%sbrands/%s.html">%s (공식몰)</a>' % (prefix, esc(self.brand[bid]["slug"]), esc(st["name"]))
            return esc(st["name"]) + " (공식몰)"
        if sid in self.made_stores:
            return '<a href="%sstores/%s.html">%s</a>' % (prefix, esc(st["slug"]), esc(st["name"]))
        return esc(st["name"])

    def brand_link(self, bid, prefix):
        b = self.brand.get(bid)
        if not b:
            return ""
        if bid in self.made_brands:
            return '<a href="%sbrands/%s.html">%s</a>' % (prefix, esc(b["slug"]), esc(b["name"]))
        return esc(b["name"])

    def canonical(self, path):
        return self.base + "/wiki/" + path if self.base else ""


def render_brand(b, ctx):
    s = ctx.b[b["id"]]
    name = b["name"]
    body = '<p class="sub"><a href="../index.html">← 브랜드·쇼핑몰 목록</a></p>'
    body += "<h1>%s 해외직구 가이드</h1>" % esc(name)
    body += '<p class="sub">최근 90일 딜 %d건 · 후기 %d건 · %s 업데이트</p>' % (s["deals"]["n"], s["reviews"], esc(ctx.updated))

    body += "<h2>💰 직구할 가치</h2>"
    cards = [card("최근 90일 딜", "%d건" % s["deals"]["n"], "지금 진행 중 %d건" % s["deals"]["live"])]
    if s["deals"]["median_disc"] is not None:
        cards.append(card("평균 할인율 (중간값)", pct(s["deals"]["median_disc"]), "표기 정가 기준"))
    body += '<div class="grid">%s</div>' % "".join(cards)
    if s["kr"]:
        body += "<h2>🇰🇷 국내가 비교 (최근 30일 후기)</h2><table><tr><th>국내몰</th><th>가격</th><th>날짜</th></tr>"
        for shop, price, day, _b in s["kr"]:
            body += "<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (esc(shop), esc(won(price)), esc(day))
        body += "</table>"

    body += "<h2>🛒 어디서 사면 좋은가 (최근 90일)</h2>"
    if s["sellers"]:
        body += "<table><tr><th>판매처</th><th>딜</th><th>평균 할인</th><th>후기</th></tr>"
        for r in s["sellers"]:
            body += "<tr><td>%s</td><td>%d건</td><td>%s</td><td>%d건</td></tr>" % (
                ctx.store_link(r["store_id"], "../"), r["n"],
                pct(r["median_disc"]) if r["median_disc"] is not None else "-", r["reviews"])
        body += "</table>"
    else:
        body += '<p class="empty">최근 90일 딜 기록이 없습니다.</p>'

    body += "<h2>👟 사이즈 경향</h2>"
    if s["fit"]:
        body += '<div class="grid">%s</div>' % "".join(
            card(FIT_KO[k], pct(s["fit"].get(k, 0)), "후기 %d건" % s["fit_total"]) for k in ("small", "true", "large"))
    else:
        body += collecting(s["fit_total"])

    osid = b.get("official_store_id")
    if osid and osid in ctx.s:
        ost = ctx.store[osid]
        body += '<div class="box"><b>🛡️ 공식몰에서 사기 — %s</b>' % esc(ost["domain"])
        if ost.get("policy_note"):
            body += "<p>%s</p>" % esc(ost["policy_note"])
        body += logistics_html(ctx.s[osid]) + "</div>"

    body += "<h2>최근 사이즈 후기</h2>" + review_list(s["recent"])
    body += "<footer>딜 숫자는 딜온도가 수집한 최근 90일 딜, 후기 숫자는 직구족이 남긴 댓글을 그대로 집계한 값입니다.</footer>"

    desc = "%s 직구: 최근 90일 딜 %d건" % (name, s["deals"]["n"])
    if s["deals"]["median_disc"] is not None:
        desc += ", 평균 할인 %s" % pct(s["deals"]["median_disc"])
    if s["fit"]:
        top = max(s["fit"], key=s["fit"].get)
        desc += ", 사이즈 %s %s" % (FIT_KO[top], pct(s["fit"][top]))
    return page_shell("%s 해외직구 가이드 — 할인·판매처·사이즈 | 딜온도" % name, desc, body,
                      ctx.canonical("brands/%s.html" % b["slug"]))


def render_store(st, ctx):
    s = ctx.s[st["id"]]
    name = st["name"]
    total = s["arrival_n"] + s["return_n"]
    body = '<p class="sub"><a href="../index.html">← 브랜드·쇼핑몰 목록</a></p>'
    body += "<h1>%s 해외직구 후기</h1>" % esc(name)
    badges = '<span class="badge">🛡️ 공식 도메인 %s</span>' % esc(st["domain"])
    if st.get("free_return"):
        badges += '<span class="badge">무료 반품</span>'
    body += "<p>%s</p>" % badges
    body += '<p class="sub">최근 90일 딜 %d건 · 후기 %d건 · %s 업데이트</p>' % (s["deals"]["n"], total, esc(ctx.updated))
    if st.get("policy_note"):
        body += "<p>%s</p>" % esc(st["policy_note"])

    body += logistics_html(s)

    if s["top_brands"]:
        body += "<h2>🏷️ 이 몰에서 자주 싸게 나오는 브랜드 (최근 90일)</h2><table><tr><th>브랜드</th><th>딜</th></tr>"
        for bid, n in s["top_brands"]:
            body += "<tr><td>%s</td><td>%d건</td></tr>" % (ctx.brand_link(bid, "../"), n)
        body += "</table>"

    body += "<h2>최근 후기</h2>" + review_list(s["recent"])
    if s["deals"]["live"]:
        body += '<p><a href="../../index.html">%s 진행 중인 딜 %d개 보기 →</a></p>' % (esc(name), s["deals"]["live"])
    body += ("<footer>숫자는 직구족이 남긴 후기를 그대로 집계한 값입니다. "
             "도착후기는 최근 12개월, 반품은 최근 24개월 기준.</footer>")

    if s["median_days"] is not None:
        desc = "%s 직구 실제 후기: 도착까지 중간 %s" % (name, fmt_days(s["median_days"]))
        if s["duty_free_rate"] is not None:
            desc += ", 관부가세 0원 %s" % pct(s["duty_free_rate"])
    else:
        desc = "%s 해외직구 배송·관부가세·반품 후기 모음" % name
    return page_shell("%s 해외직구 후기 — 배송·관부가세·반품 | 딜온도" % name, desc, body,
                      ctx.canonical("stores/%s.html" % st["slug"]))


def render_index(ctx):
    body = "<h1>해외직구 브랜드·쇼핑몰 가이드</h1>"
    body += '<p class="sub">딜 기록과 직구족 후기를 자동 집계 · %s 업데이트</p>' % esc(ctx.updated)
    body += "<h2>브랜드</h2><table><tr><th>브랜드</th><th>90일 딜</th><th>평균 할인</th><th>후기</th></tr>"
    for bid in sorted(ctx.made_brands, key=lambda i: -ctx.b[i]["deals"]["n"]):
        s = ctx.b[bid]
        md = pct(s["deals"]["median_disc"]) if s["deals"]["median_disc"] is not None else "-"
        body += "<tr><td>%s</td><td>%d건</td><td>%s</td><td>%d건</td></tr>" % (
            ctx.brand_link(bid, ""), s["deals"]["n"], md, s["reviews"])
    body += "</table><h2>쇼핑몰</h2><table><tr><th>쇼핑몰</th><th>도착까지</th><th>후기</th></tr>"
    for sid in sorted(ctx.made_stores, key=lambda i: -(ctx.s[i]["arrival_n"] + ctx.s[i]["return_n"])):
        s = ctx.s[sid]
        md = fmt_days(s["median_days"]) if s["median_days"] is not None else "모으는 중"
        body += "<tr><td>%s</td><td>%s</td><td>%d건</td></tr>" % (
            ctx.store_link(sid, ""), esc(md), s["arrival_n"] + s["return_n"])
    body += "</table>"
    return page_shell("해외직구 브랜드·쇼핑몰 가이드 | 딜온도",
                      "브랜드별 직구 할인·판매처·사이즈, 쇼핑몰별 배송·관부가세·반품 후기 모음",
                      body, ctx.canonical("index.html"))


# ---------------------------------------------------------------------------
# sitemap
# ---------------------------------------------------------------------------
def last_activity(data):
    """(store_id|brand_id, id) → 마지막 딜·후기 시각. 페이지 내용이 바뀌는 시점."""
    last = {}
    for rows, col in ((data["deals"], "posted_at"), (data["comments"], "created_at")):
        for r in rows:
            if not r.get(col):
                continue
            t = parse_time(r[col])
            for k in ("store_id", "brand_id"):
                if r.get(k) is not None and ((k, r[k]) not in last or t > last[(k, r[k])]):
                    last[(k, r[k])] = t
    return last


def sitemap_tier(last, now):
    """새 활동이 있는 페이지로 크롤을 몰아준다: 3일 이내 hourly, 14일 이내 daily, 그 뒤 weekly."""
    if last is None:
        return "weekly", "0.4"
    age = now - last
    if age <= timedelta(days=3):
        return "hourly", "0.8"
    if age <= timedelta(days=14):
        return "daily", "0.6"
    return "weekly", "0.4"


def sitemap_xml(entries, now):
    """entries: [(url, 마지막 활동 시각 또는 None, priority 덮어쓰기 또는 None)]"""
    out = []
    for url, last, prio in entries:
        cf, pr = sitemap_tier(last, now)
        lm = "<lastmod>%s</lastmod>" % last.date().isoformat() if last else ""
        out.append("<url><loc>%s</loc>%s<changefreq>%s</changefreq><priority>%s</priority></url>"
                   % (esc(url), lm, cf, prio or pr))
    return ('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(out) + "</urlset>")


# ---------------------------------------------------------------------------
# 파일 쓰기
# ---------------------------------------------------------------------------
def strip_time(text):
    return re.sub(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} 업데이트", "", text)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            if strip_time(f.read()) == strip_time(text):   # 시각만 바뀌면 다시 쓰지 않음 → 불필요한 커밋 방지
                return False
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", help="DB 대신 읽을 JSON 파일")
    ap.add_argument("--out", default="wiki", help="출력 폴더 (기본: 레포 루트 wiki/)")
    args = ap.parse_args()

    if args.fixture:
        with open(args.fixture, encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = load_from_db()

    stores, brands = build_stats(data)
    official = {b["official_store_id"] for b in data["brands"] if b.get("official_store_id")}

    made_stores = {st["id"] for st in data["stores"]
                   if st["id"] not in official
                   and (stores[st["id"]]["deals"]["n"] >= MIN_DEALS
                        or stores[st["id"]]["arrival_n"] + stores[st["id"]]["return_n"] >= MIN_REVIEWS)}
    made_brands = {b["id"] for b in data["brands"]
                   if brands[b["id"]]["deals"]["n"] >= MIN_DEALS or brands[b["id"]]["reviews"] >= MIN_REVIEWS}

    ctx = Ctx(data, stores, brands, made_stores, made_brands,
              datetime.now(KST).strftime("%Y-%m-%d %H:%M"), os.environ.get("WIKI_BASE_URL", ""))

    keep, changed = set(), 0
    for b in data["brands"]:
        if b["id"] in made_brands:
            p = os.path.join(args.out, "brands", b["slug"] + ".html")
            keep.add(os.path.normpath(p))
            changed += write(p, render_brand(b, ctx))
    for st in data["stores"]:
        if st["id"] in made_stores:
            p = os.path.join(args.out, "stores", st["slug"] + ".html")
            keep.add(os.path.normpath(p))
            changed += write(p, render_store(st, ctx))
    changed += write(os.path.join(args.out, "index.html"), render_index(ctx))

    removed = 0
    for p in glob.glob(os.path.join(args.out, "brands", "*.html")) + glob.glob(os.path.join(args.out, "stores", "*.html")):
        if os.path.normpath(p) not in keep:          # 조건에서 빠진 페이지 정리
            os.remove(p)
            removed += 1

    if ctx.base:
        last = last_activity(data)
        entries = [("%s/wiki/brands/%s.html" % (ctx.base, ctx.brand[i]["slug"]), last.get(("brand_id", i)), None)
                   for i in sorted(made_brands)]
        entries += [("%s/wiki/stores/%s.html" % (ctx.base, ctx.store[i]["slug"]), last.get(("store_id", i)), None)
                    for i in sorted(made_stores)]
        newest = max((e[1] for e in entries if e[1]), default=None)
        entries.insert(0, ("%s/wiki/index.html" % ctx.base, newest, "1.0"))
        write(os.path.join(args.out, "sitemap.xml"), sitemap_xml(entries, datetime.now(timezone.utc)))

    print("브랜드 페이지 %d · 몰 페이지 %d · 바뀐 파일 %d · 지운 파일 %d"
          % (len(made_brands), len(made_stores), changed, removed))


if __name__ == "__main__":
    main()

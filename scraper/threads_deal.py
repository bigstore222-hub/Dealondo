"""
threads_deal.py — 타임딜 즉시 게시 (스레드 @deal_ondo)

텔레그램으로 받은 딜의 상품 링크 하나만 넣으면:
  1) 딜보드(deals.json)에서 그 상품을 찾아 가격·할인·한국 도착가를 가져온다
     (딜보드는 수집 실행 때마다 갱신되므로, 마지막으로 확인된 시각이 오래됐으면 멈춘다)
  2) 딜 카드 이미지(1080×1350)를 만들어 리포에 커밋 → 공개 주소(raw.githubusercontent.com)
  3) 글 + 첫 답글(상품 링크)을 스레드에 바로 게시
  4) 결과를 텔레그램으로 알리고 threads_status.json 에 기록

실행: GitHub → Actions → "Dealondo 타임딜 게시" → Run workflow → 상품 링크 붙여넣기
로컬: python threads_deal.py --url <상품링크> [--dry-run] [--force]
"""
from __future__ import annotations
import netguard
import argparse, datetime as dt, hashlib, html, json, os, re, subprocess, sys, time, urllib.request
from pathlib import Path

import threads_api as T
import threads_post as TP

ROOT = Path(__file__).resolve().parent.parent
BOARD = ROOT / "deals.json"
CARD_DIR = ROOT / "threads" / "deals"
TEMPLATE = Path(__file__).with_name("deal_card.html")
KST = dt.timezone(dt.timedelta(hours=9))
REPO = os.environ.get("GITHUB_REPOSITORY", "bigstore222-hub/Dealondo")
MAX_AGE_H = float(os.environ.get("DEAL_MAX_AGE_HOURS", "6"))

STORES = {"nordstromrack.com": "Nordstrom Rack", "nordstrom.com": "Nordstrom", "zappos.com": "Zappos",
          "6pm.com": "6pm", "amazon.com": "Amazon", "woot.com": "Woot", "bestbuy.com": "Best Buy",
          "macys.com": "Macy's", "ebay.com": "eBay", "walmart.com": "Walmart", "target.com": "Target",
          "carhartt.com": "Carhartt", "adidas.com": "adidas", "nike.com": "Nike",
          "saksoff5th.com": "Saks OFF 5TH", "bloomingdales.com": "Bloomingdale's",
          "a.co": "Amazon", "amzn.to": "Amazon", "amzn.com": "Amazon", "ebay.io": "eBay",
          "mcys.co": "Macy's",
          # 일본 직구(12/04)
          "amazon.co.jp": "아마존 재팬", "amzn.asia": "아마존 재팬", "rakuten.co.jp": "라쿠텐",
          "yodobashi.com": "요도바시", "biccamera.com": "빅카메라", "zozo.jp": "조조타운"}
# 딜 글 이미지: 11/18 결정 — 카드 한 장만. 실측(11/18까지) 사진+카드(넘겨보기) 11개 조회수 중간값 3·최대 6,
# 카드 한 장 15개 중간값 5·최대 183. 다시 넘겨보기로 올리려면 THREADS_DEAL_CAROUSEL=1
CAROUSEL = (os.environ.get("THREADS_DEAL_CAROUSEL") or "0").strip() in ("1", "on", "true")
# 질문은 상품 종류에 맞춰 고른다(어느 글에나 붙는 질문은 자동 게시물처럼 보여 답글이 안 달린다)
QUESTIONS = {
    "clothes": ["이 가격이면 사이즈 모험해볼 만할까요?", "이 가격이면 한 사이즈 크게 사두시겠어요?"],
    "shoes": ["신발은 사이즈 실패가 무서운데, 이 가격이면 도전하시겠어요?", "이 가격이면 반 사이즈 고민 없이 사시겠어요?"],
    "bags": ["이 가격이면 선물용으로 하나 더 사두시겠어요?", "이 가격이면 데일리로 막 들어도 괜찮겠죠?"],
    "electronics": ["국내 가격이랑 비교하면 어떠세요?", "이 가격이면 지금 바꾸시겠어요?"],
    "etc": ["이 가격이면 장바구니 담으시겠어요?", "이 가격, 직구해볼 만할까요?"],
}
BF_WINDOW = ((11, 20), (12, 1))     # 이 기간엔 주제 태그를 '블랙프라이데이'로 (사이버먼데이 한국 날짜까지)
# 딜 글 하루 상한 — 11/25 사용자 결정: 하루 5개.
# 근거(metrics.json 11/17~11/24): 하루 딜 글이 늘수록 글 1개당 조회가 41회 → 11회로 떨어짐.
# 정보 글·데이터 글(info_posts)은 세지 않는다. 모아보기 글은 1개로 센다. 0 이면 상한 없음.
DAY_MAX = int(os.environ.get("THREADS_DEAL_DAY_MAX", "3"))
# 12/04 사용자 결정: 미국·일본 딜 글 상한을 따로 센다 — 미국 하루 5개 + 일본 하루 5개.
# 12/21 사용자 결정: 정보 글 비중을 늘리려고 미국 3개 + 일본 2개로 낮춘다(스포트라이트 글은 세지 않는다).
DAY_MAX_JP = int(os.environ.get("THREADS_DEAL_DAY_MAX_JP", "2"))
# 글 첫 줄 맨 앞 나라 국기(🇺🇸 / 🇯🇵). 첫 줄은 훅 자리라 따로 줄을 쓰지 않고 국기만 붙인다(12/04). 끄려면 THREADS_COUNTRY_TAG=0
COUNTRY_TAG = (os.environ.get("THREADS_COUNTRY_TAG") or "1").strip() not in ("0", "off", "false")


def country(d: dict | None = None, url: str = "") -> str:
    import jp
    return jp.deal_country(d) if d else jp.country_of(url)


def day_max(c: str) -> int:
    return DAY_MAX_JP if c == "JP" else DAY_MAX


def opener(text: str) -> str:
    """글의 첫 문장(앞의 국기·예전 '○○직구' 표시 줄은 뺀다) — 첫 문장 겹침 방지·기록용."""
    for ln in (text or "").split("\n"):
        ln = re.sub(r"^\s*(🇺🇸|🇯🇵)\s*", "", ln).strip()
        if ln and ln not in ("미국직구", "일본직구"):
            return ln
    return ""


def norm(u: str) -> str:
    u = (u or "").strip().split("#")[0].split("?")[0].rstrip("/").lower()
    return re.sub(r"^https?://(www\.)?", "", u)


def find_deal(url: str) -> dict | None:
    data = json.loads(BOARD.read_text(encoding="utf-8"))
    want = norm(url)
    ids = re.findall(r"\d{5,}", want)
    for d in data.get("deals", []):
        for key in ("url", "buy_url"):
            have = norm(d.get(key, ""))
            if have and (have == want or (ids and ids[-1] in have and have.split("/")[0] == want.split("/")[0])):
                return d
    return None


def store_name(d: dict) -> str:
    src = (d.get("source") or "").split(":")[-1]
    import deal_writer as W                       # 딜을 모아 온 사이트 이름은 글·카드에 내지 않는다
    known = STORES.get(src) or W.STORES.get(src)
    name = d.get("store_name") or known or ("" if W.internal_name(src) else src) or "미국 쇼핑몰"
    return "미국 쇼핑몰" if W.SOURCE_NAMES.search(name) else name


def money(v: float, cur: str = "USD") -> str:
    if (cur or "USD").upper() == "JPY":
        return f"¥{int(round(v)):,}"
    return f"${v:,.2f}".replace(".00", "")


def duty_line(d: dict) -> str:
    if country(d) == "JP":
        import jp
        i = jp.facts(d)["info"]
        return "$150 이하라 관부가세 없음 (일본발 기준)" if i.get("duty_free") else (
            f"관부가세 포함 예상 약 ₩{int(i['krw']):,}" if i.get("krw") else "면세한도($150) 초과 — 관부가세 확인 필요")
    p = d.get("price_current") or 0
    # 무선 통신 기능이 있는 전자기기만 미국발이어도 $150 (목록통관 배제). SSD 등 나머지는 $200.
    import product_page
    limit = 150 if product_page.WIRELESS.search(f"{d.get('brand') or ''} {d.get('title') or ''}") else 200
    if p and p <= limit:
        return f"${limit} 이하라 관부가세 없음 (미국발 기준)"
    krw = d.get("krw_effective")
    return f"관부가세 포함 예상 약 ₩{krw:,}" if krw else "면세한도 초과 — 관부가세 확인 필요"


def card_money_rows(d: dict) -> list[tuple[str, str]]:
    """미국 딜 카드의 세금·배송 줄. 총액이 있으면 한국 도착 총액을 보여준다."""
    duty = duty_line(d).split(" (")[0].replace("이하라 관부가세 없음", "이하 · 없음")
    lo, hi = d.get("total_krw_min"), d.get("total_krw_max")
    if not (lo and hi):
        return [("관부가세", duty), ("배대지 배송비", "별도")]
    if "없음" not in duty:
        duty = "면세한도 초과 · 총액에 포함"
    rng = f"₩{lo:,.0f}" + (f"~{hi:,.0f}" if hi > lo else "")
    return [("관부가세", duty), ("한국 도착(배대지 포함)", rng)]


def topic_tag(now: dt.datetime | None = None) -> str | None:
    """
    주제 태그. 10/22 기본 태그를 켠 뒤 조회수가 떨어져 기본은 '태그 없음'.
    THREADS_TOPIC_TAG=auto 면 평소 #해외직구 · 블프 기간 #블랙프라이데이, 다른 값이면 그 태그.
    """
    v = (os.environ.get("THREADS_TOPIC_TAG") or "").strip()
    if not v:
        return None
    if v != "auto":
        return v
    n = now or dt.datetime.now(KST)
    (m1, d1), (m2, d2) = BF_WINDOW
    return "블랙프라이데이" if (m1, d1) <= (n.month, n.day) <= (m2, d2) else "해외직구"


def board_fx() -> float | None:
    try:
        return json.loads(BOARD.read_text(encoding="utf-8")).get("fx_usd_krw")
    except Exception:
        return None


def recent_posts(n: int = 6) -> list[dict]:
    try:
        st = json.loads(TP.STATUS_JSON.read_text(encoding="utf-8"))
    except Exception:
        return []
    return [x for x in st.get("deals", []) if x.get("result") == "게시 완료"][:n]


def posted_today(now: dt.datetime | None = None, country_: str | None = None) -> int:
    """오늘(한국 시간) 올린 딜 글 수. 모아보기는 여러 딜이 링크 하나를 공유하므로 링크 기준으로 1개.
    country_ 를 주면 그 나라 글만 센다(12/04: 미국·일본 상한 따로). 예전 기록은 주소로 나라를 추정."""
    today = (now or dt.datetime.now(KST)).astimezone(KST).date()
    keys = set()
    for x in recent_posts(50):
        if country_ and (x.get("country") or country(url=x.get("url") or "")) != country_:
            continue
        try:
            if dt.datetime.fromisoformat(x["at"]).astimezone(KST).date() == today:
                keys.add(x.get("link") or norm(x.get("url", "")))
        except Exception:
            pass
    return len(keys)


def compose_post(d: dict, seen_kst: dt.datetime | None = None, recent_drafts: list[dict] | None = None) -> dict:
    """
    상품 특성에 맞는 각도로 글을 쓴다(deal_writer). 최근 게시글·방금 만든 미리보기와 각도·첫 문장이 겹치지 않게.
    recent_drafts: 최근 미리보기 [{'angle':…, 'text':…}] — 여러 링크를 연달아 보내도 같은 느낌이 안 나도록.
    """
    rd = recent_drafts or []
    rp = recent_posts(30)      # 글 모음에서 최근 쓴 것을 피하려면 넉넉히 본다
    if country(d) == "JP":
        import jp
        return jp.compose(d, recent_hooks=[x.get("hook") or "-" for x in rd] + [x.get("hook") or "-" for x in rp])
    import deal_writer as W
    angles = [x.get("angle") for x in rd if x.get("angle")] + [x.get("angle") for x in rp if x.get("angle")]
    openers = [opener(x.get("text") or "") for x in rd] + [x.get("opener") for x in rp if x.get("opener")]
    hooks = [x.get("hook") or "-" for x in rd] + [x.get("hook") or "-" for x in rp]    # '-' = 훅 없이 쓴 글
    r = W.compose(d, board_fx(), angles, openers, recent_hooks=hooks)
    if COUNTRY_TAG and not r["text"].startswith("🇺🇸"):
        r["text"] = ("🇺🇸 " + r["text"])[:500]
    return r


def build_text(d: dict, seen_kst: dt.datetime) -> tuple[str, str]:
    r = compose_post(d, seen_kst)
    return r["text"], r["reply"]


def build_text_legacy(d: dict, seen_kst: dt.datetime) -> tuple[str, str]:
    """
    첫 줄 = 한국어로 '무엇인지' + 가격 변화 (피드에서 멈추게 하는 줄)
    본문은 짧게, 세부(관부가세·확인 시각)는 카드 이미지에 맡긴다.
    """
    import kr_names as K
    now, was, pct = d["price_current"], d.get("price_list"), d.get("discount_pct")
    brand, title = (d.get("brand") or "").strip(), (d.get("title") or "").strip()
    head = K.headline_name(brand, title)
    g = K.gender(title, d.get("url") or "", d.get("gender") or "")
    lines = [f"{head}, {money(was)} → {money(now)}" if was else f"{head} {money(now)}", ""]
    lines.append(f"{store_name(d)}에서 {round(pct)}% 할인 중이에요." if pct else f"{store_name(d)} 판매가예요.")
    if g:
        lines[-1] += f" ({g})"
    duty = duty_line(d)
    if "없음" in duty:
        lim = "150" if "$150" in duty else "200"
        lines.append(f"${lim} 이하라 관부가세 없고, 배대지 배송비만 더하면 돼요.")
    else:
        lines.append(duty.replace("관부가세 포함 예상", "관부가세 포함하면") + ", 배대지 배송비는 별도예요.")
    kr, krw = d.get("kr_lowest_price"), d.get("krw_effective")
    if kr and krw and kr > krw:
        lines.append(f"국내 최저가는 ₩{int(kr):,}(네이버 쇼핑)이에요.")
    if d.get("coupon_code"):
        lines.append(f"코드 {d['coupon_code']} 적용 기준이에요.")
    lines.append("")
    lines.append("이 할인 폭이면 사이즈가 몇 시간 안에 빠져요." if pct and pct >= 60 and K.kind(title) in ("clothes", "shoes")
                 else ("할인 폭이 큰 딜이라 재고가 금방 빠질 수 있어요." if pct and pct >= 60 else "가격·재고는 금방 바뀌어요."))
    qs = QUESTIONS[K.kind(title)]
    lines.append(qs[int(hashlib.md5(title.encode()).hexdigest(), 16) % len(qs)])
    text = "\n".join(lines)
    reply = (f"상품 링크: {d.get('buy_url') or d['url']}\n"
             "이런 딜을 매일 골라 올려요. 팔로우해두면 놓치지 않아요.")
    if d.get("buy_url") and d["buy_url"] != d["url"]:
        reply = "이 링크는 제휴 링크로, 구매 시 일정액의 수수료를 제공받습니다.\n" + reply
    return text[:500], reply[:500]


def product_image(d: dict) -> str | None:
    """딜보드의 상품 사진 주소. 썸네일 크기로 저장된 경우 피드에 맞는 크기로 바꾼다."""
    u = (d.get("image") or "").strip()
    if not u.startswith("http"):
        return None
    if "nordstrommedia.com" in u:          # 노드스트롬·랙: 480px 썸네일 → 800×1200
        u = u.split("?")[0] + "?h=1200&w=800&dpr=1"
    return u


def image_ok(url: str) -> bool:
    try:
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-1023"})
        with netguard.urlopen(req, timeout=10) as r:
            return r.status in (200, 206) and (r.headers.get("Content-Type") or "").startswith("image/")
    except Exception:
        return False


def post_deal(uid: str, token: str, text: str, card_url: str, product_img: str | None) -> tuple[str, str]:
    """
    상품 사진 + 딜 카드를 넘겨보는 이미지로 게시(주제 태그 포함).
    상품 사진을 쓸 수 없거나 캐러셀이 거절되면 카드 한 장으로 올린다. → (게시물 ID, 메모)
    """
    tag = topic_tag()
    if CAROUSEL and product_img and image_ok(product_img):
        try:
            return T.publish_post(uid, token, text, topic_tag=tag, images=[product_img, card_url]), \
                "사진+카드" + (f" · #{tag}" if tag else "")
        except T.ThreadsError as e:
            print("  [타임딜] 캐러셀 실패 → 카드 한 장으로:", e)
    return T.publish_post(uid, token, text, card_url, topic_tag=tag), "카드" + (f" · #{tag}" if tag else "")


def render_card(d: dict, seen_kst: dt.datetime, out: Path) -> None:
    esc = lambda s: html.escape(str(s or ""))
    jpd = country(d) == "JP"
    cur = "JPY" if jpd else "USD"
    if jpd:
        import jp
        rows = jp.card_rows(d, seen_kst)
        kicker = f"🇯🇵 일본직구 · {store_name(d)}"
    else:
        rows = card_money_rows(d) + [("확인 시각", f"{seen_kst:%m/%d %H:%M}")]
        kicker = f"오늘의 딜 · {store_name(d).upper()}"
    if d.get("kr_lowest_price"):
        rows.insert(1, ("국내 최저가", f"₩{int(d['kr_lowest_price']):,}"))
    h = TEMPLATE.read_text(encoding="utf-8")
    h = (h.replace("{{KICKER}}", esc(kicker))
          .replace("{{BRAND}}", esc(d.get("brand") or ""))
          .replace("{{NAME}}", esc((d.get("title_kr") or __import__("jp").title_kr(d.get("title") or "")) if jpd
                                   else (d.get("title") or "")))
          .replace("{{NOW}}", esc(money(d["price_current"], cur)))
          .replace("{{WAS}}", esc(money(d["price_list"], cur)) if d.get("price_list") else "")
          .replace("{{OFF}}", esc(f"{round(d['discount_pct'])}% OFF") if d.get("discount_pct") else "")
          .replace("{{ROWS}}", "".join(f'<div class="row"><span>{esc(a)}</span><b>{esc(b)}</b></div>' for a, b in rows)))
    tmp = out.with_suffix(".html")
    tmp.write_text(h, encoding="utf-8")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1080, "height": 1350})
        pg.goto(tmp.resolve().as_uri())
        pg.wait_for_timeout(500)
        pg.screenshot(path=str(out))
        b.close()
    tmp.unlink(missing_ok=True)


def publish_image(path: Path) -> str:
    """이미지를 커밋·푸시하고, 바로 열리는 raw 주소를 돌려준다(Pages 배포를 기다리지 않음)."""
    rel = path.relative_to(ROOT).as_posix()
    subprocess.run(["bash", str(ROOT / ".github/scripts/push_files.sh"),
                    f"타임딜 카드 {path.stem}", rel], cwd=ROOT, check=False)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    url = f"https://raw.githubusercontent.com/{REPO}/{sha}/{rel}"
    for _ in range(10):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=10) as r:
                if r.status == 200:
                    return url
        except Exception:
            pass
        time.sleep(3)
    raise RuntimeError(f"카드 이미지 주소가 열리지 않음: {url}")


def publish_images(paths: list[Path]) -> list[str]:
    """카드 여러 장을 한 번에 커밋·푸시하고 raw 주소들을 돌려준다(모아보기 글용)."""
    rels = [p.relative_to(ROOT).as_posix() for p in paths]
    subprocess.run(["bash", str(ROOT / ".github/scripts/push_files.sh"), f"모아보기 카드 {len(rels)}장", *rels],
                   cwd=ROOT, check=False)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    urls = [f"https://raw.githubusercontent.com/{REPO}/{sha}/{r}" for r in rels]
    for u in urls:
        for _ in range(10):
            try:
                with urllib.request.urlopen(urllib.request.Request(u, method="HEAD"), timeout=10) as r:
                    if r.status == 200:
                        break
            except Exception:
                pass
            time.sleep(3)
    return urls


def already_posted(url: str) -> bool:
    try:
        st = json.loads(TP.STATUS_JSON.read_text(encoding="utf-8"))
        return norm(url) in {norm(x.get("url", "")) for x in st.get("deals", [])
                             if x.get("result") == "게시 완료"}
    except Exception:
        return False


def record(url: str, result: str, detail: str, link: str = "", angle: str = "", opener: str = "",
           hook: str = "", country_: str = "", media_id: str = "") -> None:
    try:
        st = json.loads(TP.STATUS_JSON.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    st.setdefault("deals", []).insert(0, {"at": dt.datetime.now(KST).isoformat(timespec="seconds"),
                                          "url": url, "result": result, "detail": detail, "link": link,
                                          "angle": angle, "opener": opener, "hook": hook,
                                          "country": country_ or country(url=url),
                                          **({"media_id": media_id} if media_id else {})})
    st["deals"] = st["deals"][:50]
    TP.STATUS_JSON.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="확인 시각이 오래됐거나 이미 올린 딜이어도 게시")
    a = ap.parse_args()
    url = a.url.strip()

    d = find_deal(url)
    if not d:
        msg = "딜보드에 없는 상품이에요. 딜온도가 잡은 딜의 링크를 넣어주세요(가격을 확인할 수 없어 올리지 않았어요)."
        print("[타임딜]", msg); TP.tg(f"⚠️ 타임딜 게시 중단\n{msg}\n{url}"); record(url, "중단", msg)
        return 0
    seen = dt.datetime.fromisoformat(d.get("last_seen") or d.get("detected_at")).astimezone(KST)
    age_h = (dt.datetime.now(KST) - seen).total_seconds() / 3600
    if age_h > MAX_AGE_H and not a.force:
        msg = (f"마지막으로 확인된 지 {age_h:.1f}시간 지났어요(기준 {MAX_AGE_H:g}시간). 이미 품절됐을 수 있어 올리지 않았어요. "
               f"상품 페이지에서 확인 후 force 를 켜고 다시 실행하세요.")
        print("[타임딜]", msg); TP.tg(f"⚠️ 타임딜 게시 중단: {d.get('title')}\n{msg}"); record(url, "중단", msg)
        return 0
    if already_posted(url) and not a.force:
        msg = "이미 스레드에 올린 딜이에요."
        print("[타임딜]", msg); TP.tg(f"ℹ️ 타임딜: {d.get('title')}\n{msg}")
        return 0
    c = country(d)
    cap = day_max(c)
    if cap > 0 and posted_today(country_=c) >= cap and not a.force and not a.dry_run:
        msg = (f"오늘 {'일본' if c == 'JP' else '미국'} 딜 글 {cap}개를 이미 올려서 올리지 않았어요. "
               "꼭 올려야 하면 force 를 켜고 다시 실행하세요.")
        print("[타임딜]", msg); TP.tg(f"⏸ 타임딜: {d.get('title')}\n{msg}"); record(url, "중단", msg)
        return 0

    comp = compose_post(d, seen)
    text, reply = comp["text"], comp["reply"]
    print("본문 ─────────\n" + text + "\n첫 답글 ───────\n" + reply)
    CARD_DIR.mkdir(parents=True, exist_ok=True)
    card = CARD_DIR / (f"{seen:%Y%m%d}-" + hashlib.md5(norm(url).encode()).hexdigest()[:8] + ".png")
    render_card(d, seen, card)
    print("카드:", card)
    if a.dry_run:
        print("(--dry-run: 올리지 않았습니다)")
        return 0

    token = re.sub(r"\s", "", os.environ.get("THREADS_ACCESS_TOKEN") or "")
    uid = re.sub(r"\s", "", os.environ.get("THREADS_USER_ID") or "")
    try:
        img = publish_image(card)
        pid, how = post_deal(uid, token, text, img, product_image(d))
        link = T.permalink(pid, token)
        try:
            T.publish_post(uid, token, reply, reply_to=pid)
            note = f"{how} · 첫 답글 완료"
        except T.ThreadsError as e:
            note = f"{how} · 첫 답글 실패 ({e})"
    except Exception as e:
        msg = f"{type(e).__name__}: {str(e)[:250]}"
        print("[타임딜] 실패:", msg); TP.tg(f"❌ 타임딜 게시 실패: {d.get('title')}\n{msg}"); record(url, "실패", msg)
        return 1
    record(url, "게시 완료", note, link, media_id=pid, angle=comp.get("angle", ""), opener=opener(text),
           hook=comp.get("hook", ""), country_=c)
    TP.tg(f"✅ 타임딜 게시 완료: {d.get('brand','')} {d.get('title','')}\n{link}\n{note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

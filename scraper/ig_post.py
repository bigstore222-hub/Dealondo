"""
ig_post.py — 인스타그램 '오늘의 직구 판정' 캐러셀 자동 게시 (하루 1회)

구성: 표지 1장 + 딜 판정 카드 3~5장 + 마무리 1장 (모두 1080×1350 JPEG, 딜온도가 직접 만든 카드)
  - 상품 사진은 카드 안 작은 썸네일로만 쓴다. 인스타는 2026-04-30부터 남의 사진·캐러셀을 주로 올리는
    계정을 추천에서 뺀다(30일 단위 판정) → 사진을 그대로 올리지 않는다.
  - 본문 링크는 눌리지 않으므로 넣지 않는다. 프로필 링크·딜보드 안내도 넣지 않는다(사용자 지시).
  - 금지: 외부 커뮤니티 언급, "댓글/DM 주시면 알려드릴게요" 같은 후속 약속, 법 관련 단정 문구.

시간: 매일 한국시간 21:00~22:30 사이 1회 (tg_inbox.run_scheduled 가 2분마다 확인)
켜기: IG_POSTS=1 + IG_ACCESS_TOKEN + IG_USER_ID (하나라도 없으면 아무것도 안 함)
미리보기: python ig_post.py --preview  → threads/ig/preview/*.jpg (게시하지 않음)
"""
from __future__ import annotations
import argparse, datetime as dt, html, json, os, re, statistics, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = Path(__file__).with_name("ig_card.html")
OUT_DIR = ROOT / "threads" / "ig"
KST = dt.timezone(dt.timedelta(hours=9))
SLOT = (dt.time(21, 0), dt.time(22, 30))
N_DEALS = int(os.environ.get("IG_DEALS", "5"))
MIN_DEALS = 3
SEEN_HOURS = float(os.environ.get("IG_SEEN_HOURS", "24"))
REPEAT_DAYS = 7
TAGS = "#미국직구 #해외직구 #직구꿀팁 #직구추천 #딜온도"

FASHION = {"premium_fashion", "sports_outdoor", "watch_misc", "kids"}

# 직구족이 실제로 찾아 사는 브랜드(brands.py 의 canonical 이름). 사전에 있다는 것만으로는 부족하다 —
# Vince·AllSaints 처럼 할인율만 큰 컨템포러리가 5장을 채우면 "무명 브랜드만 모았다"는 말을 듣는다.
HOT_BRANDS = {
    "Nike", "Adidas", "New Balance", "Asics", "Puma", "Under Armour", "Hoka", "On Running", "Salomon",
    "Lululemon", "The North Face", "Patagonia", "Arc'teryx", "Columbia", "Canada Goose", "Moncler",
    "UGG", "Birkenstock", "Dr. Martens", "Converse", "Vans", "Crocs", "Timberland", "Levi's", "Carhartt",
    "Polo Ralph Lauren", "Lauren Ralph Lauren", "Calvin Klein", "Tommy Hilfiger",
    "Coach", "Michael Kors", "Kate Spade", "Tory Burch", "Longchamp", "Tumi",
    "Gucci", "Prada", "Burberry", "Balenciaga", "Saint Laurent", "Bottega Veneta", "Ferragamo",
    "Ray-Ban", "Oakley", "Seiko", "Casio", "Lego", "Yeti",
}
HOT_TECH = ("apple", "airpods", "sony", "bose", "dyson", "samsung", "nintendo", "logitech", "anker", "garmin")
DEAL_SITES = ("slickdeals.net", "dealnews.com", "dealsofamerica", "/search", "/sale")


def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def enabled() -> bool:
    return (os.environ.get("IG_POSTS", "0") == "1" and bool(os.environ.get("IG_ACCESS_TOKEN"))
            and bool(os.environ.get("IG_USER_ID")))


def ig_state(st: dict) -> dict:
    s = st.setdefault("ig", {})
    s.setdefault("days", {})       # "2026-12-01": {"result": "게시"|"건너뜀"|"실패", "id":…, "link":…, "urls":[…]}
    return s


def due(st: dict, now: dt.datetime | None = None) -> bool:
    now = now or now_kst()
    if not enabled() or not (SLOT[0] <= now.time() < SLOT[1]):
        return False
    day = ig_state(st)["days"].get(now.date().isoformat())
    return not day or day.get("result") == "실패" and day.get("tries", 0) < 2


def _recent_urls(st: dict, now: dt.datetime) -> set[str]:
    import threads_deal as TD
    out = set()
    for d, v in ig_state(st)["days"].items():
        try:
            if (now.date() - dt.date.fromisoformat(d)).days < REPEAT_DAYS:
                out |= {TD.norm(u) for u in v.get("urls", [])}
        except ValueError:
            pass
    return out


# ── 딜 고르기 ─────────────────────────────────────────────────────────────
def threads_views() -> list[tuple[str, int, str]]:
    """스레드 딜 글의 (글 앞부분, 조회수, 게시물 링크). 정보 글은 브랜드 인기와 무관해 뺀다."""
    import threads_metrics as TM
    return [(r.get("head") or r.get("first_line") or "", TM.views_of(r), link)
            for link, r in TM.load()["posts"].items() if r.get("kind") in ("딜", "기타")]


def brand_views(names: set[str], posts: list[tuple[str, int, str]]) -> float:
    """이 브랜드 글의 평균 조회수. 글이 적은 브랜드가 한 번 튄 걸로 1등이 되지 않게 전체 중간값 쪽으로 당긴다."""
    if not posts:
        return 0.0
    base = statistics.median(v for _, v, _ in posts)
    if any("랄프로렌" in x or "ralph lauren" in x.lower() for x in names):
        names = names | {"랄프로렌"}              # Lauren·Polo·Purple Label 은 글에 같은 이름값으로 읽힌다
    xs = [v for fl, v, _ in posts if any(x.lower() in fl.lower() for x in names)]
    return (sum(xs) + base * 3) / (len(xs) + 3)


def interest(d: dict, f: dict, posts: list, product_views: dict) -> float:
    """사람들이 관심 가질 정도: 스레드 실조회수(브랜드·그 상품) > 브랜드 등급 > 정가(물건 급) > 할인율."""
    names = {x for x in (d.get("brand"), f.get("brand")) if x}
    tier = {"premium": 25, "known": 10}.get(d.get("brand_tier"), 0)
    pop = min(brand_views(names, posts), 100)                          # 0~100 (실조회수를 가장 크게)
    own = min(product_views.get(f["url_key"], 0), 100) * 0.4          # 0~40
    value = min(f.get("was") or 0, 500) / 500 * 15                    # 0~15
    return pop + own + tier + value + (f["pct"] or 0) / 10


def is_hot(d: dict) -> bool:
    """직구족이 관심 가질 브랜드인가 (HOT_BRANDS, 테크는 이름 포함 여부)."""
    import brands
    name = d.get("brand") or ""
    if brands.lookup(name)[1] in HOT_BRANDS:
        return True
    t = f"{name} {d.get('title') or ''}".lower()
    return any(re.search(rf"(?<![a-z]){x}(?![a-z])", t) for x in HOT_TECH)


def _posted_drafts(st: dict) -> list[dict]:
    """텔레그램으로 보내 스레드에 올린 딜(딜보드에 없을 수 있다). 확인 시각 = 미리보기를 만든 때."""
    import brands
    out = []
    for v in st.get("drafts", {}).values():
        if v.get("status") == "posted" and v.get("deal"):
            d = dict(v["deal"], last_seen=v.get("seen"), threads_link=v.get("link"))
            d.setdefault("brand_tier", brands.tier(d.get("brand") or ""))
            out.append(d)
    return out


def pick(st: dict | None = None, n: int = N_DEALS, now: dt.datetime | None = None) -> list[tuple[dict, dict]]:
    """한국으로 들여올 만한 딜 n개 (알려진 브랜드·면세 가격대·40%↑·브랜드 중복 없음), 관심도(interest) 순."""
    import deal_writer as W
    import filter_engine as fe
    import threads_deal as TD
    now = now or now_kst()
    data = json.loads((ROOT / "deals.json").read_text(encoding="utf-8"))
    skip = _recent_urls(st or {}, now)
    posts = threads_views()
    by_link = {link: v for _, v, link in posts}
    drafts = _posted_drafts(st or {})
    product_views = {TD.norm(d.get("url") or ""): by_link.get(d.get("threads_link"), 0) for d in drafts}
    cands, urls = [], set()
    for d in data.get("deals", []) + drafts:       # 같은 상품이면 딜보드 값(더 최신·정확)이 먼저
        url = d.get("url") or ""
        try:
            seen = dt.datetime.fromisoformat(d.get("last_seen") or d.get("detected_at"))
        except Exception:
            continue
        p, pct = d.get("price_current"), d.get("discount_pct") or 0
        if (now - seen).total_seconds() > SEEN_HOURS * 3600 or not p or p < 15 or pct < 40:
            continue
        if d.get("brand_tier") not in ("premium", "known") or not d.get("passed_hard_filter", True):
            continue
        if any(x in url for x in DEAL_SITES) or not d.get("image"):
            continue
        if fe.TRAVEL_TITLE.search(d.get("title") or ""):   # 텔레그램 접수 딜은 하드필터를 안 거친다
            continue
        if TD.norm(url) in skip or TD.norm(url) in urls:
            continue
        f = W.facts(d, data.get("fx_usd_krw"))
        if not f["free"] or W.problems(f):
            continue
        f["url_key"] = TD.norm(url)
        urls.add(f["url_key"])
        cands.append((d, f))
    cands.sort(key=lambda x: (interest(x[0], x[1], posts, product_views), x[0].get("score") or 0), reverse=True)
    out, seen = [], set()
    # 인기 브랜드 딜을 먼저 n개까지 채우고, 모자라면 MIN_DEALS 까지만 그 밖의 딜로 메운다.
    for hot, limit in ((True, n), (False, MIN_DEALS)):
        for d, f in cands:
            if len(out) >= limit:
                break
            keys = {re.sub(r"[\s\-_.'&]", "", x.lower()) for x in (d.get("brand") or "", f.get("brand") or "") if x}
            if is_hot(d) != hot or keys & seen:        # 'AllSaints'·'All Saints'·'올세인츠' 를 같은 브랜드로
                continue
            seen |= keys
            out.append((d, f))
    return out


# ── 카드 ──────────────────────────────────────────────────────────────────
def esc(s) -> str:
    return html.escape(str(s or ""))


def won(v: float | None) -> str:
    import deal_writer as W
    return W.won(v) if v else ""


def usd(v: float | None) -> str:
    import deal_writer as W
    return W.usd(v) if v else ""


def kr_use(d: dict) -> str:
    cat = d.get("category") or ""
    if cat in FASHION:
        return "전압과 무관해요. 사이즈만 확인하세요."
    if cat == "electronics":
        return "미국판이라 국내 AS는 어려울 수 있어요."
    if cat == "home":
        return "전기 제품이면 전압(110V/220V)을 꼭 확인하세요."
    return "한국에서 쓰는 데 특별한 제약은 없어요."


def verdict(f: dict) -> tuple[str, str]:
    if f.get("kr_save") is not None and f["kr_save"] < 10:
        return "국내가와 비슷해요", "think"
    if (f.get("pct") or 0) >= 50 or (f.get("kr_save") or 0) >= 20 or f.get("record_low"):
        return "직구 추천", "go"
    return "고민해볼 만해요", "think"


def deal_body(d: dict, f: dict, i: int, n: int, now: dt.datetime) -> str:
    name_b = f["brand"] or (d.get("brand") or "")
    item = d.get("title_kr") or f["item"] or f["title"]
    if name_b and item.startswith(name_b):
        item = item[len(name_b):].strip()
    price = f"{usd(f['now'])}" + (f" <s>{usd(f['was'])}</s> · {f['pct']}% 할인" if f.get("was") else "")
    import shorts as S                      # 도착 총액 범위 표기는 쇼츠와 같은 것을 쓴다
    lo, hi = S.landed(d, f)
    sig = [("#F28C28", "관부가세", f"${f['limit']} 이하라 관부가세 없음 (미국발 기준)")]
    if f.get("kr") and f.get("kr_save") is not None:
        sig.append(("#2BD67B", "국내가", f"국내 최저가 {won(f['kr'])} → {'배송비 빼고 ' if lo else ''}약 {f['kr_save']}% 저렴"))
    elif f.get("record_low"):
        sig.append(("#2BD67B", "가격 기록", "딜온도가 기록한 가격 중 가장 낮아요"))
    sig.append(("#5AA0FF", "한국 사용", kr_use(d)))
    sig.append(("#C9CDD6", "판매처", f"{f['store']} (미국 쇼핑몰)"))
    rows = "".join(f'<div class="s"><i style="background:{c}"></i><div class="t">{esc(t)}</div>'
                   f'<div>{esc(v)}</div></div>' for c, t, v in sig)
    vt, vc = verdict(f)
    img = esc(d.get("image"))
    krw = f.get("krw_eff") or f.get("krw_now")
    if lo:
        rng = won(lo) + (f"~{S.won_plain(hi)}" if hi else "")
        basis = {"listing_weight": "상품 무게", "category_default": "분류 평균 무게", "platform": "판매처 배송비"}.get(d.get("cost_basis"))
        land = ('<div class="land"><div class="l">한국 도착 예상가 (배송비 포함)</div>'
                f'<div class="v" style="font-size:64px">{esc(rng)}</div>'
                f'<div class="l">원화 결제가 {esc(won(krw))}{f" · 배송비는 {basis} 기준" if basis else ""}</div></div>')
    else:
        land = (f'<div class="land"><div class="l">원화 결제가 (관부가세 없음)</div>'
                f'<div class="v">{esc(won(krw))}<small>+ 배대지 배송비 별도</small></div></div>')
    return (f'<div class="k">오늘의 직구 판정<span>{i}/{n} · {now:%m/%d}</span></div>'
            f'<div class="top"><div class="thumb" style="background-image:url(\'{img}\')"></div>'
            f'<div class="name"><div class="b">{esc(name_b)}</div><div class="i">{esc(item)}</div>'
            f'<div class="p">{price}</div></div></div>'
            f'{land}'
            f'<div class="sig">{rows}</div>'
            f'<div class="verdict {vc}">{esc(vt)}</div>'
            f'<div class="note">가격·재고는 수시로 바뀌어요. 환율 반영 추정치예요.</div>')


# 12/04 후킹 문형(100선) — 표지 큰 글씨·캡션 첫 줄. 날짜마다 돌려 쓴다. 숫자는 고른 딜 수(n)만 쓴다.
#   (표지 h1, 캡션 첫 줄) — 표지는 <br>·<em> 만 쓴다
COVER_HOOKS = [
    ("아는 사람만<br>몰래 쟁이는<br><em>미국 딜 {n}</em>", "아는 사람만 몰래 쟁이는 미국 직구 딜 {n}가지"),        # 아는 사람만 몰래 쟁이는 {상품}
    ("할인율만 보고<br>사지 마세요<br><em>진짜 살 딜 {n}</em>", "할인율만 보고 사지 마세요. 관부가세까지 따진 진짜 살 딜 {n}가지"),  # {조건}만 보고 {결정}하지 마세요
    ("빨리 알았으면<br>좋았을<br><em>직구 딜 {n}</em>", "빨리 알았으면 좋았을 미국 직구 딜 {n}가지"),               # 빨리 알았으면 좋았을 {물건}
    ("오늘 한국에서<br>사도 되는<br><em>미국 딜 {n}</em>", "오늘 한국에서 사도 되는 미국 딜 {n}가지"),
    ("국내가 주고 사면<br>손해 볼 수 있는<br><em>미국 딜 {n}</em>", "설마 아직도 국내가 다 주고 사세요? 오늘의 미국 딜 {n}가지"),  # 설마 아직도 {옛날 방법}?
]
END_QUESTIONS = ["몇 번이 가장 베스트인가요?", "이 중에 하나만 고른다면 몇 번이에요?", "나라면 몇 번? 댓글로 번호만 남겨 주세요."]


def cover_hook(now: dt.datetime, n: int) -> tuple[str, str]:
    h, c = COVER_HOOKS[now.toordinal() % len(COVER_HOOKS)]
    return h.format(n=n), c.format(n=n)


def cover_body(picks: list, now: dt.datetime) -> str:
    li = "".join(f'<div class="li"><b>{i}</b>{esc(f["brand"] or d.get("brand"))}'
                 f'<small>{f["pct"]}% 할인</small></div>' for i, (d, f) in enumerate(picks, 1))
    return (f'<div class="k">딜온도 · 오늘의 직구 판정<span>{now:%Y.%m.%d}</span></div>'
            f'<h1>{cover_hook(now, len(picks))[0]}</h1>'
            f'<div class="sub">관부가세 없는 가격대 · 40% 이상 할인 · 관심 많은 브랜드부터 골랐어요.</div>'
            f'<div class="list">{li}</div>')


def end_body() -> str:
    return ('<div class="k">딜온도</div>'
            '<h1>딜은 몇 시간 안에<br><em>끝날 수 있어요</em></h1>'
            '<div class="sub">가격·재고는 금방 바뀌니<br>결제 전에 한 번 더 확인하세요.</div>'
            '<div class="list">'
            '<div class="li"><b>1</b>$200 넘으면 관부가세가 붙어요</div>'
            '<div class="li"><b>2</b>같은 몰·같은 날 산 건 합쳐서 계산돼요</div>'
            '<div class="li"><b>3</b>사이즈·반품 규정은 결제 전에 확인</div></div>'
            '<div class="note">저장해두고 결제 전에 다시 보세요.</div>')


def render(bodies: list[str], out_dir: Path, stem: str) -> list[Path]:
    from playwright.sync_api import sync_playwright
    out_dir.mkdir(parents=True, exist_ok=True)
    tpl = TEMPLATE.read_text(encoding="utf-8")
    paths = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1080, "height": 1350})
        for i, body in enumerate(bodies, 1):
            tmp = out_dir / f"{stem}_{i:02d}.html"
            tmp.write_text(tpl.replace("{{BODY}}", body), encoding="utf-8")
            pg.goto(tmp.resolve().as_uri())
            try:
                pg.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            pg.wait_for_timeout(300)
            path = out_dir / f"{stem}_{i:02d}.jpg"
            pg.screenshot(path=str(path), type="jpeg", quality=90)   # 인스타 API 는 JPEG 만 받는다
            tmp.unlink(missing_ok=True)
            paths.append(path)
        b.close()
    return paths


def caption(picks: list, now: dt.datetime) -> str:
    L = [f"🇺🇸 {cover_hook(now, len(picks))[1]} ({now:%m/%d})", ""]
    for i, (d, f) in enumerate(picks, 1):
        L.append(f"{i}. {f['brand'] or d.get('brand')} {usd(f['now'])} ({f['pct']}% 할인) · 원화 {won(f.get('krw_eff') or f.get('krw_now'))}")
    L += ["", "전부 미국발 면세한도 안이라 관부가세가 없어요. 배대지 배송비만 더하면 돼요.",
          "가격·재고는 금방 바뀌니 결제 전에 한 번 더 확인하세요.",
          "저장해 두고, 필요한 분께 공유해 주세요.", "",
          END_QUESTIONS[now.toordinal() % len(END_QUESTIONS)], "", TAGS]
    return "\n".join(L)


MOTION = os.environ.get("IG_MOTION", "1") != "0"     # 캐러셀 첫 장을 6초 영상으로 (ig_motion.py)


def build(st: dict | None, now: dt.datetime, out_dir: Path, stem: str) -> tuple[list, list[Path], str] | None:
    picks = pick(st, N_DEALS, now)
    if len(picks) < MIN_DEALS:
        return None
    bodies = [cover_body(picks, now)] + [deal_body(d, f, i, len(picks), now) for i, (d, f) in enumerate(picks, 1)] \
        + [end_body()]
    return picks, render(bodies, out_dir, stem), caption(picks, now)


def cover_video(picks: list, now: dt.datetime, out_dir: Path, stem: str) -> Path | None:
    """움직이는 표지. 실패하면 None (정지 표지로 진행)."""
    if not MOTION:
        return None
    try:
        import ig_motion
        return ig_motion.render_cover_video(picks, now, out_dir / f"{stem}_00.mp4")
    except Exception as e:
        print("[인스타] 표지 영상 만들기 실패 — 정지 표지로:", repr(e)[:200])
        return None


# ── 게시 ──────────────────────────────────────────────────────────────────
def run(st: dict, send, dry: bool = False, now: dt.datetime | None = None) -> str | None:
    now = now or now_kst()
    if not due(st, now):
        return None
    import ig_api as IG
    import threads_deal as TD
    days = ig_state(st)["days"]
    key = now.date().isoformat()
    built = build(st, now, OUT_DIR / now.strftime("%Y%m"), f"ig{now:%Y%m%d}")
    if not built:
        days[key] = {"result": "건너뜀", "why": f"조건 맞는 딜 {MIN_DEALS}개 미만"}
        return "인스타: 오늘은 고를 딜이 부족해 건너뜀"
    picks, paths, cap = built
    vid = cover_video(picks, now, paths[0].parent, f"ig{now:%Y%m%d}")
    if dry:
        return f"인스타(시험): 카드 {len(paths)}장" + (" + 표지 영상" if vid else "") + f" 생성 — {paths[0].parent}"
    uid, tok = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    try:
        urls = TD.publish_images(([vid] if vid else []) + paths)
        cover = "정지 표지"
        mid = None
        if vid:
            try:
                mid = IG.post_carousel(uid, tok, [urls[0]] + urls[2:], cap)   # 영상 표지 + 딜 카드 + 마무리
                cover = "움직이는 표지"
            except IG.IGError as e:
                print("[인스타] 영상 표지 게시 실패 — 정지 표지로 다시:", e)
                cover = f"정지 표지(영상 실패: {str(e)[:80]})"
            urls = urls[1:]
        if not mid:
            mid = IG.post_carousel(uid, tok, urls, cap)
        link = IG.permalink(mid, tok)
        days[key] = {"result": "게시", "id": mid, "link": link, "at": now.isoformat(timespec="seconds"),
                     "urls": [d.get("url") for d, f in picks], "cover": cover.split("(")[0]}
        send(f"📸 인스타 캐러셀 게시 완료 ({len(picks)}개 딜 · {cover})\n{link}")
        return f"인스타: 게시 {mid} · {cover}"
    except Exception as e:
        prev = days.get(key, {})
        days[key] = {"result": "실패", "why": str(e)[:300], "tries": prev.get("tries", 0) + 1}
        send(f"⚠️ 인스타 게시 실패: {str(e)[:300]}")
        return f"인스타: 실패 {e!r}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true", help="지금 딜보드로 카드만 만들어 본다(게시 안 함)")
    ap.add_argument("--hours", type=float, help="딜 최근성 기준(시간), 미리보기용")
    a = ap.parse_args()
    if a.preview:
        global SEEN_HOURS
        if a.hours:
            SEEN_HOURS = a.hours
        now = now_kst()
        built = build({}, now, OUT_DIR / "preview", "preview")
        if not built:
            print("조건 맞는 딜이 부족해요.")
            return 1
        picks, paths, cap = built
        print("\n".join(str(p) for p in paths))
        print("\n--- 캡션 ---\n" + cap)
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())

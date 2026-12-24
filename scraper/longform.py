"""
longform.py — 관측 데이터 롱폼 초안: "<브랜드>, 직구로 언제 사야 싼가" (제안서 P3, 월 1~2편, 사람이 최종 편집).

radar.db 의 deal_obs(언제 어떤 가격으로 보였나)와 deal_log(브랜드·정가)로 브랜드의 달별 딜 수·할인율을 세고,
대본(script.md)·통계(stats.json)·16:9 장면(slides/*.png)·초안 영상(draft.mp4)을 만든다.

데이터 주의(12/10 '1858 관측' 사건 교훈)
  · deal_log.seen_count 는 과거분 채우기에서 부풀었으니 쓰지 않는다. 딜 수는 deal_obs 의 '그달 보인 서로 다른 딜' 로 센다.
  · 수집 범위가 달마다 달라(11월에 수집처가 크게 늘었다) 달별 건수끼리 비교하지 않는다. 비교는 할인율 중간값으로만.
  · 달별 딜이 5건 미만인 달은 말하지 않는다. 말할 수 있는 달이 3개 미만이거나 딜이 30건 미만이면 만들지 않는다.
  · 대본의 숫자는 stats 값에서만 나오고, 숫자 게이트(shorts.gate)를 다시 통과해야 한다. 사람이 고친 대본도 마찬가지.

사용
  python longform.py --db 경로/radar.db --list                         # 만들 수 있는 브랜드
  python longform.py --db 경로/radar.db --brand "Nike"                  # 초안 만들기
  python longform.py --db 경로/radar.db --brand "Nike" --script 고친.md  # 고친 대본으로 다시(숫자 검사 다시)
  python longform.py --db 경로/radar.db --topic winter --script 대본.md --deals ../deals.json   # 품목·제품 장면이 섞인 주제 영상
주제 영상은 사람이 쓴 대본이 먼저 있어야 하고, 결과는 대본이 있는 폴더에 쓴다. 장면 표시는 SCENES 설명을 본다.
NAS 의 최신 DB 는 data/backup/weekly/ 의 주간 사본을 PC 로 복사해 쓴다. GCP_TTS_KEY 가 있으면 나레이션을 넣는다.
열쇠가 GitHub 에만 있으면 longform_voice.yml 로 만든 voice.wav·voice.json 을 대본 폴더에 두고 다시 만든다(문장이 같을 때만 쓴다).
"""
from __future__ import annotations
import argparse, datetime as dt, html, json, math, os, re, shutil, sqlite3, statistics, tempfile
from pathlib import Path

import kr_names as K
import landed_cost as LC
import pricing
import shorts as S

TEMPLATE = Path(__file__).with_name("longform_card.html")
TOPIC_TEMPLATE = Path(__file__).with_name("longform_topic.html")
MIN_MONTH_N = 5
MIN_MONTHS = 3
MIN_COMPARE_N = 10          # '가장 깊은 달' 같은 비교 문장에 쓸 수 있는 달별 최소 딜 수(5건은 말할 수만 있는 기준)
MIN_DEALS = 30
TOP_N = 3


class NotEnoughData(Exception):
    pass


# ── 통계 ─────────────────────────────────────────────────────────────────────
def _pct(price, lst) -> float | None:
    return (1 - price / lst) * 100 if price and lst and lst > price > 0 else None


SEGMENTS = {"kids": "아동용", "adult": "아동용 제외"}


def _in_segment(title: str, url: str, segment: str | None) -> bool:
    """아동용은 제목·주소에 아동 표시가 있는 것만(kr_names.gender). 키워드가 없는 아동 제품은 '아동용 제외' 쪽에 섞인다."""
    if not segment:
        return True
    kid = K.gender(title or "", url or "") == "아동용"
    return kid if segment == "kids" else not kid


def brand_stats(con, brand: str, segment: str | None = None) -> dict:
    rows = con.execute("""SELECT o.deal_key, substr(o.at, 1, 7), o.price, l.price_list_max, l.title, l.brand, l.url
                          FROM deal_obs o JOIN deal_log l ON l.deal_key = o.deal_key
                          WHERE lower(l.brand) = lower(?) AND o.price > 0""", (brand,)).fetchall()
    rows = [r for r in rows if _in_segment(r[4], r[6], segment)]
    month_total = dict(con.execute("SELECT substr(at, 1, 7), COUNT(DISTINCT deal_key) FROM deal_obs GROUP BY 1"))
    best: dict[str, dict] = {}                     # 딜별 가장 큰 할인
    by_month: dict[str, dict[str, float]] = {}     # 달 → 딜 → 그달 가장 큰 할인
    for key, m, price, lst, title, b, _url in rows:
        p = _pct(price, lst)
        if p is None:
            continue
        by_month.setdefault(m, {})
        by_month[m][key] = max(p, by_month[m].get(key, 0))
        if p > best.get(key, {}).get("pct", -1):
            best[key] = {"pct": p, "price": price, "title": title, "m": m}
    months = []
    for m in sorted(by_month):
        v = list(by_month[m].values())
        months.append({"m": m, "n": len(v), "med": round(statistics.median(v)), "max": round(max(v)),
                       "share": round(len(v) / month_total.get(m, len(v)) * 100, 1)})
    spoken = [x for x in months if x["n"] >= MIN_MONTH_N]
    if len(best) < MIN_DEALS or len(spoken) < MIN_MONTHS:
        raise NotEnoughData(f"{brand}: 할인율을 아는 딜 {len(best)}건, 5건 넘는 달 {len(spoken)}개 "
                            f"(필요: 딜 {MIN_DEALS}건·달 {MIN_MONTHS}개)")
    allp = [x["pct"] for x in best.values()]
    top, seen = [], set()
    for t in sorted(best.values(), key=lambda x: -x["pct"]):     # 같은 품목(색·사이즈 변형 포함)은 한 번만
        k = K.item_kr(t["title"])
        if k and k not in seen:                                     # 한국어 품목명을 모르는 상품은 말하지 않는다
            seen.add(k)
            top.append(t)
        if len(top) == TOP_N:
            break
    name = rows[0][5] if rows else brand
    kr = K.brand_kr(name) or name
    return {"brand": name, "segment": segment or "",
            "brand_kr": f"{kr} {SEGMENTS[segment]}" if segment else kr, "months": months, "n": len(best),
            "med": round(statistics.median(allp)), "max": round(max(allp)),
            "top": [{"title": t["title"], "item": K.item_kr(t["title"]),
                     "pct": round(t["pct"]), "price": round(t["price"], 2), "m": t["m"]} for t in top]}


def eligible_brands(con, limit: int = 20, segment: str | None = None) -> list[tuple[str, int]]:
    rows = con.execute("""SELECT l.brand, COUNT(DISTINCT o.deal_key) FROM deal_obs o JOIN deal_log l ON l.deal_key = o.deal_key
                          WHERE COALESCE(l.brand, '') != '' AND l.price_list_max > 0
                          GROUP BY lower(l.brand) ORDER BY 2 DESC LIMIT ?""", (limit * 3,)).fetchall()
    out = []
    for b, _ in rows:
        try:
            out.append((b, brand_stats(con, b, segment)["n"]))
        except NotEnoughData:
            pass
    return out[:limit]


# ── 대본 ─────────────────────────────────────────────────────────────────────
def _mon(m: str) -> str:
    return f"{int(m[5:])}월"


def script(st: dict, now: dt.datetime | None = None) -> list[tuple[str | None, str]]:
    """[(강조할 달 또는 None, 문장)]"""
    sp = [x for x in st["months"] if x["n"] >= MIN_MONTH_N]
    b = st["brand_kr"]
    this_m = f"{(now or dt.datetime.now(S.KST)):%Y-%m}"
    out: list[tuple[str | None, str]] = [
        (None, f"{b} 직구, 언제 사야 쌀까요? 시장 전체 가격이 아니라, 딜온도가 {_mon(sp[0]['m'])}부터 {_mon(sp[-1]['m'])}까지 "
               f"수집처에서 본 딜 {st['n']}건만 살펴볼게요."),
        (None, f"전체 할인율 중간값은 {st['med']}%, 가장 컸던 할인은 {st['max']}%였어요."),
    ]
    for x in sp:
        if x["m"] == this_m:
            out.append((x["m"], f"{_mon(x['m'])}은 아직 한 달이 다 지나지 않았어요. 지금까지 본 딜 {x['n']}건, 할인율 중간값은 {x['med']}%예요."))
        else:
            out.append((x["m"], f"{_mon(x['m'])}에는 딜 {x['n']}건, 할인율 중간값은 {x['med']}%였어요."))
    cmp_ = [x for x in sp if x["n"] >= MIN_COMPARE_N]          # 깊은 달·얕은 달은 딜이 충분한 달끼리만 겨룬다
    if len(cmp_) >= 2:
        deep = max(cmp_, key=lambda x: (x["med"], x["n"]))
        shallow = min(cmp_, key=lambda x: (x["med"], -x["n"]))
        early = " 다만 이 달은 수집을 막 시작한 때라 본 딜이 적었어요." if deep["m"] == sp[0]["m"] else ""
        out.append((deep["m"], f"할인이 가장 깊었던 달은 {_mon(deep['m'])}, 중간값 {deep['med']}%예요.{early}"))
        if deep["med"] - shallow["med"] >= 5:
            out.append((shallow["m"], f"가장 얕았던 {_mon(shallow['m'])}보다 {deep['med'] - shallow['med']}%포인트 더 깊었어요."))
    for t in st["top"]:
        out.append((t["m"], f"{_mon(t['m'])}에 본 {S.W.josa(t['item'], '은/는')} {t['pct']}% 할인, {S.usd_spoken(t['price'])}였어요."))
    out.append((None, f"관측 기간이 {len(sp)}개월뿐이라 해마다 같다고 장담할 수는 없어요. 수집 범위가 달마다 달라서 딜 수보다 할인율을 봐 주세요."))
    out.append((None, "새 딜은 딜온도에서 매일 확인할 수 있어요."))
    return out


def allowed_numbers(st: dict) -> set[float]:
    ok: set[float] = {st["n"], st["med"], st["max"], len([x for x in st["months"] if x["n"] >= MIN_MONTH_N])}
    for x in st["months"]:
        ok.update({int(x["m"][5:]), x["n"], x["med"], x["max"]})
    sp = [x["med"] for x in st["months"] if x["n"] >= MIN_MONTH_N]
    ok.update(a - c for a in sp for c in sp if a > c)          # 달끼리 차이(%포인트)
    for t in st["top"]:
        ok.update({t["pct"], t["price"]})
        ok.update(S.numbers(t["title"]) + S.numbers(t["item"]))
    ok.update(S.numbers(st["brand"]) + S.numbers(st["brand_kr"]))
    return {round(float(v), 2) for v in ok}


def to_markdown(st: dict, lines: list[tuple[str | None, str]]) -> str:
    head = [f"# {st['brand_kr']} 롱폼 대본 초안",
            "<!-- 한 줄 = 한 장면. [m=YYYY-MM] 은 차트에서 강조할 달. 고친 뒤 --script 로 다시 만들면 숫자 검사를 다시 거친다. -->", ""]
    return "\n".join(head + [(f"[m={m}] " if m else "") + s for m, s in lines]) + "\n"


def from_markdown(text: str) -> list[tuple[str | None, str]]:
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith(("#", "<!--")):
            continue
        m = re.match(r"\[m=(\d{4}-\d{2})\]\s*(.+)", ln)
        out.append((m.group(1), m.group(2)) if m else (None, ln))
    return out


# ── 화면 ─────────────────────────────────────────────────────────────────────
def chart_svg(months: list[dict], hi: str | None, w: int = 1180, h: int = 560) -> str:
    n = len(months)
    slot = w / max(n, 1)
    bw = min(120, slot * 0.6)
    top, base = 60, h - 90
    parts = [f'<svg width="100%" height="100%" viewBox="0 0 {w} {h}" preserveAspectRatio="xMidYMid meet" '
             'xmlns="http://www.w3.org/2000/svg">',
             f'<line x1="0" y1="{base}" x2="{w}" y2="{base}" stroke="#333849" stroke-width="2"/>']
    for i, x in enumerate(months):
        cx = slot * i + slot / 2
        bh = (base - top) * x["med"] / 100
        on = x["m"] == hi
        faint = x["n"] < MIN_MONTH_N
        color = "#F28C28" if on else ("#2E3242" if faint else "#4A5068")
        parts += [f'<rect x="{cx - bw / 2:.1f}" y="{base - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="10" fill="{color}"/>',
                  f'<text x="{cx:.1f}" y="{base - bh - 16:.1f}" fill="{"#F4F1EC" if not faint else "#80869A"}" font-size="34" '
                  f'font-weight="900" text-anchor="middle">{x["med"]}%</text>',
                  f'<text x="{cx:.1f}" y="{base + 40}" fill="#F4F1EC" font-size="30" font-weight="700" text-anchor="middle">{_mon(x["m"])}</text>',
                  f'<text x="{cx:.1f}" y="{base + 76}" fill="#A7ABB8" font-size="26" text-anchor="middle">{x["n"]}건</text>']
    parts.append("</svg>")
    return "".join(parts)


def page(st: dict, caption: str, hi: str | None, step: int, total: int) -> str:
    sp = [x for x in st["months"] if x["n"] >= MIN_MONTH_N]
    fields = {"BRAND": st["brand_kr"], "PERIOD": f"{sp[0]['m'].replace('-', '.')} ~ {sp[-1]['m'].replace('-', '.')}",
              "N": f"{st['n']:,}건", "MED": f"{st['med']}%", "MAX": f"{st['max']}%", "CAPTION": caption}
    out = TEMPLATE.read_text(encoding="utf-8")
    for k, v in fields.items():
        out = out.replace("{{" + k + "}}", html.escape(str(v)))
    out = out.replace("{{CHART}}", chart_svg(st["months"], hi))
    return out.replace("{{STEP}}", "".join('<i class="on"></i>' if i <= step else "<i></i>" for i in range(total)))


def shoot(pages: list[str], outdir: Path) -> list[Path]:
    """HTML 장면들을 PNG 로 찍는다. 상품 사진이 안 뜨면 알린다(빈 칸으로 공개되지 않게)."""
    from playwright.sync_api import sync_playwright
    outdir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="longform_"))
    pngs = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1920, "height": 1080})
        for i, src_html in enumerate(pages):
            src = tmp / f"s{i}.html"
            src.write_text(src_html, encoding="utf-8")
            pg.goto(src.as_uri())
            pg.wait_for_timeout(150)
            if pg.evaluate("[...document.images].some(i => !i.naturalWidth)"):
                print(f"⚠ 상품 사진이 안 떠요: 장면 s{i:02d}")
            png = outdir / f"s{i:02d}.png"
            pg.screenshot(path=str(png))
            pngs.append(png)
        b.close()
    shutil.rmtree(tmp, ignore_errors=True)
    return pngs


def render_slides(st: dict, lines: list[tuple[str | None, str]], outdir: Path) -> list[Path]:
    return shoot([page(st, s, m, i, len(lines)) for i, (m, s) in enumerate(lines)], outdir)


# ── 주제 영상(품목 통계 + 제품 장면) ───────────────────────────────────────────
# 대본에서 [종류=값] 한 줄이 다음 표시까지의 화면을 정한다. 화면의 숫자는 전부 DB·딜보드·요금표에서 다시 계산한다.
SCENES = """
[period=2026-11..2026-12]      통계 기간(대본 맨 위에 한 번)
[compare=전체] [compare=부츠]    기준 매장과 나머지 판매처의 할인율 중간값(양쪽 MIN_COMPARE_N 건 이상)
[stat=패딩]                    품목 하나의 할인율 중간값(MIN_MONTH_N 건 이상)
[months=부츠:2026-11,2026-12]   기준 매장의 달별 비교(달마다 MIN_COMPARE_N 건 이상)
[price=딜id|이름] [product=딜id|이름]   딜보드 제품. price 는 도착가를 가린다
[tax=199,210] [ship=1,5]       의류 관부가세(달러) · 배대지 요금(파운드)
[items=부츠,패딩]               품목끼리 중간값 비교(품목마다 MIN_COMPARE_N 건 이상)
[sum=딜id|이름]                 상품값 + 배송비 + 세금 = 도착가. 문장마다 한 칸씩 열린다(면세 한도 이하 딜만)
[list=첫째|둘째]                글 목록
문장 끝의 ' ^부피 무게|반품 비용' 은 바로 앞 문장부터 화면 위에 띄울 강조어. 한 줄에 문장이 여럿이면 문장마다 장면을 나눈다.
"""
STORE = ("nordstromrack", "노드스트롬 랙")
TOPICS = {"winter": {
    # 겨울옷이 아닌 것(레인부츠·반려견 용품·마사지기 등)은 먼저 뺀다. 품목은 위에서부터 처음 맞는 하나.
    "skip": r"\b(rain|western|cowboy|sandals?|bootcut|jeans?|pets?|dogs?|printer|sleeveless|tank|blazer|sport coat|tee|t-shirt|"
            r"shorts?|swim|bra|crochet|open weave|socks?|raincoat|trench|blanket|throw|sheet|liner|steel|soccer|football|baseball|"
            r"golf|batting|tray|trunk|rack|ski boot|snowboard|bag|dryer|massager|compression|bluetooth|tights|leggings|dress|skirt|"
            r"shoe|cutout|sheer|one-shoulder|tactical|1000 mile shoes|traction)\b",
    "items": {
        "패딩": r"\b(puffer|parka|down (jacket|coat|hood\w*|vest|parka)|thermoball|nuptse)\b",
        "부츠": r"\b(boots?|booties?)\b",
        "슬리퍼": r"\bslippers?\b",
        "장갑·비니·목도리": r"\b(beanie|gloves?|mittens?|scarf)\b",
        "니트": r"\b(sweater|cardigan)\b",
        "울 코트": r"\b(wool|cashmere)\b.*\b(coat|jacket)\b|\bovercoat\b",
        "플리스": r"\b(fleece|sherpa)\b",
    }}}


def topic_deals(con, topic: str) -> list[dict]:
    """통과 딜을 품목별로 나눈다. 같은 매장의 같은 상품명은 한 건. months: 달 → 그달 가장 큰 할인율."""
    t = TOPICS[topic]
    out: dict[tuple, dict] = {}
    for m, price, lst, title, brand, url, src in con.execute(
            """SELECT substr(o.at, 1, 7), o.price, l.price_list_max, l.title, l.brand, l.url, l.source
               FROM deal_obs o JOIN deal_log l ON l.deal_key = o.deal_key WHERE o.price > 0 AND l.hard_pass = 1"""):
        p, title = _pct(price, lst), title or ""
        if p is None or re.search(t["skip"], title, re.I):
            continue
        item = next((k for k, rx in t["items"].items() if re.search(rx, title, re.I)), None)
        if not item:
            continue
        store = STORE[0] in f"{src or ''} {url or ''}".lower()
        key = (store, (brand or "").lower(), re.sub(r"\W+", " ", title.lower()).strip())
        months = out.setdefault(key, {"item": item, "store": store, "months": {}})["months"]
        months[m] = max(p, months.get(m, 0))
    return list(out.values())


def _group(deals: list[dict], months: list[str], need: int, what: str) -> dict:
    v = [max(d["months"][m] for m in months if m in d["months"]) for d in deals if any(m in d["months"] for m in months)]
    if len(v) < need:
        raise NotEnoughData(f"{what}: 딜 {len(v)}건 (필요: {need}건)")
    return {"n": len(v), "med": round(statistics.median(v))}


def parse_topic(text: str) -> tuple[list[str], list[tuple[str, tuple[str, str], str, list[str]]]]:
    """(통계 기간의 달들, [(소제목, (종류, 값), 문장, 강조어)])"""
    months, out, chapter, scene = [], [], "", None
    for ln in map(str.strip, text.splitlines()):
        if not ln or ln.startswith("<!--"):
            continue
        if ln.startswith("#"):
            chapter = re.sub(r"^#+\s*(\d+\.\s*)?", "", ln)
        elif m := re.fullmatch(r"\[(\w+)=(.+)\]", ln):
            if m[1] == "period":
                a, b = (dt.date.fromisoformat(x + "-01") for x in m[2].split(".."))
                months = [f"{i // 12}-{i % 12 + 1:02d}" for i in range(a.year * 12 + a.month - 1, b.year * 12 + b.month)]
            else:
                scene = (m[1], m[2])
        elif scene is None:
            raise ValueError(f"장면 표시 없이 시작한 문장: {ln[:30]}")
        else:
            text_, _, chips = ln.partition(" ^")
            *head, last = re.split(r"(?<=[.?!])\s+", text_.strip())
            out += [(chapter, scene, x, []) for x in head] + [(chapter, scene, last, chips.split("|") if chips else [])]
    if not months or not out:
        raise ValueError("대본에 [period=…] 또는 문장이 없어요")
    return months, out


def scene_facts(kind: str, arg: str, deals: list[dict], months: list[str], board: dict) -> dict:
    """장면 하나의 화면 값과, 그 장면에서 말해도 되는 숫자(nums)."""
    fx = board["fx_usd_krw"]
    if kind == "items":
        cells = [(i, _group([d for d in deals if d["item"] == i], months, MIN_COMPARE_N, i)) for i in arg.split(",")]
        return {"kind": kind, "cells": cells, "nums": {v for _, g in cells for v in g.values()}}
    if kind in ("compare", "stat", "months"):
        item, _, ms = arg.partition(":")
        if item != "전체" and item not in {i for t in TOPICS.values() for i in t["items"]}:
            raise ValueError(f"모르는 품목: {item}")
        own = [d for d in deals if item in ("전체", d["item"])]
        if kind == "months":
            cells = [(_mon(m), _group([d for d in own if d["store"]], [m], MIN_COMPARE_N, f"{item} {m}")) for m in ms.split(",")]
        else:
            cells = [(item, _group(own, months, MIN_MONTH_N, item))]
            if kind == "compare":
                cells += [(name, _group([d for d in own if d["store"] == st], months, MIN_COMPARE_N, f"{item} {name}"))
                          for name, st in ((STORE[1], True), ("나머지 판매처", False))]
        nums = {v for _, g in cells for v in g.values()} | {int(m[5:]) for m in months + (ms.split(",") if ms else [])}
        meds = [g["med"] for _, g in cells]
        nums |= {a - b for a in meds for b in meds if a > b} | {meds[0] // 10 * 10}
        return {"kind": kind, "item": item, "cells": cells, "nums": nums}
    if kind in ("price", "product", "sum"):
        did, _, name = arg.partition("|")
        d = next((x for x in board["deals"] if x.get("id") == did), None)
        if not d:
            raise ValueError(f"딜보드에 없는 딜(끝났을 수 있어요): {arg}")
        lo, hi, was = d.get("total_krw_min"), d.get("total_krw_max"), d.get("price_list")
        if not (name and lo and hi and was and d["price_current"] < was):
            raise ValueError(f"이름·정가·도착가가 있어야 해요: {arg}")
        pct = round(_pct(d["price_current"], was))
        nums = {d["price_current"], was, pct, S.won_value(lo), S.won_value(hi)}
        nums.update(S.numbers(d.get("title") or "") + S.numbers(d.get("stock_signal") or ""))
        goods = d["price_current"] * fx
        if kind == "sum":
            if d.get("duty_free_status") != "under":
                raise ValueError(f"sum 은 면세 한도 이하 딜만 돼요: {arg}")
            nums |= {S.won_value(goods), S.won_value(lo - goods), 0}
        return {"kind": kind, "name": name, "goods": goods, "ship": lo - goods, "now": d["price_current"], "was": was, "pct": pct, "lo": lo, "hi": hi,
                "image": d.get("image") or "", "url": d.get("url"), "checked": (d.get("checked_at") or "")[:10], "nums": nums}
    if kind == "tax":
        limit, duty = pricing.DUTY_FREE_USD["US"], pricing.DUTY_RATES["premium_fashion"]
        rows = [(float(x), 0.0 if float(x) <= limit else float(x) * ((1 + duty) * (1 + pricing.VAT_RATE) - 1) * fx) for x in arg.split(",")]
        nums = {limit, 0, round(duty * 100), round(pricing.VAT_RATE * 100)}
        for usd, tax in rows:
            nums |= {usd, S.won_value(tax), tax // 10000 * 10000}
        nums |= {a[0] - b[0] for a in rows for b in rows if a[0] > b[0]}
        return {"kind": kind, "rows": rows, "limit": limit, "nums": nums}
    if kind == "ship":
        table = LC.load_rate_table(str(LC.RATE_TABLE_PATH))
        rows = [(float(x), round(LC.malltail_fee_usd(float(x), table), 2)) for x in arg.split(",")]
        nums = {v for r in rows for v in r} | {round(fee / lb, 2) for lb, fee in rows} | {pricing.DUTY_FREE_USD["US"]}
        for a in rows:
            for b in rows:
                if a[0] > b[0]:
                    nums |= {a[0] / b[0], math.ceil(a[1] / b[1])}      # '무게는 5배, 요금은 2배가 안 된다'
        return {"kind": kind, "rows": rows, "date": table.get("effective_date") or "", "nums": nums}
    if kind == "list":
        return {"kind": kind, "items": arg.split("|"), "nums": set()}
    raise ValueError(f"모르는 장면 종류: {kind}")


def topic_gate(lines: list, facts: dict, base: set) -> list[str]:
    """문장·소제목·화면 이름의 숫자를 그 장면의 값(+전체 통계)하고만 대조한다. 다른 제품의 가격이 섞이면 걸린다."""
    bad = []
    for chapter, scene, s, chips in lines:
        f = facts[scene]
        ok = {round(float(v), 2) for v in f["nums"] | base}
        if nums := S.gate([s, chapter, f.get("name", ""), *f.get("items", []), *chips], ok):
            bad.append(f"{nums} ← {s[:40]}")
    return bad


def scene_body(f: dict, pos: int = 0) -> tuple[str, str]:
    """(본문 HTML, 아래 출처 줄). pos 는 같은 장면 안에서 몇 번째 문장인지."""
    e = lambda x: html.escape(str(x))
    box = lambda l, v, s, w=None, hi=False: (f'<div class="box{" hi" if hi else ""}"><div class="l">{e(l)}</div><div class="v">{e(v)}</div>'
                                             + (f'<div class="bar"><i style="width:{w}%"></i></div>' if w is not None else "")
                                             + f'<div class="s">{e(s)}</div></div>')
    k = f["kind"]
    if k in ("compare", "stat", "months"):
        cells = f["cells"][1:] if k == "compare" else f["cells"]
        label = {"compare": "", "stat": " 할인율 중간값", "months": f" {STORE[1]} {f['item']}"}[k]
        return ("".join(box(n + label, f"{g['med']}%", f"딜 {g['n']}건의 할인율 중간값", g["med"], k == "compare" and i == 0)
                        for i, (n, g) in enumerate(cells)), "딜온도가 수집한 미국 쇼핑몰 딜 기준 · 판매처 표시 정가 대비")
    if k == "items":
        return ('<div class="box rows">' + "".join(
            f'<div><b>{e(n)}</b><div class="bar"><i style="width:{g["med"]}%"></i></div><b class="o">{g["med"]}%</b><span>{g["n"]}건</span></div>'
            for n, g in f["cells"]) + "</div>", "품목별 할인율 중간값 · 딜온도가 수집한 미국 쇼핑몰 딜 기준")
    if k == "sum":
        rows = [("상품값", f"${f['now']:,.2f} · {S.won_plain(f['goods'])}"), ("+ 배송비", S.won_plain(f["ship"])), ("+ 세금", "0원"),
                ("= 도착가", f"약 {S.won_plain(f['lo'])}부터")]
        return (f'<div class="img"><img src="{e(S.quote(f["image"], safe=":/?&=%#,+;@~"))}"></div><div class="box rows"><div class="name">{e(f["name"])}</div>'
                + "".join(f'<div class="{"" if i <= pos else "off"}{" o" if i == 3 else ""}"><b>{e(a)}</b><b>{e(b)}</b></div>'
                          for i, (a, b) in enumerate(rows)) + "</div>",
                f"{f['checked']} 확인 · 가장 가벼운 무게로 본 추정치")
    if k in ("price", "product"):
        land = "한국 도착가는?" if k == "price" else f"도착가 약 {S.won_plain(f['lo']).removesuffix(' 원')} ~ {S.won_plain(f['hi'])}"
        return (f'<div class="img"><img src="{e(S.quote(f["image"], safe=":/?&=%#,+;@~"))}"></div><div class="box"><div class="name">{e(f["name"])}</div>'
                f'<div class="price">${f["now"]:,.2f}<s>${f["was"]:,.2f}</s></div><div class="l o">{f["pct"]}% 할인</div>'
                f'<div class="land" style="margin-top:28px">{e(land)}</div></div>',
                f"{f['checked']} 확인 · 도착가는 배대지 운임을 더한 추정치 · 가격과 재고는 바뀔 수 있어요")
    if k == "tax":
        return ("".join(box(f"옷 {u:g}달러어치", S.won_plain(t) if t else "0원", "관세 + 부가세", hi=t > 0) for u, t in f["rows"]),
                f"미국발 의류 근사치 · {f['limit']:g}달러 초과 시 전체 금액에 과세")
    if k == "ship":
        return ("".join(box(f"{lb:g}파운드", f"${fee:.2f}", "배대지 한국 배송 요금") for lb, fee in f["rows"]),
                f"몰테일 미국 일반회원 항공 요금 + 부가요금 · {f['date']} 확인")
    return ('<div class="box list">' + "".join(f"<div><b>{i}</b>{e(x)}</div>" for i, x in enumerate(f["items"], 1)) + "</div>", "")


def topic_page(chapter: str, f: dict, caption: str, step: int, total: int, pos: int = 0, chips: tuple | list = ()) -> str:
    body, note = scene_body(f, pos)
    fields = {"CHAPTER": html.escape(chapter), "BODY": body, "CHIPS": "".join(f"<span>{html.escape(c)}</span>" for c in chips[-3:]), "NOTE": html.escape(note),
              "PROG": f"{(step + 1) / total * 100:.1f}", "CAPTION": html.escape(caption)}
    return re.sub(r"\{\{(\w+)\}\}", lambda m: fields[m[1]], TOPIC_TEMPLATE.read_text(encoding="utf-8"))


def build_topic(con, topic: str, script_path: Path, board: dict) -> Path:
    months, lines = parse_topic(script_path.read_text(encoding="utf-8"))
    deals = topic_deals(con, topic)
    facts = {sc: scene_facts(*sc, deals, months, board) for _, sc, *_ in lines}
    base = scene_facts("compare", "전체", deals, months, board)["nums"]
    if bad := topic_gate(lines, facts, base):
        raise ValueError("숫자 게이트: 장면의 값과 다른 숫자\n  " + "\n  ".join(bad))
    out = script_path.resolve().parent
    (out / "stats.json").write_text(json.dumps(
        {"topic": topic, "months": months, "board_at": board.get("generated_at"), "fx": board["fx_usd_krw"],
         "scenes": {f"{k}={v}": {**f, "nums": sorted(f["nums"])} for (k, v), f in facts.items()}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.rmtree(out / "slides", ignore_errors=True)          # 문장이 줄면 옛 장면이 남는다
    pages, pos, shown = [], 0, []
    for i, (c, sc, s, chips) in enumerate(lines):
        same = i > 0 and lines[i - 1][1] == sc
        pos, shown = (pos + 1, shown + chips) if same else (0, chips)      # 강조어는 화면이 바뀔 때까지 쌓인다
        pages.append(topic_page(c, facts[sc], s, i, len(lines), pos, shown))
    finish(out, [x[2] for x in lines], shoot(pages, out / "slides"))
    return out


# ── 실행 ─────────────────────────────────────────────────────────────────────
def voice(sents: list[str], out: Path) -> dict:
    """문장마다 음성을 만들어 voice.wav 로 잇고, 받아쓰기와 대조한다. voice.json 의 문장이 그대로면 finish 가 다시 쓴다."""
    out.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="longform_tts_"))
    parts = [tmp / f"t{i}.wav" for i in range(len(sents))]
    for s, p in zip(sents, parts):
        S.tts(s, p)
    durs = S.join_wavs(parts, out / "voice.wav")
    shutil.rmtree(tmp, ignore_errors=True)
    heard = S.transcribe(out / "voice.wav")
    v = {"sents": sents, "durs": durs, "missing": S.missing_in_transcript(sents, heard), "transcript": heard}
    (out / "voice.json").write_text(json.dumps(v, ensure_ascii=False, indent=2), encoding="utf-8")
    return v


def finish(out: Path, sents: list[str], pngs: list[Path]) -> None:
    """음성(이미 만든 것 → 열쇠로 새로 → 없으면 무음)과 장면을 합친다. 브랜드 영상과 주제 영상이 같이 쓴다."""
    made = out / "voice.json"
    v = json.loads(made.read_text(encoding="utf-8")) if made.exists() and (out / "voice.wav").exists() else {}
    if v.get("sents") != sents:                  # 대본을 고쳤으면 옛 음성을 붙이지 않는다
        v = voice(sents, out) if os.environ.get("GCP_TTS_KEY") else {}
    if v:
        if v["missing"]:
            print(f"⚠ 받아쓰기 대조: 음성에서 안 들린 숫자 {v['missing'][:8]} — 편집 때 그 장면을 확인하세요")
        S.assemble(pngs, v["durs"], out / "voice.wav", out / "draft.mp4")
    else:
        print("GCP_TTS_KEY 도, 이 대본으로 만든 voice.wav 도 없음 — 무음 초안(장면 길이는 글자 수로 추정)")
        S.assemble(pngs, [max(3.0, len(s) / 7) for s in sents], None, out / "draft.mp4")


def build(con, brand: str, out_root: Path, script_path: str | None = None, now: dt.datetime | None = None,
          segment: str | None = None) -> Path:
    now = now or dt.datetime.now(S.KST)
    st = brand_stats(con, brand, segment)
    lines = from_markdown(Path(script_path).read_text(encoding="utf-8")) if script_path else script(st, now)
    bad = S.gate([s for _, s in lines], allowed_numbers(st))
    if bad:
        raise ValueError(f"숫자 게이트: 통계에 없는 숫자 {bad[:8]} — 대본을 고쳐 주세요")
    slug = re.sub(r"[^0-9A-Za-z]+", "-", st["brand"]).strip("-").lower() or "brand"
    out = out_root / f"{slug}{'-' + segment if segment else ''}_{now:%Y%m%d}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "stats.json").write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    if not script_path:
        (out / "script.md").write_text(to_markdown(st, lines), encoding="utf-8")
    pngs = render_slides(st, lines, out / "slides")
    finish(out, [s for _, s in lines], pngs)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db")
    ap.add_argument("--brand")
    ap.add_argument("--script")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--segment", choices=sorted(SEGMENTS), help="kids=아동용만, adult=아동용 제외")
    ap.add_argument("--topic", choices=sorted(TOPICS), help="주제 영상(--script 필수)")
    ap.add_argument("--deals", default=str(Path(__file__).parent.parent / "deals.json"), help="주제 영상의 제품 장면에 쓸 딜보드")
    ap.add_argument("--voice", action="store_true", help="주제 대본의 음성만 만들어 --out 에 둔다(longform_voice.yml)")
    ap.add_argument("--out", default="../out/longform")
    a = ap.parse_args()
    if a.topic and not a.script:
        ap.error("--topic 에는 --script 가 필요해요")
    if a.voice:
        if not a.script:
            ap.error("--voice 에는 --script 가 필요해요")
        v = voice([x[2] for x in parse_topic(Path(a.script).read_text(encoding="utf-8"))[1]], Path(a.out))
        print(f"음성 {sum(v['durs']):.0f}초 · 안 들린 숫자 {v['missing']}")
        return 0
    if not a.db:
        ap.error("--db 가 필요해요")
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    if a.list or not (a.brand or a.topic):
        for b, n in eligible_brands(con, segment=a.segment):
            print(f"{b}\t딜 {n}건")
        return 0
    try:
        if a.topic:
            board = json.loads(Path(a.deals).read_text(encoding="utf-8"))
            age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(board["generated_at"])
            if age > dt.timedelta(hours=24):
                print(f"⚠ 딜보드가 {age.days}일 {age.seconds // 3600}시간 전 것이에요 — 새로 받아서 다시 만드세요")
            out = build_topic(con, a.topic, Path(a.script), board)
        else:
            out = build(con, a.brand, Path(a.out), a.script, segment=a.segment)
    except (NotEnoughData, ValueError) as e:
        print(f"만들지 않았어요 — {e}")
        return 1
    print(f"초안: {out}\n  script.md(고칠 대본) · stats.json · slides/ · draft.mp4")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

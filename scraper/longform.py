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
NAS 의 최신 DB 는 data/backup/weekly/ 의 주간 사본을 PC 로 복사해 쓴다. GCP_TTS_KEY 가 있으면 나레이션을 넣는다.
"""
from __future__ import annotations
import argparse, datetime as dt, html, json, re, shutil, sqlite3, statistics, tempfile
from pathlib import Path

import kr_names as K
import shorts as S

TEMPLATE = Path(__file__).with_name("longform_card.html")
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


def render_slides(st: dict, lines: list[tuple[str | None, str]], outdir: Path) -> list[Path]:
    from playwright.sync_api import sync_playwright
    outdir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="longform_"))
    pngs = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1920, "height": 1080})
        for i, (m, s) in enumerate(lines):
            src = tmp / f"s{i}.html"
            src.write_text(page(st, s, m, i, len(lines)), encoding="utf-8")
            pg.goto(src.as_uri())
            pg.wait_for_timeout(150)
            png = outdir / f"s{i:02d}.png"
            pg.screenshot(path=str(png))
            pngs.append(png)
        b.close()
    shutil.rmtree(tmp, ignore_errors=True)
    return pngs


# ── 실행 ─────────────────────────────────────────────────────────────────────
def build(con, brand: str, out_root: Path, script_path: str | None = None, now: dt.datetime | None = None,
          segment: str | None = None) -> Path:
    import os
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
    sents = [s for _, s in lines]
    wav = None
    if os.environ.get("GCP_TTS_KEY"):
        tmp = Path(tempfile.mkdtemp(prefix="longform_tts_"))
        parts = []
        for i, s in enumerate(sents):
            parts.append(tmp / f"t{i}.wav")
            S.tts(s, parts[-1])
        wav = out / "voice.wav"
        durs = S.join_wavs(parts, wav)
        miss = S.missing_in_transcript(sents, S.transcribe(wav))
        if miss:
            print(f"⚠ 받아쓰기 대조: 음성에서 안 들린 숫자 {miss[:8]} — 편집 때 그 장면을 확인하세요")
    else:
        durs = [max(3.0, len(s) / 7) for s in sents]
        print("GCP_TTS_KEY 없음 — 무음 초안(장면 길이는 글자 수로 추정)")
    S.assemble(pngs, durs, wav, out / "draft.mp4")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--brand")
    ap.add_argument("--script")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--segment", choices=sorted(SEGMENTS), help="kids=아동용만, adult=아동용 제외")
    ap.add_argument("--out", default="../out/longform")
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    if a.list or not a.brand:
        for b, n in eligible_brands(con, segment=a.segment):
            print(f"{b}\t딜 {n}건")
        return 0
    try:
        out = build(con, a.brand, Path(a.out), a.script, segment=a.segment)
    except (NotEnoughData, ValueError) as e:
        print(f"만들지 않았어요 — {e}")
        return 1
    print(f"초안: {out}\n  script.md(고칠 대본) · stats.json · slides/ · draft.mp4")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

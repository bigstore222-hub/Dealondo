"""
Python 엔진 ↔ JS(curation.mjs) 패리티 테스트.
두 엔진이 config/curation_rules.json 하나를 읽으므로, 같은 입력에서 아래 항목은 100% 같아야 한다:
  브랜드 등급, 테크 브랜드, 카테고리 추정, 할인 깊이 점수, 제외 카테고리·제목(H6/H9).
같을 필요 없는 것(JS 는 1차 거름, Python 은 하드필터+점수): 최종 통과 여부·미국 전압 제외 — 차이만 출력한다.
실행: python tests/test_curation_parity.py   (node 와 dealondo-ops 가 없으면 건너뜀)
"""
import glob
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scraper"))
import brands  # noqa: E402
import filter_engine as fe  # noqa: E402

OPS = os.environ.get("DEALONDO_OPS", os.path.join(os.path.dirname(ROOT), "dealondo-ops"))
CURATION = os.path.join(OPS, "scripts", "ego", "curation.mjs")

EDGE = [  # 리뷰에서 지적된 오탐 + 경계 사례
    ("ELEGOO Neptune 4 3D Printer", "", "slickdeals", "3D Printers", 199, 50),
    ("LEGO Star Wars Set", "", "slickdeals", "Toys", 40, 30),
    ("Majestic Sweater Women's", "", "slickdeals", "", 30, 60),
    ("Maje Paris Dress", "", "nordstromrack.com", "", 120, 60),
    ("Jump Starter 2000A Gas & Diesel", "", "slickdeals", "", 60, 40),
    ("Sony WH-1000XM5 Headphones", "", "slickdeals", "Headphones", 248, 38),
    ("Nike Air Max 90 Men's Shoes", "Nike", "slickdeals", "Shoes", 70, 50),
    ("Dyson V8 Vacuum", "", "slickdeals", "Vacuums", 250, 40),
    ("Amazon Gift Card $50", "", "slickdeals", "Gift Cards", 45, 10),
    ("Hair Dryer 1800W", "", "dealnews", "Hair Dryers", 30, 50),
]


def corpus():
    seen, out = set(), []
    for t, b, s, sc, p, c in EDGE:
        seen.add(t)
        out.append({"title": t, "brand": b, "source": s, "sd_cat": sc, "price": p, "cut": c})
    files = glob.glob(os.path.join(OPS, "data", "scored", "*.json")) + [os.path.join(ROOT, "deals.json")]
    for fp in files:
        try:
            d = json.load(open(fp, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = d if isinstance(d, list) else d.get("items") or d.get("deals") or []
        for it in items:
            t = it.get("title")
            if not t or t in seen:
                continue
            seen.add(t)
            cut = it.get("cut", it.get("discount_pct"))
            out.append({"title": t, "brand": it.get("brand") or "", "source": it.get("source") or "slickdeals",
                        "sd_cat": "", "price": it.get("price", it.get("price_current")),
                        "cut": cut if isinstance(cut, (int, float)) else None})
    return out


def py_side(c):
    d = fe.Deal(source=c["source"], source_tier="T1", url="", title=c["title"], brand=c["brand"],
                price_current=c["price"], signals={"sd_cat": c["sd_cat"]})
    cat = fe.infer_category(d)[0]
    agg = any(c["source"].lower().startswith(a) for a in fe.AGGREGATOR_SOURCES)
    return {
        "brand": brands.lookup(c["title"])[0],
        "tech": brands.tech_brand(c["title"]),
        "category": cat,
        "depth": fe.score_discount_depth(c["cut"], cat),
        "excluded_h6": agg and bool((c["sd_cat"] and fe.EXCLUDED_SD_CAT.search(c["sd_cat"])) or fe.EXCLUDED_TITLE.search(c["title"])),
        "excluded_volt": fe.us_voltage(d) == "high",
    }


def main():
    if not os.path.exists(CURATION):
        print(f"SKIP: {CURATION} 없음")
        return 0
    cases = corpus()
    r = subprocess.run(["node", os.path.join(ROOT, "tests", "parity_js.mjs"), CURATION],
                       input=json.dumps(cases), capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        print("JS 실행 실패:\n", r.stderr)
        return 2
    js = json.loads(r.stdout)
    strict = ("brand", "tech", "category", "depth", "excluded_h6")
    bad = {k: [] for k in strict}
    info = 0
    for c, j in zip(cases, js):
        p = py_side(c)
        for k in strict:
            if p[k] != j[k]:
                bad[k].append((c["title"][:60], p[k], j[k]))
        info += p["excluded_volt"] != j["excluded_volt"]
    print(f"케이스 {len(cases)}건")
    for k in strict:
        print(f"  {k:12s} 불일치 {len(bad[k])}건")
        for row in bad[k][:8]:
            print("     ", row)
    print(f"  (참고) 미국 전압 제외 판정 차이 {info}건 — JS 는 슬릭딜 카테고리만 보고 Python 은 제목도 본다(구조 차이)")
    return 1 if any(bad.values()) else 0


def test_parity():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())

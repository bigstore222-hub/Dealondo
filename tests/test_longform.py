"""P3: 데이터 롱폼 초안(scraper/longform.py) — 통계·데이터 부족 거부·숫자 게이트. 메모리 DB, 브라우저 없이."""
import os, sqlite3, sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import deal_log, longform as L  # noqa: E402


def db(months=("2026-07", "2026-08", "2026-09"), per=12):
    c = sqlite3.connect(":memory:")
    deal_log.ensure(c)
    i = 0
    for mi, m in enumerate(months):
        for j in range(per):
            k = f"k{i}"; i += 1
            c.execute("INSERT INTO deal_log(deal_key, brand, title, price_list_max) VALUES (?,?,?,?)",
                      (k, "Nike", "Nike Club Fleece Hoodie", 100.0))
            price = 40.0 - mi * 10 + (j % 3)          # 달마다 할인이 깊어진다: 7월 ~60%, 9월 ~80%
            c.execute("INSERT INTO deal_obs(deal_key, at, price, origin) VALUES (?,?,?,?)", (k, f"{m}-15T00:00:00+00:00", price, "git"))
            c.execute("INSERT INTO deal_obs(deal_key, at, price, origin) VALUES (?,?,?,?)", (k, f"{m}-16T00:00:00+00:00", price + 5, "git"))
    c.execute("INSERT INTO deal_log(deal_key, brand, title, price_list_max) VALUES ('x', 'Adidas', 'Adidas Samba', 100)")
    c.execute("INSERT INTO deal_obs(deal_key, at, price) VALUES ('x', '2026-07-01T00:00:00+00:00', 50)")
    return c


def test_stats_months_and_top_dedupe():
    st = L.brand_stats(db(), "nike")
    assert [m["m"] for m in st["months"]] == ["2026-07", "2026-08", "2026-09"]
    assert [m["n"] for m in st["months"]] == [12, 12, 12]
    assert [m["med"] for m in st["months"]] == [59, 69, 79]       # 딜마다 그달 가장 큰 할인
    assert st["n"] == 36 and st["max"] == 80
    assert len(st["top"]) == 1                                    # 같은 품목·같은 가격은 한 번만
    assert st["months"][0]["share"] == round(12 / 13 * 100, 1)    # 그달 전체(아디다스 포함) 대비


def test_not_enough_data():
    with pytest.raises(L.NotEnoughData):
        L.brand_stats(db(months=("2026-07", "2026-08")), "Nike")   # 말할 수 있는 달 2개
    with pytest.raises(L.NotEnoughData):
        L.brand_stats(db(per=6), "Nike")                           # 딜 18건 < 30


def test_script_passes_gate_and_edits_are_checked():
    st = L.brand_stats(db(), "Nike")
    lines = L.script(st)
    allowed = L.allowed_numbers(st)
    assert L.S.gate([s for _, s in lines], allowed) == []
    text = "\n".join(s for _, s in lines)
    assert "7월부터 9월까지 본 딜 36건" in text and "가장 깊었던 달은 9월, 중간값 79%" in text
    assert "20%포인트 더 깊었어요" in text
    edited = L.to_markdown(st, lines).replace("중간값 79%예요", "중간값 85%예요")
    back = L.from_markdown(edited)
    assert back[0][0] is None and back[2][0] == "2026-07"
    assert L.S.gate([s for _, s in back], allowed) == [85]


def test_chart_highlights_month():
    st = L.brand_stats(db(), "Nike")
    svg = L.chart_svg(st["months"], "2026-08")
    assert svg.count('fill="#F28C28"') == 1 and "8월" in svg and "12건" in svg

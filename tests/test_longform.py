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
    assert "7월부터 9월까지 수집처에서 본 딜 36건만" in text and "가장 깊었던 달은 9월, 중간값 79%" in text
    assert "20%포인트 더 깊었어요" in text
    edited = L.to_markdown(st, lines).replace("중간값 79%예요", "중간값 85%예요")
    back = L.from_markdown(edited)
    assert back[0][0] is None and back[2][0] == "2026-07"
    assert L.S.gate([s for _, s in back], allowed) == [85]


def test_chart_highlights_month():
    st = L.brand_stats(db(), "Nike")
    svg = L.chart_svg(st["months"], "2026-08")
    assert svg.count('fill="#F28C28"') == 1 and "8월" in svg and "12건" in svg


def db_mixed():
    """아동용(Kids) 딜은 깊게, 성인용은 얕게 — 같은 3개월."""
    c = sqlite3.connect(":memory:")
    deal_log.ensure(c)
    i = 0
    for mi, m in enumerate(("2026-07", "2026-08", "2026-09")):
        for kid in (True, False):
            for j in range(12):
                k = f"k{i}"; i += 1
                title = "Nike Kids' T-Shirt" if kid else "Nike Club Fleece Hoodie"
                c.execute("INSERT INTO deal_log(deal_key, brand, title, price_list_max) VALUES (?,?,?,?)", (k, "Nike", title, 100.0))
                c.execute("INSERT INTO deal_obs(deal_key, at, price, origin) VALUES (?,?,?,?)",
                          (k, f"{m}-15T00:00:00+00:00", 20.0 if kid else 60.0, "git"))
    return c


def test_segment_splits_kids_and_adult():
    c = db_mixed()
    kids, adult, allb = (L.brand_stats(c, "Nike", s) for s in ("kids", "adult", None))
    assert kids["n"] == 36 and adult["n"] == 36 and allb["n"] == 72
    assert kids["med"] == 80 and adult["med"] == 40
    assert kids["brand_kr"].endswith("아동용") and adult["brand_kr"].endswith("아동용 제외")
    assert kids["segment"] == "kids" and allb["segment"] == ""


def test_segment_script_passes_gate():
    st = L.brand_stats(db_mixed(), "Nike", "kids")
    text = "\n".join(s for _, s in L.script(st))
    assert "아동용 직구" in text and L.S.gate([s for _, s in L.script(st)], L.allowed_numbers(st)) == []


def test_segment_not_enough_data():
    with pytest.raises(L.NotEnoughData):
        L.brand_stats(db(), "Nike", "kids")        # 아동 제목이 없으면 0건


def test_deep_month_needs_ten_deals():
    st = L.brand_stats(db(per=12), "Nike")
    st["months"][2]["n"] = 6                       # 가장 깊은 9월을 표본 6건으로 줄이면 비교에서 빠진다
    text = "\n".join(s for _, s in L.script(st))
    assert "가장 깊었던 달은 9월" not in text and "가장 깊었던 달은 8월" in text
    st["months"][1]["n"] = 6
    assert "가장 깊었던 달" not in "\n".join(s for _, s in L.script(st))


# ── 주제 영상 ──
BOARD = {"fx_usd_krw": 1000.0, "deals": [
    {"id": "a1", "title": "650 Fill Puffer", "price_current": 52.47, "price_list": 185.0, "total_krw_min": 88936.0, "total_krw_max": 108942.0},
    {"id": "b2", "title": "Boot", "price_current": 60.0, "price_list": 150.0, "total_krw_min": 99000.0, "total_krw_max": 119000.0}]}
MONTHS = ["2026-11", "2026-12"]


def db_winter(rack=12, other=12):
    c = sqlite3.connect(":memory:")
    deal_log.ensure(c)
    rows = [(f"r{i}", f"Ankle Boot {i}", "nordstromrack.com", 25.0) for i in range(rack)]
    rows += [(f"o{i}", f"Snow Boot {i}", "zappos.com", 45.0) for i in range(other)]
    rows += [("dup", "Ankle Boot 0", "nordstromrack.com", 5.0), ("rain", "Rain Boot", "zappos.com", 1.0)]
    for k, t, src, price in rows:
        c.execute("INSERT INTO deal_log(deal_key, brand, title, source, price_list_max, hard_pass) VALUES (?,?,?,?,100,1)", (k, "X", t, src))
        c.execute("INSERT INTO deal_obs(deal_key, at, price) VALUES (?, '2026-12-01T00:00:00+00:00', ?)", (k, price))
    return c


def facts(kind, arg, deals=()):
    return L.scene_facts(kind, arg, list(deals), MONTHS, BOARD)


def test_topic_compare_dedupes_and_skips():
    f = facts("compare", "부츠", L.topic_deals(db_winter(), "winter"))
    assert [(n, g["n"], g["med"]) for n, g in f["cells"]] == [("부츠", 24, 65), ("노드스트롬 랙", 12, 75), ("나머지 판매처", 12, 55)]
    assert 20 in f["nums"]


def test_topic_refuses_small_samples():
    deals = L.topic_deals(db_winter(rack=9), "winter")
    with pytest.raises(L.NotEnoughData):
        facts("compare", "부츠", deals)
    with pytest.raises(L.NotEnoughData):
        facts("months", "부츠:2026-12", deals)
    assert facts("stat", "부츠", deals)["cells"][0][1]["n"] == 21


def test_topic_gate_is_per_scene():
    _, lines = L.parse_topic("[period=2026-11..2026-12]\n# 1. 부츠\n[product=b2|부츠]\n60달러예요.\n52달러 47센트예요.\n[product=a1|650필 패딩]\n52달러 47센트, 8만 9천 원이에요.")
    assert lines[0][0] == "부츠"
    bad = L.topic_gate(lines, {sc: facts(*sc) for _, sc, *_ in lines}, set())
    assert len(bad) == 1 and "52.47" in bad[0]          # 다른 제품의 가격은 막는다


def test_topic_parse_and_scene_errors():
    assert L.parse_topic("[period=2026-11..2027-01]\n[list=가|나]\n말.")[0] == ["2026-11", "2026-12", "2027-01"]
    for bad in ("[period=2026-11..2026-12]\n말.", "[list=가]\n말."):
        with pytest.raises(ValueError):
            L.parse_topic(bad)
    for sc in (("product", "zz|끝난 딜"), ("stat", "수영복"), ("nope", "1")):
        with pytest.raises(ValueError):
            facts(*sc)


def test_topic_tax_and_shipping():
    t = facts("tax", "199,210")
    assert t["rows"][0][1] == 0 and round(t["rows"][1][1]) == 51030      # 210 × (1.13 × 1.1 − 1) × 1000
    assert {11, 13, 10, 200, 51000, 50000} <= t["nums"]
    assert [r[1] for r in facts("ship", "1,5")["rows"]] == [13.99, 21.9]
    assert 4.38 in facts("ship", "1,5")["nums"]                            # 1파운드당 단가


def test_topic_page_hides_landed_until_product():
    a, b = (L.topic_page("제목", facts(k, "a1|패딩"), "{{BODY}} <b>", 0, 2) for k in ("price", "product"))
    assert "8만 9천" not in a and "8만 9천 ~ 10만 9천 원" in b
    assert "{{BODY}} &lt;b&gt;" in a                                      # 대본의 글자는 그대로 글자로


def test_finish_reuses_voice_only_for_same_script(tmp_path, monkeypatch):
    monkeypatch.delenv("GCP_TTS_KEY", raising=False)
    calls = []
    monkeypatch.setattr(L.S, "assemble", lambda pngs, durs, wav, out, bgm=None: calls.append((durs, wav)))
    (tmp_path / "voice.wav").write_bytes(b"x")
    (tmp_path / "voice.json").write_text('{"sents": ["가"], "durs": [1.5], "missing": []}', encoding="utf-8")
    L.finish(tmp_path, ["가"], [])
    L.finish(tmp_path, ["나"], [])
    assert calls == [([1.5], tmp_path / "voice.wav"), ([3.0], None)]


def test_topic_splits_sentences_and_keeps_chips():
    _, lines = L.parse_topic("[period=2026-11..2026-12]\n[list=가]\n8.5달러예요. 비싸죠? ^부피 무게|반품")
    assert [(x[2], x[3]) for x in lines] == [("8.5달러예요.", []), ("비싸죠?", ["부피 무게", "반품"])]
    bad = L.topic_gate([("", ("list", "가"), "말.", ["77% 할인"])], {("list", "가"): facts("list", "가")}, set())
    assert len(bad) == 1                                                  # 강조어의 숫자도 검사


def test_topic_items_and_sum():
    deals = L.topic_deals(db_winter(), "winter")
    assert facts("items", "부츠", deals)["cells"] == [("부츠", {"n": 24, "med": 65})]
    with pytest.raises(L.NotEnoughData):
        facts("items", "부츠,패딩", deals)
    with pytest.raises(ValueError):
        facts("sum", "b2|부츠")                                           # 면세 한도 이하로 확인된 딜이 아니다
    d = dict(BOARD["deals"][1], duty_free_status="under")
    f = L.scene_facts("sum", "b2|부츠", [], MONTHS, {**BOARD, "deals": [d]})
    assert (f["goods"], f["ship"]) == (60000, 39000)
    assert L.scene_body(f, 0)[0].count('class="off') == 3 and L.scene_body(f, 3)[0].count('class="off') == 0

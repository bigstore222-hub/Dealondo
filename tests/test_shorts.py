"""P2: 유튜브 쇼츠(scraper/shorts.py) — 숫자 게이트·받아쓰기 대조·딜 선택. 네트워크·브라우저 없이 돈다."""
import datetime as dt, os, sys, tempfile, wave
from pathlib import Path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import shorts as S  # noqa: E402

NOW = dt.datetime(2026, 12, 10, 14, 0, tzinfo=S.KST)


def deal(**kw):
    d = {"id": "d1", "v2_publish": True, "image": "https://x/i.jpg", "brand": "Michael Kors",
         "title": "Michael Kors Leather Crossbody Bag", "price_current": 79.0, "price_list": 498.0,
         "discount_pct": 84.0, "total_krw_min": 123400.0, "total_krw_max": 141900.0, "krw_effective": 104000,
         "kr_lowest_price": None, "url": "https://www.macys.com/p/1", "buy_url": "https://www.macys.com/p/1", "score": 90}
    d.update(kw)
    return d


def test_numbers_korean_units_and_formats():
    assert S.numbers("약 12만 3천 원에서 14만 2천 원 사이") == [123000, 142000]
    assert S.numbers("정가 498달러에서 79.99달러, 84% 할인") == [498, 79.99, 84]
    assert S.numbers("$1,234 · 200달러 이하 https://x.com/p/10005065") == [1234, 200]
    assert S.numbers("123만 원") == [1230000]
    assert S.usd_spoken(55.2) == "55달러 20센트" and S.usd_spoken(1234.05) == "1,234달러 5센트" and S.usd_spoken(79) == "79달러"
    assert S.numbers("328달러에서 55달러 20센트로, 1,234달러 5센트") == [328, 55.2, 1234.05]
    assert S.numbers("약 5만 2000원에서 72000원 사이") == [52000, 72000]       # 받아쓰기 표기(12/11 실측)
    assert S.numbers("5만 원에서 3개") == [50000, 3]                           # 사이에 글자가 있으면 따로


def test_hangul_numbers_from_transcript():
    assert S.hangul_number("구십구") == 99
    assert S.hangul_number("십사만구천") == 149000
    assert S.hangul_number("가방") is None
    assert 498 in S.heard_numbers("정가 사백구십팔달러에서")
    assert 123000 in S.heard_numbers("약 12만 3천 원")


def test_script_passes_gate_and_wrong_number_fails():
    d = deal()
    f = S.W.facts(d, 1319.3, NOW)
    caps, sents, whos = map(list, zip(*S.script(d, f)))
    title, desc = S.meta(d, f, caps, NOW)
    card = S.card_fields(d, f, NOW)
    allowed = S.allowed_numbers(d, f)
    assert S.gate([*caps, *sents, title, desc, *map(str, card.values())], allowed) == []
    assert caps[1].endswith("$498 → $79") and "498달러" in sents[1]         # 자막과 대본 분리
    assert "84% 할인" in sents[0] and "12만 3천 원에서 14만 2천 원" in sents[3]
    assert whos == ["q", "a"] * 3 and len(sents) == 6                   # 번갈아 말한다, 6장면(15초대)
    assert "따로" in sents[2] and "관부가세" in sents[3]                 # 총액보다 단점 먼저, 관부가세는 같은 장면
    assert caps[-1].endswith("댓글로!") and "댓글" not in sents[-1]      # 댓글 유도는 자막만
    assert S.gate(["지금 85% 할인이에요."], allowed) == [85]            # 원본에 없는 할인율
    assert S.gate(["한국 도착가는 약 9만 원"], allowed) == [90000]


def test_kr_compare_line_and_model_numbers_allowed():
    d = deal(kr_lowest_price=260000, title="Nike Air Max 90", brand="Nike", price_current=60.0, price_list=130.0,
             discount_pct=54.0, total_krw_min=110000.0, total_krw_max=110000.0)
    f = S.W.facts(d, 1319.3, NOW)
    caps, sents, _ = map(list, zip(*S.script(d, f)))
    assert "국내보다 15만 원 넘게 싸" in sents[0]                     # 첫 문장에 국내가 차이
    title, desc = S.meta(d, f, caps, NOW)
    assert S.gate([*caps, *sents, title, desc, *map(str, S.card_fields(d, f, NOW).values())], S.allowed_numbers(d, f)) == []
    assert "선정 기준: 국내 최저가 약" in desc and desc.index("선정 기준") < desc.index("상품 링크")


def test_intro_outro_variants():
    cases = {"buy": deal(), "cheaper": deal(kr_lowest_price=400000), "pass": deal(kr_lowest_price=100000)}
    for name, d in cases.items():
        f = S.W.facts(d, 1319.3, NOW)
        seen = []
        for turn in range(12):
            caps, sents, whos = map(list, zip(*S.script(d, f, turn)))
            title, desc = S.meta(d, f, caps, NOW)
            assert S.gate([*caps, *sents, title, desc], S.allowed_numbers(d, f)) == [], (name, turn, sents)
            tail = ["a", "q"] if name == "pass" else ["q", "a"]
            assert whos == ["q", "a"] * 2 + tail and not any("{" in t for t in caps + sents), (name, turn)
            seen.append((sents[0], sents[-2]))
        assert all(a[0] != b[0] and a[1] != b[1] for a, b in zip(seen, seen[1:])), name   # 연달아 같은 틀 없음
        assert len(set(seen)) == 12, name


def test_gate_ignores_date_like_url_path():
    assert S.gate(["상품 링크: https://x.com/s/a-roon2/9297892"], set()) == []


def test_heard_digit_word_after_man():
    # 받아쓰기가 '10만 1천'을 '10만일 천원'으로 적는다(12/23 실측 → 멀쩡한 영상 폐기)
    assert {101000, 121000} <= set(S.heard_numbers("약 10만일 천원에서 12만일 천원 사이"))


def test_missing_in_transcript():
    sents = ["지금 84% 할인이에요.", "정가 498달러에서 79달러로 내려왔어요."]
    assert S.missing_in_transcript(sents, "지금 84% 할인이에요. 정가 498달러에서 79달러로 내려왔어요.") == []
    assert S.missing_in_transcript(sents, "지금 팔십사 퍼센트 할인이에요. 정가 사백구십팔 달러에서 칠십구달러로") == []
    assert S.missing_in_transcript(sents, "지금 84% 할인이에요. 정가 498달러에서 97달러로") == [79]


def test_candidates_filter_and_order():
    board = {"fx_usd_krw": 1319.3, "deals": [
        deal(id="low", discount_pct=20.0, price_list=99.0),                # 할인 작음
        deal(id="noimg", image=""),
        deal(id="nopub", v2_publish=False),
        deal(id="a", score=50), deal(id="b", score=95), deal(id="made", score=99)]}
    got = [d["id"] for d, _ in S.candidates(board, {"made": {}}, NOW)]
    assert got == ["b", "a"]


def test_candidates_price_drop_first():
    h = lambda *p: [["2026-12-0%d" % (i + 1), x] for i, x in enumerate(p)]
    drop = dict(price_current=75.0, history=h(100.0, 100.0, 75.0))
    board = {"fx_usd_krw": 1319.3, "deals": [
        deal(id="top", score=95), deal(id="drop", score=50, **drop),
        deal(id="small", score=60, price_current=85.0, history=h(100.0, 100.0, 85.0))]}
    assert [d["id"] for d, _ in S.candidates(board, {}, NOW)] == ["drop", "top", "small"]
    assert S.store.drop_pct(deal(**drop), NOW) == 25
    for bad in ({"stock_status": "out_of_stock"}, {"watch_price": 80.0}, {"title": "[세일공지] Sale"},
                {"history": h(100.0, 75.0)}, {"last_seen": "2020-01-01T00:00:00+00:00"}):
        assert S.store.drop_pct(deal(**{**drop, **bad}), NOW) == 0, bad


def test_join_wavs_durations():
    tmp = Path(tempfile.mkdtemp())
    parts = []
    for i, sec in enumerate((1.0, 2.0)):
        p = tmp / f"{i}.wav"
        with wave.open(str(p), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
            w.writeframes(b"\x00\x00" * int(24000 * sec))
        parts.append(p)
    durs = S.join_wavs(parts, tmp / "all.wav")
    assert [round(x, 2) for x in durs] == [round(1 + S.GAP_SEC, 2), round(2 + S.GAP_SEC + S.TAIL_SEC, 2)]
    with wave.open(str(tmp / "all.wav")) as w:
        assert round(w.getnframes() / w.getframerate(), 2) == round(3 + 2 * S.GAP_SEC, 2)


def test_trim_and_assemble_audio(tmp_path):
    import shutil, subprocess, pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg 없음")
    ff = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i"]
    raw, cut, bgm, png = (tmp_path / n for n in ("r.wav", "t.wav", "bgm.wav", "s.png"))
    subprocess.run(ff + ["sine=f=440:d=1:r=24000", "-af", "adelay=500,apad=pad_dur=0.5", str(raw)], check=True)
    S.trim_silence(raw, cut)
    with wave.open(str(cut)) as w:
        assert 0.95 < w.getnframes() / w.getframerate() < 1.15         # 2초 → 소리 1초
    subprocess.run(ff + ["sine=f=220:d=0.3", str(bgm)], check=True)
    subprocess.run(ff + ["color=s=108x192", "-frames:v", "1", str(png)], check=True)
    for music in (None, bgm):
        out = S.assemble([png], [2.0], cut, tmp_path / "o.mp4", music)
        sec = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                             "-of", "csv=p=0", str(out)]))
        assert 1.9 < sec < 2.15                                        # 마지막 장면 여유가 안 잘린다


def test_reel_caption_and_upload_flow(monkeypatch, tmp_path):
    import io, ig_api as IG
    cap = S.reel_caption("A 80% 할인 #shorts", "문장.\n\n상품 링크: https://x.com/a\n이 링크는 제휴 링크로, 수수료를 받습니다.\n#직구")
    assert cap.startswith("[광고]") and "https://" not in cap and "#shorts" not in cap and "프로필" not in cap
    assert "A 80% 할인 · 미국 직구" in cap and "저장해 두고, 필요한 분께 공유해 주세요." in cap
    calls = []
    monkeypatch.setattr(IG, "_req", lambda m, path, p, **k: calls.append((path, p)) or {"id": "C1", "status_code": "FINISHED"})
    monkeypatch.setattr(IG.urllib.request, "urlopen", lambda req, timeout: calls.append((req.full_url, req.headers)) or io.BytesIO(b"{}"))
    f = tmp_path / "v.mp4"; f.write_bytes(b"12345")
    assert IG.post_reel("U", "T", f, cap) == "C1"
    assert calls[0][1]["media_type"] == "REELS" and calls[0][1]["upload_type"] == "resumable"
    assert calls[1][0].endswith("/C1") and calls[1][1]["File_size"] == "5"
    assert calls[-1] == ("U/media_publish", {"creation_id": "C1", "access_token": "T"})


def test_preview_sends_video_to_telegram(monkeypatch, tmp_path):
    import io
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "T"); monkeypatch.setenv("TELEGRAM_CHAT_ID", "7")
    monkeypatch.setattr(S.urllib.request, "urlopen", lambda req, timeout: sent.append(req) or io.BytesIO())
    f = tmp_path / "p.mp4"; f.write_bytes(b"MP4DATA")
    S.send_video(f, "미리보기")
    assert sent[0].full_url.endswith("/botT/sendVideo") and b"MP4DATA" in sent[0].data and "미리보기".encode() in sent[0].data


def test_whisper_writes_cent_as_cm():
    sents = ["지금 65달러 80센트야."]
    for heard in ("지금 65달러 80cm야.", "지금 65달러 80센치야"):
        assert S.missing_in_transcript(sents, heard) == [], heard
    assert S.missing_in_transcript(sents, "지금 65달러 8cm야") == [65.8]


def test_title_leads_with_landed_price_and_keeps_it_when_long():
    d = deal(title="Sorel Joan Of Arctic Boots " + "Waterproof Insulated " * 8, brand="Sorel")
    f = S.W.facts(d, 1319.3, NOW)
    caps = [c for c, _, _ in S.script(d, f)]
    title, _ = S.meta(d, f, caps, NOW)
    assert title.startswith("한국 도착가 약 12만 3천 원 · 84% 할인") and title.endswith(" #shorts") and len(title) <= 100


def test_card_first_frame_leads_with_pct_and_landed_price():
    d = deal()
    c = S.card_fields(d, S.W.facts(d, 1319.3, NOW), NOW)
    assert c["PCT"] == "-84%" and c["LAND"] == "약 12만 3천 원" and c["RANGE"] == "도착가 범위 약 12만 3천 ~ 14만 2천 원"
    html_ = S.page(c, "https://x/i.jpg", "캡션", 0, 3, "q")
    assert html_.index("-84%") < html_.index("약 12만 3천 원") < html_.index("https://x/i.jpg") and not __import__("re").search(r"\{\{[A-Z_]+\}\}", html_)


def test_candidates_season_and_variety():
    def sd(id, title, brand, **kw):
        return deal(id=id, title=title, brand=brand, **kw)
    board = {"fx_usd_krw": 1319.3, "deals": [
        sd("sandal", "Birkenstock Arizona Sandals", "Birkenstock", score=99),       # 겨울엔 뺀다
        sd("etc", "Nike Air Max 90", "Nike", score=98),                             # 철 상관없음 → 뒤로
        sd("boot", "Sorel Joan Of Arctic Boots", "Sorel", score=70),
        sd("bag", "Michael Kors Leather Crossbody Bag", "Michael Kors", score=60),
        sd("bag2", "Michael Kors Leather Crossbody Bag", "Michael Kors", score=59)]}   # 같은 상품(제목 동일)
    got = [d["id"] for d, _ in S.candidates(board, {}, NOW)]
    assert got == ["boot", "bag", "bag2", "etc"]       # 겨울: 부츠·가방이 앞, 샌들은 빠짐
    assert "sandal" not in got
    summer = dt.datetime(2026, 7, 10, tzinfo=S.KST)
    assert "sandal" in [d["id"] for d, _ in S.candidates(board, {}, summer)]
    # 방금 올린 게 소렐 부츠·같은 가방이면: 같은 상품은 빠지고, 같은 브랜드·품목군은 뒤로 밀린다
    made = {"old": {"date": "2026-12-09", "status": "uploaded", "brand": "소렐", "group": "boot", "key": "x"},
            "m": {"date": "2026-12-09", "status": "uploaded", "brand": "마이클 코어스", "group": "bag",
                  "key": S.product_key(board["deals"][3])}}
    assert [d["id"] for d, _ in S.candidates(board, made, NOW)] == ["etc", "boot"]

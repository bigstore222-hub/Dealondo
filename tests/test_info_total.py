"""정보 글(면세 딜 3·스포트라이트)의 원화도 도착 총액(배대지비 포함) 기준."""
from test_spotlight import IP, MON, W, _deal, _setup


def _deals(**kw):
    out = [dict(_deal(b, "zappos.com", i), total_krw_min=110000.0, total_krw_max=130000.0)
           for i, b in enumerate(["Nike", "Adidas", "Hoka"])]
    for d in out:
        d.update(kw)
    return out


def test_data_post_uses_total(monkeypatch):
    _setup(monkeypatch, _deals())
    r = IP.data_post({}, MON)
    total, excluded = W.won(130000), W.won(60 * 1400)
    assert r["text"].count("도착 " + total) == 3 and excluded not in r["text"]
    assert "배대지비까지 넣은" in r["text"] and "배송비만 더하면" not in r["text"]
    assert all(total in row[1] for row in r["card"]["rows"]) and "배대지비 포함" in r["card"]["note"]


def test_spotlight_uses_total(monkeypatch):
    _setup(monkeypatch, _deals())
    r = IP.spotlight_post({}, MON)
    assert W.won(130000) in r["text"] and W.won(90000) not in r["text"]
    assert "배송비 제외" not in r["text"] + r["card"]["note"]


def test_no_total_no_post(monkeypatch):
    _setup(monkeypatch, _deals(total_krw_max=None, total_krw_min=None))
    assert IP.data_post({}, MON) is None and IP.spotlight_post({}, MON) is None

"""일일 알림 예산·요약 + 슬릭딜 차단 백오프 검사. 실행: python tests/test_alert_budget.py"""
import os
import sqlite3
import sys
import urllib.error
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scraper"))
import alert_gate as ag  # noqa: E402
import filter_engine as fe  # noqa: E402
import sources  # noqa: E402
import store  # noqa: E402

BRANDS = ["Sony", "Bose", "Anker", "Logitech", "Garmin"]


def mk(i, score, urg="HOT"):
    d = fe.Deal(source="shop.com", source_tier="T1", url=f"http://x/{i}", title=f"{BRANDS[i]} Thing {i}",
                brand=BRANDS[i], price_current=50, category="electronics")
    d.score, d.urgency, d.discount_pct = score, urg, 50
    return d


def test_bump_steps():
    assert [ag.budget_bump(n) for n in (0, 14, 15, 19, 20, 25, 60)] == [0, 0, 2, 2, 4, 6, 10]


def test_budget_overflow_and_flash_bypass():
    deals = [mk(0, 62), mk(1, 70), mk(2, 95, "FLASH"), mk(3, 66)]
    over = []
    out = ag.select(deals, 20, over)            # 예산 초과: 임계 60+4=64
    assert {d.title for d in out} == {"Anker Thing 2", "Bose Thing 1", "Logitech Thing 3"}
    assert [d.title for d in over] == ["Sony Thing 0"]
    over = []
    assert len(ag.select(deals, 0, over)) == 4 and not over      # 예산 안: 전부 통과


def test_sd_surge_low_discount_not_alerted():
    # 12/12 실제 알림: 25% 할인 Nike 가 슬릭딜 급상승(하한 86) + 프론트페이지(+6) = 92점 FLASH 로 나갔다
    d = fe.score_deal(fe.Deal(
        source="slickdeals:slickdeals.net", source_tier="T1", url="http://x/nike", brand="Nike",
        title="Nike Men's Air Trainer Huarache Shoes (Challenge Red/Black) $67.50 + Free S&H",
        price_current=67.5, price_list=90, frontpage=True,
        signals={"sd_hot_origin": True, "sd_votes": 60, "sd_velocity": 40, "sd_age_min": 60}))
    # 12/17 이후: 할인 40% 미만이면 급상승 하한 자체를 적용하지 않는다(점수 46, 긴급도 없음)
    assert (d.score, d.urgency, d.discount_pct) == (46, "", 25)
    assert "slickdeals" not in d.score_breakdown
    d.score, d.urgency = 92, "FLASH"        # 알림 게이트(2차 방어)는 예전 점수로도 막히는지 따로 확인
    assert ag.worth_alert(d) == (False, "할인 25% < 40%")
    d.discount_pct = 40
    assert ag.worth_alert(d) == (True, "")
    d.discount_pct = None
    assert ag.worth_alert(d) == (False, "할인율 모름")


def test_sd_rising_floor_needs_discount():
    # 12/16 ASUS ROG 데스크톱: 정가 없음(할인율 null) + 18표/83분 급상승 + 프론트페이지 = 80점 HOT 이었다
    sig = {"sd_hot_origin": True, "sd_votes": 18, "sd_velocity": 13, "sd_age_min": 83}
    kw = dict(source="slickdeals:slickdeals.net", source_tier="T1", brand="ASUS", frontpage=True,
              title="ASUS ROG Desktop: Ryzen 9 9950X3D, RX 9070 XT 16GB $2800 + Free S&H", price_current=2800.0)
    d = fe.score_deal(fe.Deal(url="http://x/rog", signals=dict(sig), **kw))
    assert d.score < 60 and "slickdeals" not in d.score_breakdown
    d = fe.score_deal(fe.Deal(url="http://x/rog2", price_list=5000, signals=dict(sig), **kw))   # 44% 할인이면 하한 74 + 6
    assert d.score == 80 and "slickdeals" in d.score_breakdown


def test_digest_once_and_not_counted():
    con = sqlite3.connect(":memory:")
    con.executescript(store.SCHEMA)
    ag.stash_overflow(con, [mk(4, 61)])
    assert ag.sent_today(con) == 0                                # DIGEST 는 알림 건수에 안 센다
    sent = []
    late = datetime.now(ag.KST).replace(hour=22)
    assert ag.flush_digest(con, lambda t, p=False: sent.append(t) or True, late) == 1
    assert ag.flush_digest(con, lambda t, p=False: True, late) == 0   # 두 번 보내지 않는다
    assert ag.flush_digest(con, lambda t, p=False: True, late.replace(hour=9)) == 0


def test_block_backoff_alert_once_and_low_discount_skipped():
    import notify
    alerts = []
    notify.send = lambda t, *a, **k: alerts.append(t) or True
    con = sqlite3.connect(":memory:")
    calls = []

    def fake_get(url, timeout=12):
        calls.append(url)
        raise urllib.error.HTTPError(url, 403, "x", {}, None)

    sources._http_get, sources.check_robots = fake_get, (lambda u: True)

    def sd(i, **k):
        return fe.Deal(source="slickdeals:slickdeals.net", source_tier="T1", url=f"https://slickdeals.net/f/{1000 + i}-x", title=f"t{i}", **k)

    sources.enrich_slickdeals([sd(1), sd(2), sd(3, price_current=10, price_list=11)], con)
    assert len(calls) == 1 and len(alerts) == 1                   # 첫 403 에서 멈춤, 알림 1회, 9% 할인 글은 요청 안 함
    sources.enrich_slickdeals([sd(4), sd(5)], con)
    assert len(calls) == 1 and len(alerts) == 1                   # 쉬는 동안 요청·알림 없음
    assert sources.recheck_slickdeals_rows([{"source": "slickdeals", "url": "https://slickdeals.net/f/1999-x"}], con) == {}
    assert len(calls) == 1


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)

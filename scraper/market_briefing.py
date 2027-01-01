"""
market_briefing.py — 매일 아침 9시(KST) 시황 브리핑: 오늘 환율 + 딜보드의 '관측 최저' 딜 + 국내가 대비 차익 딜.

weekly_ops 와 같은 방식이다. NAS 루프가 10분마다 부르는 `scheduler.py --health` 끝에서 maybe_send() 가 돈다.
매일 SEND_FROM_HOUR(KST) 이후 첫 회차에 1번 보내고, 보낸 날은 health_alert 에 'market:YYYY-MM-DD' 로 남긴다.
받는 곳은 notify.send 가 쓰는 운영자 텔레그램이다(공개 채널 아님). 켜는 스위치: 환경변수 MARKET_BRIEFING=1 (기본 꺼짐).

숫자는 전부 딜보드 파일(deals.json)에서 읽는다. 계산은 여기서 하지 않는다(체감가·국내가는 파이프라인이 이미 계산).
"""
from __future__ import annotations

import html
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
SEND_FROM_HOUR = 9
TOP_N = 5
MIN_GAP_KRW = 30_000                 # 국내가 대비 이만큼(원) 이상 싸야 '차익 딜'
BASE = "https://bigstore222-hub.github.io/Dealondo/"
DEALS_JSON = Path(__file__).resolve().parents[1] / "deals.json"


def due(con, now: datetime) -> str | None:
    k = now.astimezone(KST)
    if k.hour < SEND_FROM_HOUR:
        return None
    key = f"market:{k:%Y-%m-%d}"
    return None if con.execute("SELECT 1 FROM health_alert WHERE key=?", (key,)).fetchone() else key


def _won(v) -> str:
    return f"{int(round(v)):,}원"


def _name(d: dict) -> str:
    return html.escape((d.get("title_kr") or d.get("title") or "")[:48])


def _link(d: dict) -> str:
    return f"{BASE}deal.html?id={d['id']}" if d.get("id") else d.get("url") or ""


def _kr(d: dict):
    # JUDGE_V2=0(그림자 모드)에서는 kr_lowest_price 를 채우지 않고 signals.kr_price 에만 남긴다
    return d.get("kr_lowest_price") or ((d.get("signals") or {}).get("kr_price") or {}).get("krw")


def _eff(d: dict):
    """도착 총액(상한). 없으면 체감가."""
    return d.get("total_krw_max") or d.get("krw_effective")


def _gap(d: dict):
    """국내가 - 체감가(원). 둘 다 있을 때만."""
    kr = _kr(d)
    eff = _eff(d)
    return (kr - eff) if kr and eff and kr > eff else None


def briefing_text(doc: dict, now: datetime) -> str:
    deals = [d for d in (doc.get("deals") or []) if isinstance(d, dict) and d.get("stock_status") != "out_of_stock"]
    k = now.astimezone(KST)
    L = [f"☀️ 딜온도 아침 시황 ({k:%m/%d %H:%M})", ""]
    fx = []
    if doc.get("fx_usd_krw"):
        fx.append(f"USD {doc['fx_usd_krw']:,.1f}원")
    if doc.get("fx_jpy_krw"):
        fx.append(f"JPY 100엔 {doc['fx_jpy_krw'] * 100:,.0f}원")
    L.append("💱 환율 " + (" · ".join(fx) if fx else "확인 불가"))

    low = sorted((d for d in deals if (d.get("badge") or "").startswith("관측 최저") and _eff(d)),
                 key=lambda d: -(d.get("score") or 0))[:TOP_N]
    L += ["", "📉 관측 최저 딜 (딜온도가 관측한 기간 안의 최저가)"]
    if not low:
        L.append("오늘은 해당 딜이 없어요.")
    for i, d in enumerate(low, 1):
        L.append(f"{i}. {_name(d)} — 체감가 {_won(_eff(d))}")
        L.append(f"   {d['badge']} {_link(d)}")

    gap = sorted(((g, d) for d in deals if (g := _gap(d)) and g >= MIN_GAP_KRW), key=lambda x: -x[0])[:TOP_N]
    if gap:
        L += ["", "🇰🇷 국내가 대비 차익 TOP"]
        for i, (g, d) in enumerate(gap, 1):
            L.append(f"{i}. {_name(d)} — 국내 {_won(_kr(d))} → 체감가 {_won(_eff(d))} "
                     f"(−{_won(g)}) {_link(d)}")
    L += ["", f"보드 {len(deals)}건 기준 · 체감가는 관부가세·배대지비 예상 포함"]
    return "\n".join(L)


def maybe_send(con, now: datetime | None = None, send=None, path: Path = DEALS_JSON) -> str | None:
    if os.environ.get("MARKET_BRIEFING", "0").strip() not in ("1", "on", "true"):
        return None
    now = now or datetime.now(timezone.utc)
    key = due(con, now)
    if not key:
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"[시황 브리핑] deals.json 을 읽지 못했어요: {type(e).__name__}")
        return None
    if send is None:
        import notify
        send = lambda t: notify.send(t, True)  # noqa: E731
    if send(briefing_text(doc, now)) is False:
        print("[시황 브리핑] 전송 실패 — 다음 회차에 다시")
        return None
    con.execute("INSERT OR REPLACE INTO health_alert(key, sent_at) VALUES (?, ?)", (key, now.isoformat(timespec="seconds")))
    con.commit()
    return key


if __name__ == "__main__":          # 미리보기(보내지 않는다): python market_briefing.py
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print(briefing_text(json.loads(DEALS_JSON.read_text(encoding="utf-8")), datetime.now(timezone.utc)))

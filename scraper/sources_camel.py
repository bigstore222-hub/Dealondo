"""
sources_camel.py — CamelCamelCamel "Top Amazon Price Drops" 공개 RSS로 아마존 가격 하락 수집

아마존은 Associates/PA-API 가 '수익 발생'을 조건으로 걸어 비수익 상태에선 못 쓴다.
CamelCamelCamel 은 가격 추적 사이트이고, 급락 상위 목록을 로그인·키 없이 RSS 로 공개한다.
  https://camelcamelcamel.com/top_drops/feed?t=daily
(robots.txt: User-agent * Allow /, Content-Signal search=yes — 피드 구독은 허용 범위)

실측(2026-12-15) 한계 — 이 소스는 '후보 공급원'이지 최종 판정이 아니다:
  - 한 번에 20건, 달러 절대 하락폭순이라 TV·가구·자동차용품 같은 고가품이 대부분이다.
    카테고리/페이지 파라미터(bn, pg …)는 무시된다 → 거르는 일은 filter_engine 몫.
  - 'from' 가격은 직전 가격이지 리테일러 정가가 아니다 → price_list 로만 넣고 price_baseline 은 비운다.
  - 제목 중간이 "..." 로 잘려 있다. 이미지는 없다.
  - 짧은 시간에 여러 번 부르면 429. 하루 12회(T3 2시간 주기) 한 URL 만 부른다.
  - pubDate 가 이틀 전인 항목도 섞여 있다 → MAX_AGE_HOURS 보다 오래된 건 이미 원복됐을 확률이 커서 버린다.
상품 링크는 CamelCamelCamel 이 아니라 amazon.com/dp/<ASIN> 정본으로 만든다 —
sources.py 의 슬릭딜 경로와 같은 URL 이라 deal_key 가 일치해 중복 게시가 막힌다.
"""
from __future__ import annotations
import netguard
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import parse_stats

FEED_URL = "https://camelcamelcamel.com/top_drops/feed?t=daily"
UA = "DealondoBot/1.0 (+https://bigstore222-hub.github.io/Dealondo/bot.html; rss reader)"
REQUEST_TIMEOUT_SEC = 15
MAX_AGE_HOURS = 24
MAX_ROWS = 20

# "Name - down 38.04% ($798.00) to $1,299.99 from $2,097.99"
_TITLE = re.compile(
    r"^(?P<name>.+?)\s+-\s+down\s+(?P<pct>[\d.]+)%\s+\(\$[\d,.]+\)\s+to\s+\$(?P<cur>[\d,.]+)\s+from\s+\$(?P<prev>[\d,.]+)\s*$"
)
_ASIN = re.compile(r"/product/([A-Z0-9]{10})(?:[/?#]|$)")


def _fetch_xml() -> str:
    req = urllib.request.Request(FEED_URL, headers={"User-Agent": UA, "Accept": "application/rss+xml, */*"})
    with netguard.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as r:
        return netguard.read_limited(r).decode("utf-8", "replace")


def parse_feed(xml_text: str, now: datetime | None = None) -> list:
    """RSS 문자열 → Deal 리스트. 형식이 어긋난 항목·오래된 항목은 조용히 건너뛴다."""
    from filter_engine import Deal   # 지연 import: 순환참조 방지(sources_woot_api 와 동일)
    now = now or datetime.now(timezone.utc)
    root = ET.fromstring(xml_text)    # 피드 자체가 깨졌으면 예외 → source_run 에 실패로 남는다
    rows: list = []
    seen: set[str] = set()
    for item in root.iter("item"):
        m = _TITLE.match((item.findtext("title") or "").strip())
        a = _ASIN.search(item.findtext("link") or "")
        if not (m and a):
            parse_stats.skip()              # 제목·링크가 기대한 형식이 아니다(형식 변경 신호)
            continue
        if a.group(1) in seen:
            continue
        try:
            posted = parsedate_to_datetime(item.findtext("pubDate") or "")
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=timezone.utc)
            cur = float(m["cur"].replace(",", ""))
            prev = float(m["prev"].replace(",", ""))
        except (TypeError, ValueError):
            parse_stats.skip()
            continue
        if now - posted > timedelta(hours=MAX_AGE_HOURS) or not 0 < cur < prev:
            continue
        seen.add(a.group(1))
        rows.append(Deal(
            source="camelcamelcamel",
            source_tier="T3",
            url=f"https://www.amazon.com/dp/{a.group(1)}",
            title=m["name"].replace("...", " … ").strip(),
            price_current=cur,
            price_list=prev,
            currency="USD",
            collection_method="rss",
            posted_at=posted.astimezone(timezone.utc).isoformat(),
        ))
        if len(rows) >= MAX_ROWS:
            break
    return rows


def fetch_camel() -> list:
    """CAMEL_RSS=0 이면 끈다(품질이 나쁘면 코드 수정 없이 NAS .env 로 차단)."""
    if os.environ.get("CAMEL_RSS", "1") == "0":
        return []
    return parse_feed(_fetch_xml())

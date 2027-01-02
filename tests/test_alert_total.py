"""상세 페이지·텔레그램의 원화는 도착 총액(상한) 기준."""
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scraper"))
import market_briefing  # noqa: E402
import notify  # noqa: E402


def test_jp_alert_uses_total():
    d = SimpleNamespace(urgency="HOT", score=80, source="amazon_jp", brand="", title="상품", brand_tier="",
                        currency="JPY", price_current=5000, price_list=None, discount_pct=None,
                        krw_effective=50000, total_krw_max=61000, coupon_stackable=False, coupon_code="",
                        off_season=False, free_gift=False, price_alltime_low=None, expires_at=None,
                        signals={}, frontpage=False, url="https://example.com/x", buy_url="", title_kr="")
    text = notify.format_deal(d)
    assert "한국 도착 약 61,000원" in text and "50,000" not in text


def test_briefing_low_list_uses_total():
    doc = {"deals": [{"title": "A", "badge": "관측 최저", "score": 90,
                      "krw_effective": 87226, "total_krw_max": 125707, "url": "https://example.com/a"}]}
    text = market_briefing.briefing_text(doc, datetime(2027, 1, 2, tzinfo=timezone.utc))
    assert "125,707" in text and "87,226" not in text


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_detail_page_shows_board_total():
    js = r"""
const src=require('fs').readFileSync(process.argv[1],'utf8');
const cut=n=>{const a=src.indexOf('function '+n+'(');return src.slice(a,src.indexOf('\n}',a)+2);};
const line=p=>src.split('\n').find(l=>l.startsWith(p));
const code=['const esc=x=>x, usd=v=>"$"+v, CUR_SYM={};', line('function krw('), line('const FWD='), line('const DEF_LB='),
  line('const LB_OPTS='), line('let ARR='), line('function shipUsd('), line('function isKrw('), line('function isJP('),
  line('function cur('), 'const money=(d,v)=>"$"+v, krSrc=()=>"", krSearch=()=>"", fxWhen=()=>"", rl=(k,s,v)=>k+" "+s+" "+v;',
  line('const DUTY='), cut('arrival'), line('const BASIS='), cut('totalRow'), cut('vsBar'), cut('arrCard'),
  'return arrCard;'].join('\n');
const arrCard=new Function(code)();
const d={price_current:65.6,category:'etc',kr_lowest_price:300000,krw_effective:87226,
         total_krw_min:105828,total_krw_max:125707,cost_basis:'category_default'};
for(const fx of [1329.7,null]){
  const out=arrCard(d,fx,{limit:200,dutyFree:true,save:58},'calc.html');
  if(!out.includes('₩105,828~₩125,707'))throw new Error('총액 없음 '+out);
  if(out.includes('별도'))throw new Error('배대지 별도 표시 '+out);
  if(fx&&!out.includes('<b>₩125,707</b>'))throw new Error('비교 바 기준 '+out);
}
"""
    r = subprocess.run(["node", "-e", js, os.path.join(ROOT, "deal.html")], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr


def _us(**kw):
    base = dict(urgency="HOT", score=80, source="6pm", brand="", title="Sweater", brand_tier="", currency="USD",
                price_current=65.6, price_list=328, discount_pct=80, krw_effective=87226,
                total_krw_min=105828.0, total_krw_max=125707.0, coupon_stackable=False, coupon_code="",
                off_season=False, free_gift=False, price_alltime_low=None, expires_at=None,
                signals={}, frontpage=False, url="https://example.com/x", buy_url="", title_kr="")
    base.update(kw)
    return SimpleNamespace(**base)


def test_us_alert_shows_arrival_total():
    text = notify.format_deal(_us())
    assert "$65.60" in text and "한국 도착 약 105,828~125,707원" in text and "87,226" not in text
    assert "한국 도착 약 125,707원" in notify.format_deal(_us(total_krw_min=125707.0))
    # 총액이 없으면 배대지비를 뺀 금액을 도착가처럼 보여 주지 않는다
    assert "한국 도착" not in notify.format_deal(_us(total_krw_min=None, total_krw_max=None))


def test_alert_header_uses_store_name():
    first = lambda src: notify.format_deal(_us(source=src)).split("\n")[0]
    assert "Macy&#x27;s" not in first("laptop:macys_sale") and "Macy's" in first("laptop:macys_sale")
    assert "slickdeals" not in first("slickdeals:woot") and "Woot" in first("slickdeals:woot")
    assert "미국 쇼핑몰" in first("dealsofamerica")

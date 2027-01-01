"""수집기 내부 이름(macys_sale 등)은 판매처 이름으로 보여준다. 글·카드·딜보드·상세 페이지 공통."""
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scraper"))
import deal_writer as W  # noqa: E402
import threads_deal as TD  # noqa: E402

NAMES = {"laptop:macys_sale": "Macy's", "slickdeals:woot": "Woot", "slickdeals:merrell": "Merrell",
         "slickdeals:greatclips": "Great Clips", "slickdeals:shopsimon": "Simon", "shop.simon.com": "Simon",
         "slickdeals:dickssportinggoods": "Dick's", "slickdeals:puma": "PUMA",
         "slickdeals:googlestore": "Google Store", "als.com": "Al's", "nordstromrack.com": "Nordstrom Rack"}
HIDDEN = ["slickdeals:deals", "camelcamelcamel", "laptop:unknown_sale"]


def test_post_and_card_names():
    for src, name in NAMES.items():
        d = {"source": src, "title": "Vince Sweater", "price_current": 10}
        assert (TD.store_name(d), W.facts(d, 1400)["store"]) == (name, name), src
    for src in HIDDEN:
        d = {"source": src, "title": "Vince Sweater", "price_current": 10}
        assert (TD.store_name(d), W.facts(d, 1400)["store"]) == ("미국 쇼핑몰", "미국 쇼핑몰"), src


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
@pytest.mark.parametrize("page,fn", [("web/index.html", "storeName"), ("deal.html", "store")])
def test_web_names(page, fn):
    js = r"""
const src=require('fs').readFileSync(process.argv[1],'utf8'), fn=process.argv[2];
const a=src.indexOf('const STORES='), table=src.slice(a,src.indexOf('};',a)+2);
const b=src.indexOf('function '+fn+'('), body=src.slice(b,src.indexOf('}',src.indexOf('return',b))+1);
const hosts=src.split('\n').find(l=>l.startsWith('const SOURCE_HOSTS'))||'';
const f=new Function(table+'\n'+hosts+'\n'+body+'\nreturn '+fn)();
const [names,hidden]=JSON.parse(process.argv[3]);
for(const [s,n] of Object.entries(names))if(f({source:s})!==n)throw new Error(s+' → '+f({source:s}));
for(const s of hidden)if(f({source:s})!=='')throw new Error(s+' → '+f({source:s}));
"""
    r = subprocess.run(["node", "-e", js, os.path.join(ROOT, page), fn, json.dumps([NAMES, HIDDEN])],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr

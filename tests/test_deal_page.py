import os
import shutil
import subprocess

import pytest

PAGE = os.path.join(os.path.dirname(__file__), "..", "deal.html")


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_priceless_event_deal_makes_no_duty_claim():
    js = """
const src=require('fs').readFileSync(process.argv[1],'utf8');
const cut=n=>{const a=src.indexOf('function '+n+'(');return src.slice(a,src.indexOf('\\n}',a)+2);};
const {judge,arrCard}=new Function('esc',cut('judge')+cut('arrCard')+'return {judge,arrCard};')(x=>x);
const d={price_current:null,price_alltime_low:5};
const j=judge(d,1300), out=j.head+j.points.join('')+arrCard(d,1300,j,'calc.html');
if(/관부가세|면세|최저가/.test(out))throw new Error(out);
"""
    r = subprocess.run(["node", "-e", js, PAGE], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr

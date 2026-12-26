"""딜보드 histChip 의 '추가 하락' 칩 조건 (node 필요)."""
import pathlib, shutil, subprocess, unittest

HTML = (pathlib.Path(__file__).resolve().parents[1] / "web" / "index.html").read_text(encoding="utf-8")

JS = r"""
const assert=require('assert'), esc=s=>s;
const h=(...p)=>p.map((x,i)=>['2026-12-0'+(i+1),x]);
const d=(o)=>Object.assign({price_current:75,history:h(100,100,75,75),title:'Coat'},o);
assert(histChip(d()).includes('추가 하락 -25% (12-03)'));
for(const o of [{stock_status:'out_of_stock'},{watch_price:80},{title:'[세일공지] Sale'},{price_current:70},
                {history:h(75,75,75)},{history:h(78,78,75)}, {history:h(100,75)}])
  assert(!histChip(d(o)).includes('추가 하락'), JSON.stringify(o));
"""


@unittest.skipUnless(shutil.which("node"), "node 없음")
class HistChip(unittest.TestCase):
    def test_drop_chip(self):
        start = HTML.index("function histChip(d){")
        fn = HTML[start:HTML.index("function eventPct(d)")]
        r = subprocess.run(["node", "-"], input=fn + JS, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()

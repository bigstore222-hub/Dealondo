"""딜보드 원화 표시·가격대 필터는 도착 총액(상한) 기준 (node 필요)."""
import pathlib, shutil, subprocess, unittest

HTML = (pathlib.Path(__file__).resolve().parents[1] / "web" / "index.html").read_text(encoding="utf-8")


def line(prefix):
    return next(ln for ln in HTML.splitlines() if ln.startswith(prefix))


JS = r"""
const assert=require('assert'), esc=s=>s, fxNote=()=>'', dutyFree=()=>true;
const isJP=d=>d.country==='JP', fmtKRW=v=>'₩'+v.toLocaleString('en-US');
const d={krw_effective:87226,total_krw_min:105828,total_krw_max:125707,cost_basis:'category_default'};
price='5-10'; assert(!inPrice(d));
price='10-30'; assert(inPrice(d));
price='5-10'; assert(inPrice({krw_effective:87226}));  // 총액이 없으면 체감가
const a=krwLine(d);
assert(a.includes('한국 도착 약 <b>₩105,828~₩125,707</b>'), a);
assert(a.includes('배대지비 포함 · 분류 평균 무게 기준'), a);
assert(!a.includes('87,226') && !a.includes('체감가'), a);
const one=krwLine({...d,total_krw_min:125707});
assert(one.includes('<b>₩125,707</b>'), one);
const jp=krwLine({...d,country:'JP',cost_basis:'',signals:{jp_ship_note:'일본 직배송비 포함'}});
assert(jp.includes('일본 직배송비 포함') && !jp.includes('배대지비'), jp);
const old=krwLine({krw_effective:87226});
assert(old.includes('87,226') && old.includes('체감가') && old.includes('배대지비 별도'), old);
assert.strictEqual(krwLine({}), '');
"""


@unittest.skipUnless(shutil.which("node"), "node 없음")
class ArrivalTotal(unittest.TestCase):
    def test_total_is_shown_and_filtered(self):
        start = HTML.index("function krwLine(d){")
        fns = "\n".join([
            "let price='ALL';", line("const PRICE="), line("function inPrice(d)"), line("function totalKRW(d)"),
            line("const BASIS="), HTML[start:HTML.index("// 판정 근거 한 줄", start)],
        ])
        r = subprocess.run(["node", "-"], input=fns + JS, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()

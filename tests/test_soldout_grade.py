"""딜보드: 품절 딜은 급처·핫딜 등급을 보여 주지도, 등급 필터에 걸리지도 않는다 (node 필요)."""
import pathlib, shutil, subprocess, unittest

HTML = (pathlib.Path(__file__).resolve().parents[1] / "web" / "index.html").read_text(encoding="utf-8")

JS = r"""
const assert=require('assert');
assert.strictEqual(gradeOf({urgency:'FLASH',stock_status:'out_of_stock'}),'');
assert.strictEqual(gradeOf({urgency:'FLASH',stock_status:'low'}),'FLASH');
assert.strictEqual(gradeOf({urgency:'HOT'}),'HOT');
"""


@unittest.skipUnless(shutil.which("node"), "node 없음")
class SoldOutGrade(unittest.TestCase):
    def test_grade_of(self):
        start = HTML.index("function gradeOf(d)")
        fn = HTML[start:HTML.index("\n", start)]
        r = subprocess.run(["node", "-"], input=fn + JS, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_render_uses_it(self):
        self.assertIn("gradeOf(d)===filter", HTML)
        self.assertIn("${soldOut?'':`<span class=\"chip temp ", HTML)


if __name__ == "__main__":
    unittest.main()

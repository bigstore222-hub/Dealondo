// Python↔JS 패리티 테스트의 JS 쪽: stdin 으로 받은 케이스 배열에 curation.mjs 의 공용 판정을 돌려 JSON 으로 낸다.
// 사용: node parity_js.mjs <curation.mjs 경로> < cases.json
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const C = await import(pathToFileURL(process.argv[2]).href);
const cases = JSON.parse(readFileSync(0, "utf8"));
const out = cases.map((c) => {
  const item = {
    title: c.title, brand: c.brand, source: c.source, sdCat: c.sd_cat,
    store: c.source.includes(".") ? c.source : "", price: c.price, offPct: c.cut,
  };
  const cat = C.inferCategory(item);
  return {
    brand: C.brandLookup(c.title)[0],
    tech: C.techBrand(c.title),
    category: cat,
    depth: C.depthScore(c.cut, cat),
    excluded_h6: (C.exclusion(item) || "").startsWith("H6"),
    excluded_volt: (C.exclusion(item) || "").startsWith("H7"),
  };
});
process.stdout.write(JSON.stringify(out));

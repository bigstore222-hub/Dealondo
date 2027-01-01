"""
노트북 수집기 (설계 dealondo-landed-judge 4-5) — 서버에서 막히는 세일 페이지를 노트북의 ego lite 로 읽는다.

지키는 것(바꾸지 말 것):
  - robots.txt 를 먼저 브라우저로 받아 '*' 기준으로 허용될 때만 페이지를 연다. 못 받으면 그 회차는 건너뛴다.
  - 페이지에 captcha / Access Denied / Just a moment 등이 보이면 그 사이트는 건너뛰고 status "blocked" 로 남긴다.
    풀거나 다시 시도하지 않는다. 프록시·UA 위장도 쓰지 않는다.
  - 시작할 때 0~5분, 사이트 사이 1~3분 무작위로 쉬고, 사이트별 min_interval_min 이 안 지났으면 건너뛴다.
  - 로그인하지 않은 전용 ego lite 프로필만 쓴다(--profile).

결과: <drop>/<사이트>-<시각>.json (.tmp 로 쓴 뒤 이름 변경) · 생존 파일 <drop>/_heartbeat/<호스트>.json
사용: python collect_blocked.py --drop \\\\NAS\\laptop-drop --profile <프로필 id> [--no-wait] [--only macys_sale] [--probe]
      자세한 설치·등록은 README.md
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.robotparser
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
SITES_PATH = os.path.join(HERE, "sites.json")
STATE_PATH = os.path.join(HERE, "state.json")          # 사이트별 마지막 실행 시각(커밋하지 않음)
SPACE_NAME = "dealondo-collect"
MARK = "@@DEALONDO@@"
BLOCK_RE = re.compile(r"captcha|access denied|just a moment|verify you are (a )?human|are you a (human|robot)|"
                      r"unusual activity|pardon our interruption|request unsuccessful", re.I)
MAX_ITEMS, MAX_TITLE, MAX_URL = 500, 300, 500
SHOPIFY_PAGES = 4
START_JITTER_SEC = 5 * 60   # 30분 주기보다 충분히 짧아야 한 회차가 다음 회차를 밀어내지 않는다
CARD_WAIT_SEC = 20          # 상품 카드가 늦게 그려지는 경우 기다리는 상한(다시 요청하지 않는다)
PRICE_RE = re.compile(r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# ego lite 호출 — 스크립트를 .mjs 로 쓰고 `ego-browser nodejs -e "await import('file:///…')"` 로 실행한다
# (PowerShell 5.1 이 따옴표를 깨뜨리므로 파일 방식만 쓴다: ego-browser 스킬 문서)
# ---------------------------------------------------------------------------
_PAGE_JS = r"""
const cfg = __CFG__;
const task = await taskSpace(cfg.space, cfg.profileId ? { profileId: cfg.profileId } : {});
const page = (await task.pages())[0] ?? (await task.newPage());
const out = { ok: true };
try {
  await page.goto(cfg.url, { timeout: 45000, waitUntil: "domcontentloaded" });
  await page.waitForTimeout(cfg.settleMs);
  const cards = cfg.extract && typeof cfg.extract === "object" ? cfg.extract.list_selector : null;
  for (let i = 0; cards && i < cfg.cardWaitSec; i++) {
    if (await page.evaluate((q) => document.querySelectorAll(q).length, cards)) break;
    await page.waitForTimeout(1000);
  }
  out.title = await page.title();
  out.data = await page.evaluate((args) => {
    const text = (document.body?.innerText || "").slice(0, 20000);
    if (args.mode === "text") return { text };
    // Shopify 공개 목록(products.json): NAS 가 쓰는 칸만 남긴다(sources_shopify._to_deal)
    if (args.mode === "shopify") {
      let data = null;
      try { data = JSON.parse((document.querySelector("pre") || document.body).innerText); } catch (e) {}
      const products = data?.products?.map((p) => ({
        title: p.title, handle: p.handle, tags: p.tags, vendor: p.vendor, images: (p.images || []).slice(0, 1).map((i) => ({ src: i.src })),
        variants: (p.variants || []).map((v) => ({ price: v.price, compare_at_price: v.compare_at_price, available: v.available })) }));
      return { text: data ? "" : text, products };
    }
    const products = [];
    const walk = (x) => {
      if (Array.isArray(x)) return x.forEach(walk);
      if (!x || typeof x !== "object") return;
      const t = x["@type"];
      if (t === "Product" || (Array.isArray(t) && t.includes("Product"))) products.push(x);
      if (x["@graph"]) walk(x["@graph"]);
      if (x.itemListElement) walk(x.itemListElement);
      if (x.item) walk(x.item);
    };
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
      try { walk(JSON.parse(s.textContent)); } catch (e) {}
    }
    const items = products.map((p) => {
      const offers = Array.isArray(p.offers) ? p.offers[0] : (p.offers || {});
      const specs = Array.isArray(offers?.priceSpecification) ? offers.priceSpecification : [];
      const strike = specs.find((s) => /Strikethrough|ListPrice/.test(String(s.priceType || "")));
      return { title: p.name, url: offers?.url || p.url, price: offers?.price ?? offers?.lowPrice,
               list_price: strike?.price, model_code: p.mpn || p.gtin13 || p.gtin12 || "" };
    });
    const sel = args.extract && typeof args.extract === "object" ? args.extract : null;
    if (sel && sel.list_selector) {
      const pick = (root, q) => (q ? root.querySelector(q) : null);
      for (const n of document.querySelectorAll(sel.list_selector)) {
        const f = sel.fields || {};
        const a = pick(n, f.url) || n.querySelector("a[href]");
        items.push({ title: pick(n, f.title)?.textContent?.trim(), url: a?.href,
                     price: pick(n, f.price)?.textContent, list_price: pick(n, f.list_price)?.textContent,
                     model_code: "" });
      }
    }
    // 메이시스는 JSON-LD 목록이 없다 → 상품 카드의 글자에서 읽는다(할인 표시 없는 카드는 가격이 비어 clean_items 가 버린다)
    if (args.extract === "macys") {
      for (const b of document.querySelectorAll('[class*="product-brand"]')) {
        const li = b.closest("li"); if (!li) continue;
        const t = (li.textContent || "").replace(/\s+/g, " ");
        const cur = t.match(/\$([\d.,]+)(?:\s*-\s*\$[\d.,]+)?\s*\((\d+)(\s*-\s*\d+)?% off\)/);
        const prev = t.match(/Previous price (?:range from )?\$([\d.,]+)/);
        const name = li.querySelector('.brand-and-name')?.getAttribute("title") || "";
        // 정가가 화면에 없으면 판매가÷(1−할인율)로 역산한다(몇 달러 오차 가능). 범위 표시는 짝이 안 맞아 역산하지 않는다.
        const pct = Number(cur?.[2]);
        const calc = cur && !cur[3] && pct > 0 && pct < 100 ? (Number(cur[1].replace(/,/g, "")) / (1 - pct / 100)).toFixed(2) : undefined;
        items.push({ title: `${b.textContent.trim()} ${name}`, url: li.querySelector('a[href*="/shop/product"]')?.href,
                     price: cur?.[1], list_price: prev?.[1] ?? calc, model_code: "" });
      }
    }
    // 슬릭딜 핫딜 게시판(허용 경로): 제목 링크의 data-* 에 판매가·정가, 행 안에 추천 점수·등록일이 있다
    if (args.extract === "sdforum") {
      for (const a of document.querySelectorAll('a[id^="thread_title_"]')) {
        const row = a.closest("tr"); if (!row) continue;
        const vote = row.querySelector('img[alt*="Score:"]')?.getAttribute("alt") || "";
        items.push({ title: a.textContent.trim(), url: a.href, price: a.dataset.finalPrice, list_price: a.dataset.listPrice,
                     model_code: "", expired: a.dataset.isExpired === "1", score: Number(vote.match(/Score:\s*(-?\d+)/)?.[1] ?? NaN),
                     posted: row.querySelector('[id^="td_postdate_"]')?.textContent.trim() });
      }
    }
    return { text, items, jsonld: document.querySelectorAll('script[type="application/ld+json"]').length };
  }, { mode: cfg.mode, extract: cfg.extract });
} catch (e) {
  out.ok = false; out.error = String(e && e.message || e).slice(0, 300);
}
await task.finish({ keep: [] });
console.log(cfg.mark + JSON.stringify(out));
"""


def ego_open(url: str, profile: str, mode: str = "page", extract=None, settle_ms: int = 4000) -> dict:
    """ego lite 로 url 을 열어 {ok, title, data:{text, items, jsonld}} 를 돌려준다."""
    cfg = {"space": SPACE_NAME, "profileId": profile or None, "url": url, "mode": mode, "extract": extract,
           "settleMs": settle_ms, "cardWaitSec": CARD_WAIT_SEC, "mark": MARK}
    fd, path = tempfile.mkstemp(suffix=".mjs", prefix="dealondo-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(_PAGE_JS.replace("__CFG__", json.dumps(cfg)))
    try:
        uri = "file:///" + path.replace("\\", "/").lstrip("/")
        r = subprocess.run(["ego-browser", "nodejs", "-e", f"await import('{uri}')"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=180)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    for line in ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines():
        i = line.find(MARK)                      # ego-browser 는 console 출력을 stderr 로 낸다(버전에 따라 다를 수 있어 둘 다 본다)
        if i >= 0:
            return json.loads(line[i + len(MARK):])
    return {"ok": False, "error": f"ego-browser 출력 없음(종료 {r.returncode}): {(r.stderr or r.stdout)[-300:]}"}


# ---------------------------------------------------------------------------
# 판단 함수(테스트 대상)
# ---------------------------------------------------------------------------
def robots_allows(robots_text: str, url: str) -> bool:
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(robots_text.splitlines())
    return rp.can_fetch("*", url)


def looks_blocked(title: str, text: str) -> bool:
    return bool(BLOCK_RE.search(title or "") or BLOCK_RE.search((text or "")[:5000]))


def _price(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) if v > 0 else None
    if "%" in str(v) and "$" not in str(v):   # "Up to 50% Off" 의 50 은 가격이 아니다
        return None
    m = PRICE_RE.search(str(v or "").replace("\u00a0", " "))
    return float(m.group(1).replace(",", "")) if m and float(m.group(1).replace(",", "")) > 0 else None


def clean_items(raw: list, domain: str) -> list:
    """NAS 검증(sources.validate_inbox)을 통과할 항목만 남긴다: https·허용 도메인·길이·가격."""
    out, seen = [], set()
    for it in raw or []:
        title = re.sub(r"\s+", " ", str(it.get("title") or "")).strip()[:MAX_TITLE]
        # 추적용 쿼리(cm_sp, attrsrc 등)를 떼야 같은 상품이 한 번만 남는다. 메이시스 상품 번호 ID 만 남긴다.
        u = urlparse(str(it.get("url") or "").strip())
        url = u._replace(query="&".join(q for q in u.query.split("&") if q.startswith("ID=")), fragment="").geturl()
        host = (urlparse(url).hostname or "").lower()
        price = _price(it.get("price"))
        if not title or price is None or len(url) > MAX_URL or urlparse(url).scheme != "https":
            continue
        if not (host == domain or host.endswith("." + domain)) or url in seen:
            continue
        seen.add(url)
        lp = _price(it.get("list_price"))
        mc = str(it.get("model_code") or "").strip()[:64]
        out.append({"title": title, "url": url, "price_usd": price,
                    "list_price_usd": lp if lp and lp > price else None, **({"model_code": mc} if mc else {})})
        if len(out) >= MAX_ITEMS:
            break
    return out


def hot_only(raw: list, min_score: int, today=None) -> list:
    """게시판 글 중 추천 점수 min_score 이상, 만료 아님, 등록이 오늘·어제(미국 태평양)인 것만.
    목록이 '마지막 댓글' 순이라 며칠 지난 글이 섞인다 → 점수·날짜를 못 읽은 글도 버린다."""
    today = today or (datetime.now(timezone.utc) - timedelta(hours=8)).date()
    out = []
    for it in raw or []:
        score, posted = it.get("score"), str(it.get("posted") or "")
        if it.get("expired") or not isinstance(score, (int, float)) or not score >= min_score:
            continue
        m = re.match(r"(\d{2}-\d{2}-\d{4})", posted)
        if not posted.startswith(("Today", "Yesterday")):
            if not m or datetime.strptime(m.group(1), "%m-%d-%Y").date() < today - timedelta(days=1):
                continue
        out.append(it)
    return out


def due(site: dict, state: dict, now: float) -> bool:
    last = state.get(site["name"], 0)
    return now - last >= float(site.get("min_interval_min", 30)) * 60


def write_atomic(folder: str, name: str, doc: dict) -> str:
    os.makedirs(folder, exist_ok=True)
    final = os.path.join(folder, name)
    tmp = final + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    os.replace(tmp, final)
    return final


# ---------------------------------------------------------------------------
def collect_site(site: dict, profile: str, opener=ego_open) -> dict:
    """사이트 하나 → 결과 문서 {source, collected_at, status, items} (+ 로그용 note)."""
    doc = {"source": site["name"], "collected_at": now_iso(), "status": "ok", "items": []}
    p = urlparse(site["url"])
    rb = opener(f"{p.scheme}://{p.netloc}/robots.txt", profile, mode="text", settle_ms=500)
    rtext = ((rb.get("data") or {}).get("text") or "") if rb.get("ok") else ""
    if not rb.get("ok") or looks_blocked(rb.get("title", ""), rtext):
        doc.update(status="blocked", note=f"robots.txt 확인 불가: {rb.get('error') or rb.get('title')}")
        return doc
    if not robots_allows(rtext, site["url"]):
        doc.update(status="blocked", note="robots.txt 금지")
        return doc
    pg = opener(site["url"], profile, extract=site.get("extract"))
    data = pg.get("data") or {}
    if not pg.get("ok") or looks_blocked(pg.get("title", ""), data.get("text", "")):
        doc.update(status="blocked", note=f"차단·챌린지 화면 또는 오류: {pg.get('error') or pg.get('title')}")
        return doc
    raw = data.get("items")
    if site.get("extract") == "sdforum":
        raw = hot_only(raw, int(site.get("min_score", 8)))
    doc["items"] = clean_items(raw, site["domain"])
    doc["note"] = f"JSON-LD {data.get('jsonld', 0)}개, 항목 {len(data.get('items') or [])}→{len(doc['items'])}"
    if not doc["items"]:                                  # 다음에 원인을 볼 수 있게 화면 제목·앞부분을 로그에 남긴다
        head = re.sub(r"\s+", " ", data.get("text") or "")[:200]
        doc["note"] += f" · 제목 {pg.get('title', '')!r} · 본문 {head!r}"
    return doc


def collect_shopify(site: dict, profile: str, opener=ego_open, pause=time.sleep) -> dict:
    """Shopify 상품 목록 → {status, products, note}. 확인 화면이 남아 있으면 그 회차는 건너뛴다(풀지 않는다)."""
    doc = {"status": "ok", "products": []}
    p = urlparse(site["url"])
    rb = opener(f"{p.scheme}://{p.netloc}/robots.txt", profile, mode="text", settle_ms=500)
    rtext = ((rb.get("data") or {}).get("text") or "") if rb.get("ok") else ""
    if not rb.get("ok") or looks_blocked(rb.get("title", ""), rtext) or not robots_allows(rtext, site["url"]):
        doc.update(status="blocked", note="robots.txt 확인 불가 또는 금지")
        return doc
    for page in range(1, SHOPIFY_PAGES + 1):
        if page > 1:
            pause(5)
        pg = opener(f"{site['url']}&page={page}", profile, mode="shopify", settle_ms=8000)
        got = (pg.get("data") or {}).get("products")
        if got is None:                                   # JSON 이 아니다 = 확인 화면·오류
            if page == 1:
                doc.update(status="blocked", note=f"목록 대신 다른 화면: {pg.get('error') or pg.get('title')}")
            break
        doc["products"] += got
        if len(got) < 250:
            break
    doc["note"] = doc.get("note") or f"상품 {len(doc['products'])}개"
    return doc


def heartbeat(drop: str) -> None:
    host = re.sub(r"[^A-Za-z0-9_-]", "_", socket.gethostname()) or "laptop"
    write_atomic(os.path.join(drop, "_heartbeat"), f"{host}.json", {"host": host, "laptop_time": now_iso()})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="딜온도 노트북 수집기")
    ap.add_argument("--drop", required=True, help=r"NAS 공유 폴더(예: \\NAS\laptop-drop)")
    ap.add_argument("--profile", default="", help="로그인하지 않은 전용 ego lite 프로필 id")
    ap.add_argument("--no-wait", action="store_true", help="시작·사이트 사이 무작위 대기 생략(수동 점검용)")
    ap.add_argument("--only", default="", help="이 이름의 사이트만")
    ap.add_argument("--probe", action="store_true", help="결과를 NAS 에 쓰지 않고 화면에만 출력(셀렉터 작성용)")
    a = ap.parse_args(argv)

    with open(SITES_PATH, encoding="utf-8") as f:
        sites = [s for s in json.load(f)["sites"] if not a.only or s["name"] == a.only]
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}

    if not a.no_wait:
        time.sleep(random.uniform(0, START_JITTER_SEC))
    if not a.probe:
        heartbeat(a.drop)
    first = True
    for site in sites:
        if not a.probe and not due(site, state, time.time()):
            print(f"[{site['name']}] 간격 미달 → 건너뜀")
            continue
        if not first and not a.no_wait:
            time.sleep(random.uniform(60, 180))
        first = False
        shop = site.get("extract") == "shopify"
        doc = collect_shopify(site, a.profile) if shop else collect_site(site, a.profile)
        rows = doc["products" if shop else "items"]
        print(f"[{site['name']}] {doc['status']} · {doc.get('note', '')} · 항목 {len(rows)}")
        if a.probe:
            print(json.dumps(rows[:3], ensure_ascii=False, indent=1)[:2000])
            continue
        doc.pop("note", None)
        if shop:                                          # NAS sources_shopify 가 읽는 자리
            if rows:
                write_atomic(os.path.join(a.drop, "shopify"), f"{site['domain']}.json",
                             {"at": now_iso(), "domain": site["domain"], "products": rows})
        else:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            write_atomic(a.drop, f"{site['name']}-{stamp}.json", doc)
        state[site["name"]] = time.time()
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f)
    return 0


if __name__ == "__main__":
    sys.exit(main())

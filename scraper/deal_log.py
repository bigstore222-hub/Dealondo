"""
딜 로그 — 수집한 모든 딜을 지우지 않고 쌓는다(radar.db 의 deal_log · deal_obs 테이블).

왜: deals.json 은 매번 덮어쓰는 '현재 보드'이고, price_history 는 가격 숫자뿐이다. 제목·브랜드·카테고리·점수·등급·
    추천 수·탈락 사유를 딜 단위로 쌓아야 "이런 딜은 얼마나 오래 가나", "추천이 이만큼 붙으면 HOT 이 되나",
    "평소가 대비 지금이 최저인가" 같은 판정과 통계(케파·낙타류 서비스)를 만들 수 있다.

  deal_log  딜 1건 = 1행(deal_key 는 store.deal_key 와 같다). 처음 본 시각·마지막 본 시각·가격 범위·점수 최고치 등을 갱신한다.
  deal_obs  관측 기록(가격·점수·등급·추천 수 중 하나라도 바뀐 때만 1행 추가) — 시간에 따른 변화를 본다.

사용:
  scheduler 가 매 사이클 log_deals(con, scored) 를 부른다(실패해도 수집은 계속).
  과거 데이터 채우기(한 번): python deal_log.py --backfill [--db 경로]   — 멱등에 가까워 여러 번 돌려도 된다.
"""
from __future__ import annotations

import argparse, hashlib, json, os, re, sqlite3, subprocess, sys
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)

DDL = """
CREATE TABLE IF NOT EXISTS deal_log (
    deal_key      TEXT PRIMARY KEY,
    source        TEXT, url TEXT, title TEXT, brand TEXT, category TEXT, country TEXT, currency TEXT, image TEXT,
    price_first   REAL, price_last REAL, price_min REAL, price_max REAL, price_list_max REAL,
    discount_last REAL,
    score_last    INTEGER, score_max INTEGER, urgency_last TEXT, urgency_best TEXT,
    hard_pass     INTEGER, reject_reason TEXT,
    votes_max     INTEGER, frontpage INTEGER,
    first_seen    TEXT, last_seen TEXT, seen_count INTEGER DEFAULT 1,
    stage         TEXT,          -- published / scored / hard_reject / prefilter_drop / notified
    origin        TEXT,          -- live / git / notified / prefilter / json
    extra         TEXT,          -- JSON: signals·score_breakdown 등
    -- 한국 도착 총액 판정(설계 dealondo-landed-judge). 기존 DB 는 ensure() 가 ALTER 로 채운다.
    model_code TEXT, model_code_source TEXT, v2_publish INTEGER, pass_reason TEXT, reject_code TEXT, rules_version TEXT
);
CREATE INDEX IF NOT EXISTS idx_dl_first ON deal_log(first_seen);
CREATE INDEX IF NOT EXISTS idx_dl_src   ON deal_log(source);
CREATE TABLE IF NOT EXISTS deal_obs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deal_key TEXT, at TEXT, price REAL, score INTEGER, urgency TEXT, votes INTEGER, origin TEXT
);
CREATE INDEX IF NOT EXISTS idx_do_key ON deal_obs(deal_key, at);
"""

_RANK = {"": 0, None: 0, "STEADY": 1, "HOT": 2, "FLASH": 3}


_ADDED_COLUMNS = ("model_code", "model_code_source", "v2_publish", "pass_reason", "reject_code", "rules_version")


def ensure(con: sqlite3.Connection) -> None:
    con.executescript(DDL)
    have = {r[1] for r in con.execute("PRAGMA table_info(deal_log)")}
    for col in _ADDED_COLUMNS:
        if col not in have:
            con.execute(f"ALTER TABLE deal_log ADD COLUMN {col} {'INTEGER' if col == 'v2_publish' else 'TEXT'}")


def key_for(url: str, source: str, title: str) -> str:
    """딜 식별자의 유일한 구현(store.deal_key·deal_watch 가 이걸 부른다). 추적 파라미터(쿼리)는 뺀다.
    경로에 영문·숫자가 없는 주소(홈페이지·'https://www.macys.com/)' 같은 메일 링크)는 같은 주소에
    서로 다른 세일 공지가 올라오므로 제목을 키에 넣어 구분한다(12/14 백업: 이 때문에 한 키에 가격이 30/35/50 으로 섞였다)."""
    url = url or ""
    base = url.split("?")[0].rstrip("/")
    if not base:
        base = f"{source}:{title}"
    elif not re.search(r"[A-Za-z0-9]", urlsplit(url).path):
        norm = re.sub(r"\s+", " ", (title or "").lower()).strip()
        base = f"{base}|{norm}"
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


_key = key_for


def _row(d: dict) -> dict:
    """dict(Deal 필드 또는 deals.json 항목) → deal_log 행 값."""
    g = d.get
    stage = ("published" if g("urgency") else ("hard_reject" if g("passed_hard_filter") is False and g("reject_reason")
                                              else "scored"))
    extra = {k: g(k) for k in ("signals", "score_breakdown", "krw_effective", "coupon_code", "rating", "review_count",
                               "free_gift", "stock_status", "posted_at", "expires_at") if g(k) not in (None, "", {}, [])}
    return dict(
        deal_key=_key(g("url") or "", g("source") or "", g("title") or ""), source=g("source"), url=g("url"),
        title=g("title"), brand=g("brand"), category=g("category"), country=g("country") or "US",
        currency=g("currency") or "USD", image=g("image"), price=g("price_current"), price_list=g("price_list"),
        discount=g("discount_pct"), score=g("score"), urgency=g("urgency") or "",
        hard_pass=None if g("passed_hard_filter") is None else int(bool(g("passed_hard_filter"))),
        reject_reason=g("reject_reason") or "", votes=g("community_votes"), frontpage=int(bool(g("frontpage"))),
        stage=stage, extra=json.dumps(extra, ensure_ascii=False, default=str) if extra else None,
        # 한국 도착 총액 판정(filter_engine.judge_all). 판정 전 딜·백필 행은 None → 기존 값 유지
        model_code=g("model_code") or None, model_code_source=g("model_code_source") or None,
        v2_publish=None if g("v2_publish") is None else int(bool(g("v2_publish"))),
        pass_reason=g("pass_reason") if g("rules_version") else None,
        reject_code=g("reject_code") if g("rules_version") else None, rules_version=g("rules_version") or None)


_UPSERT = """
INSERT INTO deal_log(deal_key, source, url, title, brand, category, country, currency, image,
    price_first, price_last, price_min, price_max, price_list_max, discount_last, score_last, score_max,
    urgency_last, urgency_best, hard_pass, reject_reason, votes_max, frontpage, first_seen, last_seen,
    seen_count, stage, origin, extra, model_code, model_code_source, v2_publish, pass_reason, reject_code, rules_version)
VALUES (:deal_key,:source,:url,:title,:brand,:category,:country,:currency,:image,
    :price,:price,:price,:price,:price_list,:discount,:score,:score,
    :urgency,:urgency,:hard_pass,:reject_reason,:votes,:frontpage,:at,:at,1,:stage,:origin,:extra,
    :model_code,:model_code_source,:v2_publish,:pass_reason,:reject_code,:rules_version)
ON CONFLICT(deal_key) DO UPDATE SET
    title=COALESCE(NULLIF(excluded.title,''), title), brand=COALESCE(NULLIF(excluded.brand,''), brand),
    category=COALESCE(NULLIF(excluded.category,''), category), image=COALESCE(NULLIF(excluded.image,''), image),
    price_first=CASE WHEN excluded.first_seen < first_seen OR price_first IS NULL THEN excluded.price_first ELSE price_first END,
    price_last=CASE WHEN excluded.last_seen >= last_seen AND excluded.price_last IS NOT NULL THEN excluded.price_last ELSE price_last END,
    price_min=MIN(COALESCE(price_min, excluded.price_min), COALESCE(excluded.price_min, price_min)),
    price_max=MAX(COALESCE(price_max, excluded.price_max), COALESCE(excluded.price_max, price_max)),
    price_list_max=MAX(COALESCE(price_list_max, excluded.price_list_max), COALESCE(excluded.price_list_max, price_list_max)),
    discount_last=CASE WHEN excluded.last_seen >= last_seen AND excluded.discount_last IS NOT NULL THEN excluded.discount_last ELSE discount_last END,
    score_last=CASE WHEN excluded.last_seen >= last_seen AND excluded.score_last IS NOT NULL THEN excluded.score_last ELSE score_last END,
    score_max=MAX(COALESCE(score_max, excluded.score_max), COALESCE(excluded.score_max, score_max)),
    urgency_last=CASE WHEN excluded.last_seen >= last_seen THEN excluded.urgency_last ELSE urgency_last END,
    urgency_best=CASE WHEN :rank_new > :rank_old THEN excluded.urgency_best ELSE urgency_best END,
    hard_pass=CASE WHEN excluded.last_seen >= last_seen AND excluded.hard_pass IS NOT NULL THEN excluded.hard_pass ELSE hard_pass END,
    reject_reason=CASE WHEN excluded.last_seen >= last_seen THEN excluded.reject_reason ELSE reject_reason END,
    votes_max=MAX(COALESCE(votes_max, excluded.votes_max), COALESCE(excluded.votes_max, votes_max)),
    frontpage=MAX(COALESCE(frontpage,0), COALESCE(excluded.frontpage,0)),
    first_seen=MIN(first_seen, excluded.first_seen), last_seen=MAX(last_seen, excluded.last_seen),
    seen_count=seen_count+1,
    stage=CASE WHEN excluded.last_seen >= last_seen THEN excluded.stage ELSE stage END,
    extra=COALESCE(excluded.extra, extra),
    model_code=COALESCE(excluded.model_code, model_code),
    model_code_source=COALESCE(excluded.model_code_source, model_code_source),
    v2_publish=CASE WHEN excluded.last_seen >= last_seen AND excluded.rules_version IS NOT NULL THEN excluded.v2_publish ELSE v2_publish END,
    pass_reason=CASE WHEN excluded.last_seen >= last_seen AND excluded.rules_version IS NOT NULL THEN excluded.pass_reason ELSE pass_reason END,
    reject_code=CASE WHEN excluded.last_seen >= last_seen AND excluded.rules_version IS NOT NULL THEN excluded.reject_code ELSE reject_code END,
    rules_version=CASE WHEN excluded.last_seen >= last_seen AND excluded.rules_version IS NOT NULL THEN excluded.rules_version ELSE rules_version END
"""


def _put(con: sqlite3.Connection, r: dict, at: str, origin: str) -> None:
    r = dict(r, at=at, origin=origin)
    old = con.execute("SELECT urgency_best FROM deal_log WHERE deal_key=?", (r["deal_key"],)).fetchone()
    r["rank_new"], r["rank_old"] = _RANK.get(r["urgency"], 0), _RANK.get(old[0] if old else "", 0)
    con.execute(_UPSERT, r)
    last = con.execute("SELECT price, score, urgency, votes, origin FROM deal_obs WHERE deal_key=? ORDER BY at DESC, id DESC LIMIT 1",
                       (r["deal_key"],)).fetchone()
    cur = (r["price"], r["score"], r["urgency"], r["votes"])
    # 값이 바뀌었을 때만 쌓는다. 다만 백필(git 등) 뒤 처음 실수집한 딜은 바뀐 게 없어도 live 행을 1개 남긴다(배지 조건)
    if last is None or tuple(last[:4]) != cur or (origin == "live" and last[4] != "live"):
        con.execute("INSERT INTO deal_obs(deal_key, at, price, score, urgency, votes, origin) VALUES (?,?,?,?,?,?,?)",
                    (r["deal_key"], at, *cur, origin))


def log_deals(con: sqlite3.Connection, deals: list) -> int:
    """scheduler 가 점수까지 매긴 모든 딜(발행 여부 무관)을 쌓는다. 실패해도 예외를 밖으로 내지 않는다."""
    try:
        ensure(con)
        now = datetime.now(timezone.utc).isoformat()
        n = 0
        for d in deals:
            dd = d if isinstance(d, dict) else d.__dict__
            _put(con, _row(dd), now, "live")
            n += 1
        con.commit()
        return n
    except Exception as e:                       # 수집을 막지 않는다
        print(f"[딜로그] 기록 오류: {type(e).__name__}: {e}")
        try:                                     # 조용히 사라지지 않게 회차 기록에 남긴다(source_run 은 store.SCHEMA)
            con.rollback()
            con.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error) VALUES (?,?,?,?,?)",
                        ("deal_log", datetime.now(timezone.utc).isoformat(timespec="seconds"), 0, 0,
                         f"{type(e).__name__}: {e}"[:300]))
            con.commit()
        except Exception:
            pass
        return 0


# ── 관측 최저 배지(설계 G4) ───────────────────────────────────────────────────
BADGE_MIN_OBS = 3          # N = seen_count(수집 회차마다 다시 본 것도 1회)
BADGE_MIN_DAYS = 14        # D = first_seen 부터 지금까지 일수(KST 날짜 기준)
KST = timezone(timedelta(hours=9))
BADGE_SHORT = "이력 부족"


def badge_for(con: sqlite3.Connection, deal_key: str, current_price, now: datetime | None = None) -> tuple:
    """(badge, n). 지난 회차까지의 deal_log 로 판정한다(이번 회차 기록 전에 부른다).
    N≥3·D≥14·실수집(live) 관측 1개 이상·현재가 ≤ 관측 최저가 → '관측 최저 (YYYY-MM-DD 이후 d일 중)' (d = 관측 기간 일수; 수집 횟수는 날짜 수로 읽혀 오해돼 쓰지 않는다)
    단, 관측 기간 내내 가격이 같았던 딜(price_max ≤ price_min)은 현재가가 그보다 내려갔을 때만 단다 —
    몇 달째 같은 값인 상시 딜이 '최저'로 보이지 않게(2026-12-10 작성자 결정).
    N·D·실수집 중 하나라도 모자라면 '이력 부족', 이력은 충분한데 최저가가 아니면 ''."""
    import product_id
    keys = product_id.sibling_keys(con, deal_key)       # 같은 상품의 다른 글·수집원까지 한 이력으로 본다
    ph = ",".join("?" * len(keys))
    r = con.execute(f"SELECT SUM(seen_count), MIN(first_seen), MIN(price_min), MAX(price_max) FROM deal_log "
                    f"WHERE deal_key IN ({ph})", keys).fetchone()
    if not r or r[1] is None:
        return BADGE_SHORT, 0
    n, first, pmin, pmax = int(r[0] or 0), r[1], r[2], r[3]
    try:
        first_kst = datetime.fromisoformat(first).astimezone(KST)
    except (TypeError, ValueError):
        return BADGE_SHORT, n
    days = ((now or datetime.now(timezone.utc)).astimezone(KST).date() - first_kst.date()).days
    live = con.execute(f"SELECT 1 FROM deal_obs WHERE deal_key IN ({ph}) AND origin='live' LIMIT 1", keys).fetchone()
    if n < BADGE_MIN_OBS or days < BADGE_MIN_DAYS or not live:
        return BADGE_SHORT, n
    varied = pmin is not None and pmax is not None and pmax > pmin
    if current_price is not None and pmin is not None and (current_price < pmin or (current_price <= pmin and varied)):
        return f"관측 최저 ({first_kst:%Y-%m-%d} 이후 {days}일 중)", n
    return "", n


# ── 과거 데이터 채우기 ────────────────────────────────────────────────────────
def _git(*a: str) -> str:
    return subprocess.run(["git", "-C", ROOT, *a], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout


def _load(txt: str) -> list:
    try:
        d = json.loads(txt)
    except Exception:
        return []
    return d if isinstance(d, list) else (d.get("deals") or [])


def backfill_git(con, repo: str | None = None, origin: str = "git") -> tuple[int, int]:
    """deals.json 의 git 커밋 이력 전부(모든 브랜치, = 그 시각에 딜보드에 올라 있던 딜).
    같은 내용(blob)은 한 번만 읽고, 딜마다 (가격·점수·등급·추천 수)가 바뀐 시점만 기록한다.
    git cat-file --batch 한 프로세스로 읽어 커밋 수만 건도 몇 분 안에 끝난다."""
    repo = repo or ROOT
    run = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, encoding="utf-8",
                                    errors="replace").stdout
    lines = [l for l in run("log", "--all", "--reverse", "--format=%H|%cI", "--", "deals.json").splitlines() if "|" in l]
    if not lines:
        return 0, 0
    p = subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    seenblob, state, cnt, versions, rows = set(), {}, {}, 0, 0
    # 시간순으로 읽어야 하므로 커밋 시각 오름차순으로 정렬(--all 은 브랜치가 섞인다)
    lines.sort(key=lambda l: datetime.fromisoformat(l.split("|", 1)[1]).timestamp())
    for l in lines:
        h, at = l.split("|", 1)
        p.stdin.write(f"{h}:deals.json\n".encode()); p.stdin.flush()
        head = p.stdout.readline().split()
        if len(head) != 3:                       # missing
            continue
        data = p.stdout.read(int(head[2])); p.stdout.read(1)
        blob = head[0]
        if blob in seenblob:
            continue
        seenblob.add(blob)
        at = datetime.fromisoformat(at).astimezone(timezone.utc).isoformat()
        for it in _load(data.decode("utf-8", "replace")):
            if not it.get("url"):
                continue
            r = _row(it)
            sig = (r["price"], r["score"], r["urgency"], r["votes"])
            k = r["deal_key"]
            cnt[k] = cnt.get(k, 0) + 1
            if state.get(k) == sig:
                continue
            state[k] = sig
            _put(con, r, at, origin)
            rows += 1
        versions += 1
        if versions % 500 == 0:
            con.commit(); print(f"  git {versions}개 버전 처리…", flush=True)
    p.stdin.close(); p.wait()
    # seen_count = 딜보드 버전 중 이 딜이 보인 횟수(관측 횟수). _put 이 변화 시점만 세므로 여기서 바로잡는다.
    con.executemany("UPDATE deal_log SET seen_count = MAX(seen_count, ?) WHERE deal_key = ?", [(n, k) for k, n in cnt.items()])
    con.commit()
    return versions, rows


def backfill_json_files(con, paths: list[str]) -> int:
    n = 0
    for p in paths:
        try:
            items = _load(open(p, encoding="utf-8").read())
        except OSError:
            continue
        at = datetime.fromtimestamp(os.path.getmtime(p), timezone.utc).isoformat()
        for it in items:
            if it.get("url"):
                _put(con, _row(it), it.get("detected_at") or at, "json"); n += 1
    con.commit()
    return n


def backfill_notified(con) -> int:
    n = 0
    try:
        rows = con.execute("SELECT deal_key,url,title,best_price,score,urgency,first_seen FROM notified").fetchall()
    except sqlite3.Error:
        return 0
    for k, url, title, price, score, urg, fs in rows:
        r = _row({"url": url, "title": title, "price_current": price, "score": score, "urgency": urg,
                  "source": (url or "").split("/")[2] if url and "//" in url else ""})
        r["deal_key"] = k or r["deal_key"]
        r["stage"] = "notified"
        _put(con, r, fs or "", "notified"); n += 1
    con.commit()
    return n


def backfill_prefilter(con, path: str) -> int:
    """dealondo-ops 의 1차 거름 탈락 기록(제목·가격만 남아 있음)."""
    n = 0
    try:
        f = open(path, encoding="utf-8")
    except OSError:
        return 0
    for line in f:
        try:
            x = json.loads(line)
        except Exception:
            continue
        title = x.get("title") or ""
        key = hashlib.sha1(f"{x.get('source')}:{title}".encode("utf-8")).hexdigest()[:16]
        r = _row({"source": x.get("source"), "title": title, "price_current": x.get("price"),
                  "discount_pct": x.get("off"), "reject_reason": x.get("why") or "", "passed_hard_filter": False,
                  "url": ""})
        r["deal_key"], r["stage"] = key, "prefilter_drop"
        _put(con, r, x.get("at") or "", "prefilter"); n += 1
    con.commit()
    return n


def backfill_price_history(con) -> int:
    """price_history 로 이미 아는 딜의 최초 관측·가격 범위를 보정한다(제목 없는 고아 키는 건너뜀)."""
    cur = con.execute("""
        UPDATE deal_log SET
          first_seen = MIN(first_seen, (SELECT MIN(scraped_at) FROM price_history p WHERE p.deal_key = deal_log.deal_key)),
          last_seen  = MAX(last_seen,  (SELECT MAX(scraped_at) FROM price_history p WHERE p.deal_key = deal_log.deal_key)),
          price_min  = MIN(COALESCE(price_min, 1e18), (SELECT MIN(price) FROM price_history p WHERE p.deal_key = deal_log.deal_key)),
          price_max  = MAX(COALESCE(price_max, 0),    (SELECT MAX(price) FROM price_history p WHERE p.deal_key = deal_log.deal_key)),
          seen_count = MAX(seen_count, (SELECT COUNT(*) FROM price_history p WHERE p.deal_key = deal_log.deal_key))
        WHERE EXISTS (SELECT 1 FROM price_history p WHERE p.deal_key = deal_log.deal_key)""")
    con.commit()
    return cur.rowcount


def merge_from(con, path: str) -> dict:
    """다른 radar.db(예: PC 에서 채운 것)의 deal_log·deal_obs 를 합친다. 이미 있는 딜은 시간 범위·최고치만 넓힌다."""
    ensure(con)
    con.execute("ATTACH DATABASE ? AS src", (path,))
    try:
        before = con.execute("SELECT COUNT(*) FROM deal_log").fetchone()[0]
        cols = ", ".join(r[1] for r in con.execute("PRAGMA src.table_info(deal_log)"))   # 옛 DB 는 판정 컬럼이 없다
        con.execute(f"INSERT OR IGNORE INTO deal_log({cols}) SELECT {cols} FROM src.deal_log")
        con.execute("""UPDATE deal_log SET
            first_seen=MIN(first_seen,(SELECT s.first_seen FROM src.deal_log s WHERE s.deal_key=deal_log.deal_key)),
            last_seen=MAX(last_seen,(SELECT s.last_seen FROM src.deal_log s WHERE s.deal_key=deal_log.deal_key)),
            score_max=MAX(COALESCE(score_max,0),COALESCE((SELECT s.score_max FROM src.deal_log s WHERE s.deal_key=deal_log.deal_key),0)),
            price_min=MIN(COALESCE(price_min,1e18),COALESCE((SELECT s.price_min FROM src.deal_log s WHERE s.deal_key=deal_log.deal_key),1e18)),
            price_max=MAX(COALESCE(price_max,0),COALESCE((SELECT s.price_max FROM src.deal_log s WHERE s.deal_key=deal_log.deal_key),0)),
            seen_count=MAX(seen_count,COALESCE((SELECT s.seen_count FROM src.deal_log s WHERE s.deal_key=deal_log.deal_key),0))
            WHERE deal_key IN (SELECT deal_key FROM src.deal_log)""")
        con.execute("""INSERT INTO deal_obs(deal_key,at,price,score,urgency,votes,origin)
            SELECT deal_key,at,price,score,urgency,votes,origin FROM src.deal_obs s
            WHERE NOT EXISTS (SELECT 1 FROM deal_obs o WHERE o.deal_key=s.deal_key AND o.at=s.at)""")
        con.commit()
        return {"added": con.execute("SELECT COUNT(*) FROM deal_log").fetchone()[0] - before,
                "deal_log": con.execute("SELECT COUNT(*) FROM deal_log").fetchone()[0],
                "deal_obs": con.execute("SELECT COUNT(*) FROM deal_obs").fetchone()[0]}
    finally:
        con.execute("DETACH DATABASE src")


def backfill(con, extra_json: list[str], prefilter: str | None, repos: list[str] | None = None) -> dict:
    ensure(con)
    out = {}
    for i, r in enumerate(repos or [None]):          # 이전 버전 저장소(깃 이력이 더 긴 곳)도 읽는다
        v, n = backfill_git(con, r)
        out[f"git{i}_versions"], out[f"git{i}_rows"] = v, n
    out["json_rows"] = backfill_json_files(con, extra_json)
    out["notified_rows"] = backfill_notified(con)
    if prefilter:
        out["prefilter_rows"] = backfill_prefilter(con, prefilter)
    out["price_history_matched"] = backfill_price_history(con)
    out["deal_log"] = con.execute("SELECT COUNT(*) FROM deal_log").fetchone()[0]
    out["deal_obs"] = con.execute("SELECT COUNT(*) FROM deal_obs").fetchone()[0]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--db", default=None)
    ap.add_argument("--json", nargs="*", default=[], help="추가로 읽을 deals.json 형식 파일")
    ap.add_argument("--repo", nargs="*", default=None, help="deals.json 이력을 읽을 깃 저장소(기본: 이 저장소). 여러 개 가능")
    ap.add_argument("--merge-db", default=None, help="다른 radar.db 의 deal_log·deal_obs 를 합친다(PC 에서 채운 것을 NAS 에 합칠 때)")
    ap.add_argument("--prefilter", default=None, help="dealondo-ops/logs/prefilter-drops.jsonl")
    a = ap.parse_args()
    sys.path.insert(0, _HERE)
    import store
    con = store.connect(a.db or store.DB_PATH)
    con.execute("PRAGMA busy_timeout=60000")       # 수집 루프와 같은 DB 를 동시에 쓸 수 있다
    if a.merge_db:
        print(json.dumps(merge_from(con, a.merge_db), ensure_ascii=False))
    elif a.backfill:
        print(json.dumps(backfill(con, a.json, a.prefilter, a.repo), ensure_ascii=False, indent=1))
    else:
        ensure(con)
        print(con.execute("SELECT COUNT(*), MIN(first_seen), MAX(last_seen) FROM deal_log").fetchone())
    return 0


if __name__ == "__main__":
    sys.exit(main())

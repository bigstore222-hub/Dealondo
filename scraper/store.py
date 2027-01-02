"""
store.py — 상태 저장소 (SQLite)

두 가지 역할을 한다:

1) **중복 방지** — 이미 알림을 보낸 딜을 다시 보내지 않는다.
   스케줄러가 15분마다 도는데 같은 딜이 계속 잡히므로 이게 없으면 알림 폭탄이 된다.
   가격이 더 내려가면 '갱신'으로 보고 다시 알린다.

2) **가격 이력 축적** — 매 스캔의 가격을 스냅샷으로 쌓는다.
   스펙 3-B(가격 히스토리 25점)는 외부 서비스가 아니라 우리가 직접 쌓아야 작동한다.
   90일치가 모이면 '역대 최저가/1년 최저가/90일 최저가' 판정이 자동으로 켜진다.
"""
from __future__ import annotations
import sqlite3, os, hashlib, re, math
import product_id
from datetime import datetime, timezone, timedelta

def _default_db_path() -> str:
    """
    DB는 클라우드 동기화 폴더(OneDrive/Dropbox) 밖에 두는 게 안전하다.
    동기화 중인 폴더의 SQLite는 잠금이 제대로 걸리지 않아
    'disk I/O error'가 나거나 파일이 손상될 수 있다(실제 발생 확인).
    RADAR_DB 환경변수로 위치를 직접 지정할 수 있다.
    """
    env = os.environ.get("RADAR_DB")
    if env:
        return env
    base = (os.environ.get("LOCALAPPDATA")          # Windows
            or os.environ.get("XDG_DATA_HOME")      # Linux
            or os.path.expanduser("~/.local/share"))
    return os.path.join(base, "hotdeal_radar", "radar.db")


DB_PATH = _default_db_path()

SCHEMA = """
CREATE TABLE IF NOT EXISTS notified (
    deal_key      TEXT PRIMARY KEY,
    url           TEXT,
    title         TEXT,
    best_price    REAL,
    score         INTEGER,
    urgency       TEXT,
    first_seen    TEXT,
    last_notified TEXT
);
-- 딜보드 딜 재확인(deal_watch.py) 상태: 품절/종료/가격 변동을 프로세스가 바뀌어도 이어서 본다.
CREATE TABLE IF NOT EXISTS deal_watch (
    deal_key    TEXT PRIMARY KEY,
    url         TEXT,
    status      TEXT,       -- available / sold_out / ended
    price       REAL,
    signal      TEXT,       -- 재고 임박 문구 원문 ("Only 1 left")
    fail_count  INTEGER DEFAULT 0,
    checked_at  REAL,
    changed_at  REAL,
    price_changed_at REAL   -- 가격이 (워처가 처음 읽은 값 대비) 바뀐 시각. 24시간 동안 '가격 변동' 칩을 단다
);
CREATE TABLE IF NOT EXISTS price_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    deal_key   TEXT,
    source     TEXT,
    price      REAL,
    currency   TEXT,          -- NULL = 통화 기록 도입 전 행(USD 로 취급). 비교는 같은 통화끼리만 한다
    scraped_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_ph_key  ON price_history(deal_key);
CREATE INDEX IF NOT EXISTS idx_ph_time ON price_history(scraped_at);
-- 키별 마지막으로 '적재한' 가격. record_prices 가 변동이 없는 재관측을 건너뛰는 기준(하루 1회 + 변동 시만 적재).
CREATE TABLE IF NOT EXISTS price_last (
    deal_key TEXT PRIMARY KEY,
    price    REAL,
    currency TEXT,
    at       TEXT
);
-- deal_key(딜 단위) -> product_id(상품 단위). price_history 는 키만 남아 나중에 상품을 알 수 없었다.
CREATE TABLE IF NOT EXISTS product_map (
    deal_key   TEXT PRIMARY KEY,
    product_id TEXT,
    title      TEXT,
    url        TEXT,
    direct_url TEXT,
    brand      TEXT,
    store_domain TEXT,   -- 판매처 도메인(슬릭딜 sd_store·제목/본문 문구에서)
    model      TEXT,     -- 제목에서 뽑은 모델코드(모음 사이트 간 연결 키)
    first_seen TEXT,
    last_seen  TEXT
);
CREATE INDEX IF NOT EXISTS idx_pm_pid ON product_map(product_id);

-- 이메일에서 확보한 리테일러별 활성 프로모션 코드.
-- 크롤링으로 잡은 상품에 이 코드를 적용하면
-- '사이트 세일 공지'가 '상품 단위 실구매가'로 바뀐다.
CREATE TABLE IF NOT EXISTS promo_codes (
    retailer   TEXT,
    code       TEXT,
    percent    INTEGER,
    amount     REAL,
    min_order  REAL,
    expires    TEXT,
    kind       TEXT DEFAULT 'unknown',   -- public / welcome / personal / unknown
    seen_at    TEXT,
    PRIMARY KEY (retailer, code)
);
-- 슬릭딜 글별 추천(Thumb) 추이. Hot Deals 새 글이 몇 분 만에 얼마나 추천을 받는지(초기 반응 속도)를 잰다.
CREATE TABLE IF NOT EXISTS sd_votes (
    thread      TEXT PRIMARY KEY,
    posted_at   TEXT,
    first_seen  TEXT,
    first_votes INTEGER,
    last_seen   TEXT,
    last_votes  INTEGER,
    max_votes   INTEGER,
    fp_seen     TEXT,                    -- 프론트페이지에서 처음 본 시각
    first_feed  TEXT                     -- 처음 잡힌 경로(hotdeals/frontpage/email)
);
CREATE TABLE IF NOT EXISTS tier_runs (
    tier       TEXT PRIMARY KEY,         -- T1/T2/T3/T4
    last_run   REAL                      -- epoch seconds
);
-- 워치리스트 순회가 마지막으로 들어간 사이트. 시간 예산에 걸리면 다음 회차는 그 뒤부터 돈다.
CREATE TABLE IF NOT EXISTS watch_cursor (
    tiers  TEXT PRIMARY KEY,
    domain TEXT
);
-- 수집처별 회차 기록(설계 dealondo-landed-judge 구성 요소 2). 감시(check_health)가 읽는다.
CREATE TABLE IF NOT EXISTS source_run (
    source     TEXT,
    started_at TEXT,
    ok         INTEGER,
    n_deals    INTEGER,
    error      TEXT,
    n_skipped  INTEGER DEFAULT 0   -- 파서가 형식이 깨져 못 읽고 건너뛴 항목 수(parse_stats). 감시가 비율로 경보한다
);
CREATE INDEX IF NOT EXISTS idx_sr_src ON source_run(source, started_at);
-- 감시 알림 중복 방지(같은 key 는 scheduler.ALERT_DEDUPE_HOURS 에 1번)
CREATE TABLE IF NOT EXISTS health_alert (
    key     TEXT PRIMARY KEY,
    sent_at TEXT
);
-- 다나와·에누리 국내가 캐시(7일). title 은 모델 코드 일치 확인용.
CREATE TABLE IF NOT EXISTS kr_price_cache (
    model_code TEXT,
    source     TEXT,
    price_krw  INTEGER,
    title      TEXT,
    fetched_at TEXT,
    PRIMARY KEY (model_code, source)
);
CREATE INDEX IF NOT EXISTS idx_kpc_time ON kr_price_cache(fetched_at);
"""

# source_run 출처 중 0건이 정상인 것(감시가 '연속 0건'으로 경보하지 않는다). 접두어로 맞춘다.
# laptop: 은 넣지 않는다 — 노트북 수집기는 차단이면 blocked(실패)로 남기므로, '열렸는데 0건' 이 이어지면 추출 고장이다.
# watchlist:T1 은 아마존·이베이(봇 차단, 직접 파서 없음)뿐이라 기록상 한 번도 0건을 넘긴 적이 없다 — 아마존 딜은 슬릭딜 RSS 로 들어온다.
EXPECTED_ZERO_OK = ("email:", "watchlist:T1")


def log_run(con, source: str, ok: bool, n: int, error: str = "", skipped: int = 0) -> None:
    """source_run 한 행. 기록 실패가 수집을 멈추지 않게 예외는 삼키고 로그만 남긴다."""
    if con is None:
        return
    try:
        con.execute("INSERT INTO source_run(source, started_at, ok, n_deals, error, n_skipped) VALUES (?,?,?,?,?,?)",
                    (source, datetime.now(timezone.utc).isoformat(timespec="seconds"), int(ok), n, error[:200], skipped))
        con.commit()
    except Exception as e:
        print(f"[source_run] 기록 실패({source}): {type(e).__name__}")

# 코드 유효기간을 모를 때 며칠까지 살아있다고 볼 것인가.
# 쇼핑 프로모션은 보통 3~7일짜리라 보수적으로 잡는다.
PROMO_TTL_DAYS = 5


def deal_key(deal) -> str:
    """상품 식별자. URL의 쿼리스트링(추적 파라미터)을 제외해 안정적으로 만든다. 규칙은 deal_log.key_for 하나뿐이다."""
    from deal_log import key_for      # deal_log 가 store 를 지연 import 하므로 순환을 피해 함수 안에서 가져온다
    return key_for(deal.url, deal.source, deal.title)


# 나중에 추가된 컬럼들.
# CREATE TABLE IF NOT EXISTS 는 이미 있는 테이블을 건드리지 않으므로,
# 기존 DB에는 새 컬럼이 안 생겨 INSERT 가 OperationalError 로 실패한다(실제 발생).
# 그래서 접속할 때마다 누락된 컬럼을 채워 넣는다.
_MIGRATIONS = [
    ("promo_codes", "kind", "TEXT DEFAULT 'unknown'"),
    ("deal_watch", "price_changed_at", "REAL"),
    ("price_history", "currency", "TEXT"),
    ("price_last", "currency", "TEXT"),
    ("source_run", "n_skipped", "INTEGER DEFAULT 0"),
]


def _migrate(con: sqlite3.Connection) -> None:
    for table, column, decl in _MIGRATIONS:
        try:
            cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            if cols and column not in cols:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
                print(f"[store] DB 갱신: {table}.{column} 추가")
        except sqlite3.Error as e:
            print(f"[store] 마이그레이션 실패({table}.{column}): {e}")
    con.commit()


def _migrate_v2(con: sqlite3.Connection) -> None:
    """price_history 압축·중복 제거 + price_last 채움 + UNIQUE 인덱스(검증: refactor_proposal/migrate_v2.py).
    키별 MIN(price)·MIN(scraped_at) 은 보존된다(중복이면 가장 싼 행을 남김). 윈도 함수(SQLite 3.25+)가 없으면 건너뛴다."""
    if sqlite3.sqlite_version_info < (3, 25, 0):
        print(f"[store] SQLite {sqlite3.sqlite_version} 은 윈도 함수 미지원 → price_history 압축 건너뜀")
        return
    before = con.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
    con.execute("""DELETE FROM price_history WHERE id NOT IN (
        SELECT id FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY deal_key, scraped_at ORDER BY price, id) AS rn
                        FROM price_history) WHERE rn = 1)""")
    # 직전 행과 가격·통화가 같고 같은 날(UTC)이면 제거 → 가격 변동 + 하루 1번만 남는다
    con.execute("""DELETE FROM price_history WHERE id IN (
        SELECT id FROM (
          SELECT id, price, COALESCE(currency,'') AS c, substr(scraped_at,1,10) AS d,
                 LAG(price) OVER w AS p, LAG(COALESCE(currency,'')) OVER w AS pc, LAG(substr(scraped_at,1,10)) OVER w AS pd
          FROM price_history WINDOW w AS (PARTITION BY deal_key ORDER BY scraped_at, id))
        WHERE p = price AND pc = c AND pd = d)""")
    con.execute("DELETE FROM price_last")
    con.execute("INSERT INTO price_last(deal_key, price, currency, at) SELECT deal_key, price, currency, scraped_at "
                "FROM price_history WHERE id IN (SELECT MAX(id) FROM price_history GROUP BY deal_key)")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_ph_key_at ON price_history(deal_key, scraped_at)")
    con.commit()
    after = con.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
    if after != before:
        print(f"[store] price_history 정리: {before}행 → {after}행")


_SCHEMA_VERSION = 3   # SCHEMA·_MIGRATIONS 를 고치면 올린다(안 올리면 기존 DB 에 적용되지 않는다)


def connect(path: str = DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")    # 동시 쓰기 대기(기본 5초). 락 때문에 log_run 이 조용히 빠지는 것을 막는다
    con.execute("PRAGMA journal_mode=WAL")      # NAS 단일 작성자 + 읽기 도구 동시 접근
    con.execute("PRAGMA synchronous=NORMAL")    # WAL 에서 안전하고 fsync 가 줄어든다
    ver = con.execute("PRAGMA user_version").fetchone()[0]
    if ver < _SCHEMA_VERSION:
        con.executescript(SCHEMA)
        _migrate(con)
        if ver < 2:
            _migrate_v2(con)        # 이력 압축은 한 번만(v3 의 n_skipped 컬럼 추가는 _migrate 가 한다)
        con.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
        con.commit()
    return con


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# 티어별 마지막 실행 시각 (GitHub Actions처럼 매번 새로 뜨는 환경에서
# "지금 이 티어를 돌 차례인가"를 판단하기 위해 DB에 남긴다. DB는 캐시로 유지된다.)
# ---------------------------------------------------------------------------
def get_tier_last_run(con: sqlite3.Connection) -> dict:
    try:
        rows = con.execute("SELECT tier, last_run FROM tier_runs").fetchall()
        return {t: (r or 0.0) for t, r in rows}
    except sqlite3.Error:
        return {}


def set_tier_last_run(con: sqlite3.Connection, tier: str, ts: float) -> None:
    con.execute(
        "INSERT INTO tier_runs(tier, last_run) VALUES(?,?) "
        "ON CONFLICT(tier) DO UPDATE SET last_run=excluded.last_run",
        (tier, ts))
    con.commit()


# ---------------------------------------------------------------------------
# 가격 이력
# ---------------------------------------------------------------------------
_CAP = {"USD": 1e5, "KRW": 1e8, "JPY": 1e7}     # 통화별 상한. 모르는 통화는 USD 상한
_SENTINELS = {99999.0}                           # dealnews 가 반복해 넣던 값(12/08) — 센티넬로 추정


def _usable(p, cur: str) -> bool:
    return bool(p) and math.isfinite(p) and 0 < p < _CAP.get(cur, 1e5) and p not in _SENTINELS


def _chunks(seq, n=500):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def record_prices(con: sqlite3.Connection, deals: list) -> None:
    now = _now()
    day = now[:10]
    # 이력은 '가격(통화)이 바뀌었거나 그날 첫 관측'일 때만 쌓는다. 15분마다 같은 값을 쌓으면 97%가 중복이었다.
    cur: dict = {}                               # 한 회차 안 같은 딜은 최저가 1개
    for d in deals:
        c = (getattr(d, "currency", None) or "USD").upper()
        p = d.price_current
        if not _usable(p, c):                    # 입력 게이트: 0·NaN·센티넬·통화별 상한 초과는 넣지 않는다
            continue
        k = deal_key(d)
        if k not in cur or p < cur[k][1]:
            cur[k] = (d.source, p, c)
    last: dict = {}
    for ks in _chunks(list(cur)):
        last.update({k: (p, c, at) for k, p, c, at in con.execute(
            f"SELECT deal_key, price, currency, at FROM price_last WHERE deal_key IN ({','.join('?' * len(ks))})", ks)})
    new = [(k, s, p, c, now) for k, (s, p, c) in cur.items()
           if k not in last or last[k][0] != p or (last[k][1] or "USD") != c or (last[k][2] or "")[:10] != day]
    con.executemany(
        "INSERT OR IGNORE INTO price_history(deal_key, source, price, currency, scraped_at) VALUES (?,?,?,?,?)", new)
    con.executemany(
        "INSERT INTO price_last(deal_key, price, currency, at) VALUES (?,?,?,?) "
        "ON CONFLICT(deal_key) DO UPDATE SET price=excluded.price, currency=excluded.currency, at=excluded.at",
        [(r[0], r[2], r[3], r[4]) for r in new])
    rows = []
    for d in deals:
        if not d.price_current:
            continue
        sig = d.signals if isinstance(d.signals, dict) else {}
        direct = sig.get("direct_url") or ""
        brand = getattr(d, "brand", "") or ""
        title = d.title or ""
        dom = sig.get("store_hint") or ""
        if not dom and sig.get("sd_store"):
            from sources import store_domain
            dom = store_domain(sig["sd_store"])
        dom = dom or product_id.store_hint(title)
        rows.append((deal_key(d), product_id.product_id(d.url or "", title, brand, direct),
                     title, d.url, direct, brand, dom, product_id.model_code(title) or "", now, now))
    con.executemany(
        "INSERT INTO product_map(deal_key, product_id, title, url, direct_url, brand, store_domain, model, "
        "first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(deal_key) DO UPDATE SET "
        "last_seen=excluded.last_seen, product_id=COALESCE(excluded.product_id, product_id), "
        "store_domain=CASE WHEN excluded.store_domain<>'' THEN excluded.store_domain ELSE store_domain END, "
        "direct_url=CASE WHEN excluded.direct_url<>'' THEN excluded.direct_url ELSE direct_url END", rows)
    product_id.link_products(con)
    con.commit()


def track_slickdeals(con: sqlite3.Connection, deals: list) -> int:
    """
    슬릭딜 딜의 추천 수를 실행마다 기록하고, 딜에 반응 속도 신호를 붙인다.
      sd_age_min  : 글이 올라온 지(또는 처음 본 지) 몇 분
      sd_gain     : 처음 본 뒤 늘어난 추천 수 (처음 볼 때 이미 붙어 있던 것도 포함하도록, 첫 관측값이 아니라 0 기준)
      sd_velocity : 시간당 추천 증가 = 현재 추천 / 경과 시간 (올라온 직후 빠르게 붙는 딜일수록 큼)
      sd_fp_min   : Hot Deals 에 올라온 뒤 프론트페이지까지 걸린 분
    10분마다 돌기 때문에 Hot Deals 피드에 머무는 30분 동안 2~3번 관측된다.
    """
    import re as _re
    from datetime import datetime as _dt, timezone as _tz
    now = _dt.now(_tz.utc)
    n = 0
    for d in deals:
        if not str(getattr(d, "source", "")).startswith("slickdeals"):
            continue
        m = _re.search(r"slickdeals\.net/f/(\d+)", getattr(d, "url", "") or "")
        votes = getattr(d, "community_votes", None)
        if not m or votes is None:
            continue
        th = m.group(1)
        feeds = (getattr(d, "signals", None) or {}).get("sd_feeds") or ["email"]
        row = con.execute("SELECT posted_at, first_seen, first_votes, max_votes, fp_seen, first_feed "
                          "FROM sd_votes WHERE thread=?", (th,)).fetchone()
        posted = getattr(d, "posted_at", "") or (row[0] if row else "")
        is_fp = bool(getattr(d, "frontpage", False))
        if row is None:
            con.execute("INSERT INTO sd_votes(thread, posted_at, first_seen, first_votes, last_seen, last_votes, "
                        "max_votes, fp_seen, first_feed) VALUES (?,?,?,?,?,?,?,?,?)",
                        (th, posted, now.isoformat(), votes, now.isoformat(), votes, votes,
                         now.isoformat() if is_fp else None, feeds[0]))
            first_seen, fp_seen, first_feed = now.isoformat(), (now.isoformat() if is_fp else None), feeds[0]
        else:
            first_seen, fp_seen, first_feed = row[1], row[4] or (now.isoformat() if is_fp else None), row[5]
            con.execute("UPDATE sd_votes SET last_seen=?, last_votes=?, max_votes=MAX(max_votes, ?), "
                        "fp_seen=COALESCE(fp_seen, ?), posted_at=COALESCE(NULLIF(posted_at,''), ?) WHERE thread=?",
                        (now.isoformat(), votes, votes, now.isoformat() if is_fp else None, posted, th))
        try:
            start = _dt.fromisoformat(posted or first_seen)
        except ValueError:
            start = now
        age_min = max((now - start).total_seconds() / 60, 1.0)
        sig = d.signals if isinstance(getattr(d, "signals", None), dict) else {}
        # 반응 속도는 Hot Deals 새 글로 처음 잡은 딜에만 의미가 있다
        # (프론트페이지 글은 이미 추천이 쌓인 뒤라 속도가 부풀려진다)
        sig["sd_hot_origin"] = first_feed == "hotdeals"
        sig.update({"sd_age_min": round(age_min), "sd_votes": votes,
                    "sd_velocity": round(max(votes, 0) / (max(age_min, 10) / 60), 1)})
        if fp_seen and posted:
            try:
                sig["sd_fp_min"] = round((_dt.fromisoformat(fp_seen) - _dt.fromisoformat(posted)).total_seconds() / 60)
            except ValueError:
                pass
        d.signals = sig
        n += 1
    con.commit()
    return n


def stale_sd_front(con: sqlite3.Connection, deal, max_age_h: float = 24) -> bool:
    """노트북이 읽은 슬릭딜 첫 화면 딜이 게시 max_age_h 를 넘겼는가(첫 화면 카드엔 게시 시각이 없다).

    글 번호는 올라온 순서대로 커진다. 번호가 같거나 더 큰 글이 max_age_h 전에 이미 올라와 있었다면 이 글은 더 오래됐다.
    기록으로 증명할 수 없으면 False(알림을 보낸다).
    """
    m = re.search(r"slickdeals\.net/f/(\d+)", deal.url or "")
    if deal.source != "laptop:slickdeals_front" or not m:
        return False
    cut = (datetime.now(timezone.utc) - timedelta(hours=max_age_h)).isoformat()
    return con.execute("SELECT 1 FROM sd_votes WHERE CAST(thread AS INTEGER) >= ? AND posted_at != '' "
                       "AND posted_at < ? LIMIT 1", (int(m.group(1)), cut)).fetchone() is not None


def apply_first_seen(con: sqlite3.Connection, deals: list) -> None:
    """
    각 딜의 detected_at 을 '우리가 처음 관측한 시각'으로, last_seen 을 '지금'으로 설정한다.

    지금까지 detected_at 은 '마지막으로 긁은 시각'이라, 15일째 세일 중인 딜도
    매번 '방금'으로 갱신돼 최신순이 무의미했다. price_history 의 최초 scraped_at
    (record_prices 가 매 실행 적재)을 최초 관측 시각으로 삼아 이를 바로잡는다.
    반드시 record_prices() 뒤에 호출한다.
    """
    now = _now()
    for d in deals:
        d.last_seen = now
        try:
            row = con.execute(
                "SELECT MIN(scraped_at) FROM price_history WHERE deal_key=?",
                (deal_key(d),)).fetchone()
            if row and row[0]:
                d.detected_at = row[0]     # 최초 관측 시각으로 고정
        except sqlite3.Error:
            pass


# 이력을 '신뢰할 수 있다'고 볼 최소 조건.
# 횟수만 보면 안 된다 — 15분 간격으로 3번 찍은 이력은 사실상 한 시점의 값이라
# 모든 상품이 '역대 최저가'로 잡혀 점수가 부풀려진다(테스트 중 실제로 발생).
# 그래서 관측 횟수와 '기간'을 함께 요구한다.
MIN_OBSERVATIONS = 3
MIN_SPAN_DAYS = 3
# 관측 최저 배지 기준(채점용 MIN_* 와 별개, 설계 G4). 판정은 deal_log.badge_for 가 한다.
from deal_log import BADGE_MIN_OBS, BADGE_MIN_DAYS  # noqa: E402


def enrich_with_history(con: sqlite3.Connection, deals: list) -> list:
    """
    축적된 이력으로 price_alltime_low 를 채운다.
    이 값이 채워지면 filter_engine 이 콜드스타트 보정을 끄고
    정상 채점(B항목 = 가격 히스토리 25점)으로 전환된다.
    """
    for d in deals:
        k = deal_key(d)
        keys = product_id.sibling_keys(con, k)
        cur = (getattr(d, "currency", None) or "USD").upper()      # 다른 통화 행은 최저가 비교에서 뺀다
        row = con.execute(
            "SELECT MIN(price), COUNT(*), MIN(scraped_at) FROM price_history "
            f"WHERE deal_key IN ({','.join('?' * len(keys))}) AND COALESCE(currency,'USD')=?", [*keys, cur]
        ).fetchone()
        if not row or row[0] is None or row[1] < MIN_OBSERVATIONS:
            continue
        try:
            span = datetime.now(timezone.utc) - datetime.fromisoformat(row[2])
        except (TypeError, ValueError):
            continue
        if span < timedelta(days=MIN_SPAN_DAYS):
            continue          # 기간이 짧으면 '최저가' 판정이 무의미
        d.price_alltime_low = row[0]
    _attach_badges(con, deals)
    return deals


def _attach_badges(con: sqlite3.Connection, deals: list) -> None:
    """딜마다 badge('관측 최저 …' / '이력 부족' / '')와 obs_n(관측 횟수)을 붙인다. 실패해도 채점은 계속한다."""
    import deal_log
    try:
        deal_log.ensure(con)
        for d in deals:
            d.badge, d.obs_n = deal_log.badge_for(con, deal_key(d), d.price_current)
    except sqlite3.Error as e:
        print(f"[배지] 판정 오류: {type(e).__name__}: {e}")


def history_series(con: sqlite3.Connection, row: dict, days: int = 30) -> list:
    """딜 상세 페이지 그래프용: 최근 days 일의 '날짜별 최저가' [[YYYY-MM-DD, 가격], ...]"""
    class _D:  # deal_key 는 속성 접근을 쓰므로 dict 를 감싼다
        pass
    d = _D()
    d.url, d.source, d.title = row.get("url"), row.get("source"), row.get("title")
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    keys = product_id.sibling_keys(con, deal_key(d))
    rows = con.execute(
        "SELECT substr(scraped_at,1,10) AS day, MIN(price) FROM price_history "
        f"WHERE deal_key IN ({','.join('?' * len(keys))}) AND COALESCE(currency,'USD')=? "
        "AND scraped_at>=? AND price IS NOT NULL "
        "GROUP BY day ORDER BY day",
        (*keys, (row.get("currency") or "USD").upper(), since)).fetchall()
    return [[r[0], round(r[1], 2)] for r in rows if r[1]]


def drop_pct(row: dict, now: datetime) -> int:
    """추가 하락 %(직전 관측 가격 대비). 0 = 해당 없음. 조건은 보드 histChip 과 같고, 24시간 넘게 못 본 딜은 뺀다."""
    h = [x for x in row.get("history") or [] if x[1] and x[1] > 0]
    cur = row.get("price_current")
    if (len(h) < 3 or not cur or h[-1][1] != cur or row.get("stock_status") == "out_of_stock"
            or row.get("watch_price") is not None or re.search(r"세일\s*공지", row.get("title") or "")):
        return 0
    seen = row.get("last_seen")
    if seen and now - datetime.fromisoformat(seen.replace("Z", "+00:00")) > timedelta(hours=24):
        return 0
    prev = next((p for _, p in reversed(h) if p != cur), None)
    return max(0, round((1 - cur / prev) * 100)) if prev else 0


def history_depth(con: sqlite3.Connection) -> tuple[int, int]:
    """(관측 건수, 축적 일수) — 콜드스타트 탈출 진행도 확인용."""
    n = con.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
    first = con.execute("SELECT MIN(scraped_at) FROM price_history").fetchone()[0]
    if not first:
        return 0, 0
    days = (datetime.now(timezone.utc)
            - datetime.fromisoformat(first)).days
    return n, days


# ---------------------------------------------------------------------------
# 중복 방지
# ---------------------------------------------------------------------------
_SD_ID = re.compile(r"slickdeals\.net/f/(\d+)")


def _legacy_slickdeals_row(con: sqlite3.Connection, d):
    """슬릭딜 주소를 스레드 번호 표준형으로 바꾸기 전(슬러그 포함 주소)에 알린 기록 조회.
    전환 직후 이미 알린 딜을 '새 딜'로 착각해 또 보내는 것을 막는다."""
    m = _SD_ID.search(d.url or "")
    if not m:
        return None
    try:
        return con.execute(
            "SELECT best_price, last_notified FROM notified WHERE url LIKE ? "
            "ORDER BY last_notified DESC LIMIT 1",
            (f"https://slickdeals.net/f/{m.group(1)}-%",)).fetchone()
    except sqlite3.Error:
        return None


def filter_new(con: sqlite3.Connection, deals: list,
               repeat_after_days: int = 14,
               price_drop_pct: float = 5.0) -> list:
    """
    알림 대상만 남긴다. 다시 알리는 경우는 둘 뿐:
      - 가격이 직전 알림가보다 price_drop_pct 이상 더 내려갔을 때
      - 마지막 알림 후 repeat_after_days 가 지났을 때
    """
    out = []
    for d in deals:
        k = deal_key(d)
        row = con.execute(
            "SELECT best_price, last_notified FROM notified WHERE deal_key=?", (k,)
        ).fetchone()
        if row is None:
            row = _legacy_slickdeals_row(con, d)
        if row is None:
            out.append(d)
            continue

        prev_price, last = row
        if d.price_current and prev_price:
            drop = (1 - d.price_current / prev_price) * 100
            if drop >= price_drop_pct:
                out.append(d)
                continue
        try:
            if datetime.now(timezone.utc) - datetime.fromisoformat(last) > \
               timedelta(days=repeat_after_days):
                out.append(d)
        except (TypeError, ValueError):
            pass
    return out


def mark_notified(con: sqlite3.Connection, deals: list) -> None:
    now = _now()
    for d in deals:
        k = deal_key(d)
        row = con.execute("SELECT best_price FROM notified WHERE deal_key=?", (k,)).fetchone()
        best = d.price_current
        if row and row[0] is not None and best is not None:
            best = min(best, row[0])
        con.execute(
            """INSERT INTO notified(deal_key,url,title,best_price,score,urgency,
                                     first_seen,last_notified)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(deal_key) DO UPDATE SET
                 best_price=excluded.best_price, score=excluded.score,
                 urgency=excluded.urgency, last_notified=excluded.last_notified""",
            (k, d.url, d.title, best, d.score, d.urgency, now, now),
        )
    con.commit()


# ---------------------------------------------------------------------------
# 프로모션 코드 — 이메일에서 확보 → 크롤링 상품에 적용
# ---------------------------------------------------------------------------
def save_promo(con: sqlite3.Connection, retailer: str, pc) -> None:
    """이메일에서 뽑은 코드를 리테일러별로 저장."""
    con.execute(
        """INSERT INTO promo_codes(retailer, code, percent, amount, min_order, expires, kind, seen_at)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(retailer, code) DO UPDATE SET
             percent=excluded.percent, amount=excluded.amount,
             min_order=excluded.min_order, expires=excluded.expires,
             kind=excluded.kind, seen_at=excluded.seen_at""",
        (retailer, pc.code, pc.percent, pc.amount, pc.min_order, pc.expires,
         getattr(pc, "kind", "unknown"), _now()),
    )
    con.commit()


def active_promo(con: sqlite3.Connection, retailer: str):
    """
    해당 리테일러의 살아있는 코드 중 할인 폭이 가장 큰 것.
    만료일이 지났거나 확보한 지 PROMO_TTL_DAYS 넘은 건 제외한다.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=PROMO_TTL_DAYS)).isoformat()
    # 공유 가능한(public) 코드만 상품에 적용한다.
    # 신규가입·개인 전용 코드를 적용하면 구독자가 못 사는 가격을 발행하게 된다.
    rows = con.execute(
        "SELECT code, percent, amount, min_order, expires FROM promo_codes "
        "WHERE retailer=? AND seen_at>=? AND kind='public'",
        (retailer, cutoff)).fetchall()
    if not rows:
        return None
    best = max(rows, key=lambda r: (r[1] or 0, min(r[2] or 0, 50)))
    code, percent, amount, min_order, expires = best
    return {"code": code, "percent": percent, "amount": amount,
            "min_order": min_order, "expires": expires}


def apply_promos(con: sqlite3.Connection, deals: list) -> int:
    """
    크롤링으로 잡은 상품에 이메일로 확보한 코드를 적용한다.
    이게 '사이트 세일 공지'를 '상품 단위 실구매가'로 바꾸는 지점이다.

    최소 주문액 조건이 있는 코드는 그 조건을 만족하는 상품에만 적용한다.
    """
    applied = 0
    cache: dict = {}
    for d in deals:
        if d.collection_method == "email" or not d.price_current:
            continue          # 이메일 딜 자체는 이미 코드가 반영돼 있다
        if d.source not in cache:
            cache[d.source] = active_promo(con, d.source)
        pc = cache[d.source]
        if not pc:
            continue
        if pc["min_order"] and d.price_current < pc["min_order"]:
            continue          # 최소 주문액 미달
        if pc["percent"]:
            d.price_current = round(d.price_current * (1 - pc["percent"] / 100), 2)
            note = f'{pc["code"]} · {pc["percent"]}% 추가할인'
        elif pc["amount"] and pc["amount"] < d.price_current:
            d.price_current = round(d.price_current - pc["amount"], 2)
            note = f'{pc["code"]} · ${pc["amount"]:g} 추가할인'
        else:
            continue
        if pc["min_order"]:
            note += f' · ${pc["min_order"]:g} 이상'
        d.coupon_code = note
        d.coupon_stackable = True
        applied += 1
    return applied


def promo_summary(con: sqlite3.Connection) -> str:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=PROMO_TTL_DAYS)).isoformat()
    rows = con.execute(
        "SELECT retailer, code, percent, amount, kind FROM promo_codes WHERE seen_at>=? "
        "ORDER BY kind, retailer", (cutoff,)).fetchall()
    if not rows:
        return "[코드] 보유한 활성 프로모션 코드 없음 (이메일 구독 후 수집됨)"
    pub = [r for r in rows if r[4] == "public"]
    parts = []
    for r, c, p, a, k in pub[:6]:
        v = f"{p}%" if p else (f"${a:g}" if a else "")
        parts.append(f"{r.split('.')[0]}:{c}({v})")
    msg = f"[코드] 전체 {len(rows)}개 중 공유가능 {len(pub)}개"
    if parts:
        msg += " — " + ", ".join(parts)
    if len(rows) > len(pub):
        msg += f"  (신규가입·개인전용 {len(rows)-len(pub)}개는 상품 적용 제외)"
    return msg


def stats(con: sqlite3.Connection) -> str:
    n_notified = con.execute("SELECT COUNT(*) FROM notified").fetchone()[0]
    n_hist, days = history_depth(con)
    return (f"알림 이력 {n_notified}건 · 가격 관측 {n_hist}건 / {days}일 축적"
            + ("  (90일 도달 시 가격이력 점수 자동 활성)" if days < 90 else "  (가격이력 점수 활성)"))

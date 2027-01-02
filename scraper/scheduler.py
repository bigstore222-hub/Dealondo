"""
scheduler.py — 상주 스케줄러

티어별로 다른 주기로 워치리스트를 폴링하고,
FLASH 딜이 나오면 정기 슬롯을 기다리지 않고 즉시 알린다.

    T1 (Amazon/Woot/eBay)   15분
    T2 (Nordstrom Rack 등)  30분
    T3                      2시간
    T4                      6시간

발행 정책 (4년치 실측 시간 분포 기반):
  - FLASH(85점+ 또는 slickdeals frontpage) → 시각 무관 즉시 푸시
  - HOT/STEADY → 정기 슬롯(08~10, 13~16, 20~23시)에만 푸시.
    슬롯 밖에서 발견되면 큐에 담아뒀다가 다음 슬롯에 내보낸다.

실행:
    python scheduler.py               # 상주 루프
    python scheduler.py --once        # 1사이클만 (테스트용)
    python scheduler.py --once --tier T1
"""
from __future__ import annotations
import sys, time, json, os, re
from dataclasses import asdict
from datetime import datetime, timezone, timedelta


# 화면과 로그 파일에 동시에 출력한다(Tee).
# 배치가 출력을 파일로만 빼돌리면 실행 중 화면이 비어 멈춘 것처럼 보인다.
# RADAR_LOG 가 지정되면 그 파일에도 남기고, 화면에도 즉시 보여준다.
class _Tee:
    def __init__(self, path):
        self.term = sys.__stdout__
        try:
            self.log = open(path, "a", encoding="utf-8")
        except Exception:
            self.log = None

    def write(self, s):
        try:
            self.term.write(s); self.term.flush()
        except Exception:
            pass
        if self.log:
            self.log.write(s); self.log.flush()

    def flush(self):
        try:
            self.term.flush()
        except Exception:
            pass
        if self.log:
            self.log.flush()


if os.environ.get("RADAR_LOG"):
    sys.stdout = sys.stderr = _Tee(os.environ["RADAR_LOG"])

import watchlist as wl
import sources
import generic_parser
import parsers
import filter_engine as fe
import brands
import store
import parse_stats
import notify
import pricing
import membership

# 딜보드 JSON 출력 경로. GitHub Actions에서는 RADAR_WEB_JSON 으로
# 리포 루트의 deals.json(깃허브 페이지가 서빙)을 가리키게 한다.
WEB_JSON = (os.environ.get("RADAR_WEB_JSON")
            or os.path.join(os.path.dirname(__file__), "..", "web", "deals.json"))

# 발송 허용 시간대 (한국시간 KST 기준). 이 시간엔 새 딜을 바로 알린다.
# 예전엔 좁은 3개 슬롯이었는데, GitHub Actions 서버가 UTC라 그대로 쓰면
# 한국시간으로 새벽·심야에만 발송돼 낮엔 메시지가 안 왔다(실측: 하루 종일 0건).
# → KST로 판정하고, 깨어있는 시간(08~24시) 내내 알림이 오게 넓힌다.
PUBLISH_SLOTS = [(8, 24)]        # KST 08:00 ~ 23:59

TIER_MINUTES = {"T1": 15, "T2": 30, "T3": 120, "T4": 360}
# 빠른 소스(슬릭딜 RSS·알림 메일·Woot API)만 도는 T1 주기. CI는 외부 트리거로 10분마다
# 돌므로 8분으로 내려 매 실행마다 T1이 돌게 한다(RADAR_T1_MINUTES).
TIER_MINUTES["T1"] = float(os.environ.get("RADAR_T1_MINUTES", TIER_MINUTES["T1"]))
# 딜보드 파일에 남기는 수집 상태(티어별 마지막 실행 시각) — monitor.html 에서 본다
PIPELINE: dict = {"tier_last_run": {}}
GAP_ALERT_MIN = int(os.environ.get("RADAR_GAP_ALERT_MIN", "60"))
# 감시 기준값(설계 5-1) — 한 곳에 둔다.
FAIL_STREAK_K = 3          # 수집처 연속 실패 횟수
SKIP_WINDOW_H = 24         # 형식 오류 건너뜀 비율을 보는 기간(시간)
SKIP_MIN_TOTAL = 10        # 이 개수 미만이면 비율이 의미 없어 경보하지 않는다
SKIP_RATIO = 0.3           # 읽은 것 + 건너뛴 것 중 건너뛴 비율이 이보다 크면 경보
ZERO_STREAK = 3            # 성공했지만 0건 연속 횟수(store.EXPECTED_ZERO_OK 출처 제외) — 파서 고장 신호
LAPTOP_STALE_MIN = 120     # 노트북 생존 파일 최대 공백
BANNER_RATIO = 0.5         # 최근 3회차에 한 번이라도 성공한 수집처가 활성 수집처의 이 비율 미만이면 배너
ALERT_DEDUPE_HOURS = 6     # 같은 알림은 이 시간에 1번
ACTIVE_HOURS = 24          # 이 시간 안에 기록이 있는 수집처만 '활성'으로 본다(뺀 수집처는 자연히 빠진다)
KST = timezone(timedelta(hours=9))


def _recent_runs(con, now: datetime) -> dict:
    """{수집처: 최근 3회 [(ok, n_deals, error)] 최신순} — ACTIVE_HOURS 안에 기록이 있는 수집처만."""
    since = (now - timedelta(hours=ACTIVE_HOURS)).astimezone(timezone.utc).isoformat(timespec="seconds")
    srcs = [r[0] for r in con.execute("SELECT DISTINCT source FROM source_run WHERE started_at >= ?", (since,))]
    return {s: con.execute("SELECT ok, n_deals, error FROM source_run WHERE source=? "
                           "ORDER BY started_at DESC, rowid DESC LIMIT 3", (s,)).fetchall() for s in srcs}


def _weekly_backup(backup_dir: str = "/data/backup") -> dict:
    """NAS 주간 백업 상태(backup_weekly.py) — NAS 밖에서 deals.json 으로 확인한다. 폴더가 없으면(PC·Actions) 빈 값."""
    weekly = os.path.join(backup_dir, "weekly")
    out: dict = {}
    loop = "/opt/dealondo/loop_radar.sh"            # 진단: 이미지에 든 루프 스크립트가 주간 백업을 부르는 판인가
    if os.path.exists(loop):
        with open(loop, encoding="utf-8", errors="replace") as f:
            out["image_loop_calls_weekly"] = "backup_weekly" in f.read()
        out["logs_dir"] = os.path.isdir("/data/logs")
    if not os.path.isdir(weekly):
        return out
    out["files"] = sorted(f for f in os.listdir(weekly) if f.endswith(".db"))[-3:]
    try:
        with open(os.path.join(weekly, "status.json"), encoding="utf-8") as f:
            out["status"] = json.load(f)
    except (OSError, ValueError):
        pass
    return out


def health_banner(con, now: datetime | None = None) -> str:
    """deals.json 의 banner 값. 정상이면 빈 문자열."""
    runs = _recent_runs(con, now or datetime.now(timezone.utc))
    if not runs:
        return ""
    good = sum(1 for rs in runs.values() if any(ok for ok, _, _ in rs))
    if good < len(runs) * BANNER_RATIO:
        return f"수집 지연: 수집처 {len(runs)}곳 중 {good}곳만 정상입니다."
    return ""


def source_summary(con, now: datetime | None = None) -> dict:
    """{수집처: {at, ok, n, err}} — ACTIVE_HOURS 안의 마지막 회차. deals.json(공개)에 실리므로
    오류는 예외 종류 등 앞부분 40자만 남긴다(주소·계정이 들어가지 않게)."""
    since = ((now or datetime.now(timezone.utc)) - timedelta(hours=ACTIVE_HOURS)).astimezone(timezone.utc).isoformat(timespec="seconds")
    out = {}
    for src, at, ok, n, err in con.execute(
            "SELECT source, started_at, ok, n_deals, error FROM source_run WHERE started_at >= ? "
            "ORDER BY started_at, rowid", (since,)):
        out[src] = {"at": at, "ok": bool(ok), "n": n, "err": (err or "").split(":")[0][:40]}
    return out


def health_problems(con, now: datetime | None = None, inbox: str | None = None) -> list:
    """[(알림 키, 메시지)] — 연속 실패·연속 0건·노트북 공백."""
    now = now or datetime.now(timezone.utc)
    out = []
    for src, rs in sorted(_recent_runs(con, now).items()):
        if len(rs) < FAIL_STREAK_K and len(rs) < ZERO_STREAK:
            continue
        if len(rs) >= FAIL_STREAK_K and not any(ok for ok, _, _ in rs[:FAIL_STREAK_K]):
            out.append((f"fail:{src}", f"수집처 {src} 가 {FAIL_STREAK_K}회 연속 실패했어요. 마지막 오류: {rs[0][2] or '-'}"))
        elif (len(rs) >= ZERO_STREAK and not src.startswith(store.EXPECTED_ZERO_OK)
              and all(ok and not n and not (err or "").startswith("idle") for ok, n, err in rs[:ZERO_STREAK])):
            why = ("페이지는 열렸는데(차단 아님) 상품을 못 읽었어요. 노트북에서 collect_blocked.py --probe 로 확인해 주세요."
                   if src.startswith("laptop:") else "페이지 구조가 바뀌었을 수 있어요.")
            out.append((f"zero:{src}", f"수집처 {src} 가 {ZERO_STREAK}회 연속 0건이에요. {why}"))
    # 일부 항목만 형식이 깨지는 경우(연속 0건 감시가 못 잡는다): 최근 24시간 읽은 것 대비 건너뛴 비율
    since = (now - timedelta(hours=SKIP_WINDOW_H)).astimezone(timezone.utc).isoformat(timespec="seconds")
    for src, sk, tot in con.execute(
            "SELECT source, SUM(COALESCE(n_skipped,0)), SUM(n_deals + COALESCE(n_skipped,0)) FROM source_run "
            "WHERE started_at >= ? GROUP BY source "
            "HAVING SUM(n_deals + COALESCE(n_skipped,0)) >= ? "
            "AND SUM(COALESCE(n_skipped,0)) * 1.0 / SUM(n_deals + COALESCE(n_skipped,0)) > ?",
            (since, SKIP_MIN_TOTAL, SKIP_RATIO)).fetchall():
        out.append((f"skip:{src}", f"수집처 {src} 에서 최근 {SKIP_WINDOW_H}시간 항목 {tot}개 중 {sk}개를 형식 오류로 "
                                    f"못 읽었어요. 페이지·피드 형식이 바뀌었을 수 있어요."))
    # 슬릭딜 알림은 하루 여러 통 온다. 하루 내내 0건이면 메일함 설정이 틀린 것 (email: 은 위의 0건 감시에서 빠진다)
    first, total = con.execute("SELECT MIN(started_at), SUM(n_deals) FROM source_run WHERE source='email:sd_alert' "
                               "AND started_at >= ?", ((now - timedelta(hours=25)).astimezone(timezone.utc)
                                                       .isoformat(timespec="seconds"),)).fetchone()
    if first and not total and now - datetime.fromisoformat(first) >= timedelta(hours=23):
        out.append(("sd-alert:silent", "슬릭딜 알림 메일이 24시간째 0건이에요. NAS 가 읽는 Gmail 계정에 "
                    "알림 메일이 도착하는지(전달 설정·RADAR_IMAP_USER) 확인해 주세요."))
    for host, hb in sources.laptop_heartbeats(inbox).items():
        age = (now - datetime.fromisoformat(hb["mtime"])).total_seconds() / 60
        if age > LAPTOP_STALE_MIN:
            out.append((f"laptop:{host}", f"노트북 {host} 수집기가 {int(age)}분째 소식이 없어요. 노트북이 켜져 있는지 확인해 주세요."))
    return out


def check_health(con, now: datetime | None = None, send=None) -> list:
    """문제를 찾아 알린다. 같은 키는 ALERT_DEDUPE_HOURS 에 1번만. 보낸 키 목록을 돌려준다."""
    now = now or datetime.now(timezone.utc)
    send = send or (lambda text: notify.send(text, True))
    sent = []
    for key, msg in health_problems(con, now):
        row = con.execute("SELECT sent_at FROM health_alert WHERE key=?", (key,)).fetchone()
        if row and now - datetime.fromisoformat(row[0]) < timedelta(hours=ALERT_DEDUPE_HOURS):
            continue
        try:
            send("⚠️ " + msg)
        except Exception as e:
            print(f"[감시] 알림 실패: {type(e).__name__}")
            continue
        con.execute("INSERT OR REPLACE INTO health_alert(key, sent_at) VALUES (?,?)",
                    (key, now.isoformat(timespec="seconds")))
        sent.append(key)
    con.commit()
    if sent:
        print(f"[감시] 알림 {len(sent)}건: {', '.join(sent)}")
    return sent


def in_publish_slot(now: datetime | None = None) -> bool:
    # 한국시간(KST) 시각으로 판정. 서버가 UTC여도 한국 기준으로 맞춘다.
    base = now or datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    h = base.astimezone(KST).hour
    return any(a <= h < b for a, b in PUBLISH_SLOTS)


def _drop_rss_duplicates(con, raw: list, inbox: list, report: list | None = None) -> list:
    """노트북 결과 중 같은 deal_key 가 이번 회차나 deal_log 에 슬릭딜 RSS 출처로 이미 있으면 버린다.

    단, RSS 에는 정가가 거의 없어 그냥 버리면 할인율을 못 구한다. 노트북이 읽은 정가는 살린다:
    이번 회차의 RSS 딜에는 채워 넣는다. 과거 기록이 제외 규칙에는 안 걸렸는데 한 번도 50점에 못 미쳤으면
    (= 게시된 적 없음) 노트북 딜을 남겨 채점한다. 규칙으로 제외된 글은 계속 버린다."""
    rss = {store.deal_key(d): d for d in raw if (d.source or "").startswith("slickdeals")}
    out = []

    def note(d, k, result="", detail=""):
        if report is not None:
            report.append({"key": k, "source": d.source, "title": (d.title or "")[:80], "url": d.url,
                           "result": result, "detail": detail})

    for d in inbox:
        k = store.deal_key(d)
        if k in rss:
            r = rss[k]
            if not r.price_list and d.price_list and r.price_current and d.price_list > r.price_current:
                r.price_list = d.price_list
            note(d, k, "중복", "이번 회차 RSS·알림 메일에 있음")
            continue
        try:
            row = con.execute("SELECT hard_pass, score_max FROM deal_log WHERE deal_key=? AND source LIKE 'slickdeals%'",
                              (k,)).fetchone()
        except Exception:
            row = None
        if not row or (row[0] and (row[1] or 0) < 50):
            out.append(d)
            note(d, k)                       # 결과는 채점 뒤에 채운다
        else:
            note(d, k, "중복", f"과거 기록: 규칙통과={row[0]} 최고점={row[1]}")
    # 핫딜 게시판(추천 점수 8 이상)에서도 본 글은 표시한다 → 딜보드 브랜드 상한에서 뺀다. 어느 쪽 딜이 남아도 유지.
    hot = {store.deal_key(d) for d in inbox if d.source == "laptop:slickdeals_hot"}
    for d in inbox + list(rss.values()):
        if store.deal_key(d) in hot:
            d.signals = {**(d.signals or {}), "sd_hot": True}
    return out


def _carry_hot_flag(fresh: dict, old_rows: list) -> None:
    """첫 화면만 다시 읽은 회차가 딜보드 행을 덮어써도 게시판 표시는 남긴다."""
    for row in old_rows:
        key = _deal_id(row)
        if key in fresh and (row.get("signals") or {}).get("sd_hot"):
            fresh[key]["signals"] = {**(fresh[key].get("signals") or {}), "sd_hot": True}


def _write_inbox_report(report: list, scored: list, folder: str | None = None) -> None:
    """노트북이 보낸 글마다 어떻게 됐는지 공유 폴더 _report/ 에 남긴다(NAS 에 접속하지 않고 확인하는 용도).
    수집처별 최신 1개만 둔다. 게시 판단에는 쓰지 않으며, 실패해도 수집을 멈추지 않는다."""
    folder = folder or sources.SD_IMPORT_DIR
    if not report or not os.path.isdir(folder):
        return
    try:
        by_key = {(store.deal_key(d), d.source): d for d in scored}
        by_source: dict = {}
        for e in report:
            d = by_key.get((e["key"], e["source"]))
            if not e["result"]:
                if d is None:
                    e["result"] = "처리에서 빠짐"
                elif fe.should_publish(d):
                    e["result"], e["detail"] = "게시", f"{d.score}점"
                elif not d.passed_hard_filter:
                    e["result"], e["detail"] = "규칙 제외", d.reject_reason or ""
                else:
                    e["result"], e["detail"] = "점수 미달", f"{d.score}점"
            name = re.sub(r"[^a-z0-9_-]", "-", e["source"].split(":")[-1].lower())
            by_source.setdefault(name, []).append({k: v for k, v in e.items() if k != "key"})
        out = os.path.join(folder, "_report")
        os.makedirs(out, exist_ok=True)
        for name, items in by_source.items():
            tmp = os.path.join(out, name + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "items": items},
                          f, ensure_ascii=False, indent=1)
            os.replace(tmp, os.path.join(out, name + ".json"))
    except Exception as ex:
        print(f"[inbox] 처리 결과 기록 실패: {type(ex).__name__}")


def _collect(con, tier: str, source: str, label: str, fn, log: bool = True, idle=None) -> list:
    """수집처 하나를 부르고 source_run 에 결과를 남긴다. 예외는 실패로 기록하고 빈 목록을 돌려준다.
    log=False 는 함수가 스스로 세분된 기록을 남기는 경우(메일 계정별, 노트북 파일별).
    idle() 이 0 이 아닌 값을 주면(페이지는 정상 파싱했는데 신규 글이 없어 0건) error 에 'idle' 로 남겨 '연속 0건' 경보에서 뺀다."""
    parse_stats.take()                      # 앞선 수집의 잔여를 비운다
    try:
        got = fn() or []
    except Exception as e:
        print(f"[{tier}] {label} 수집 오류: {type(e).__name__}: {e}")
        if log:
            store.log_run(con, source, False, 0, f"{type(e).__name__}: {e}", skipped=parse_stats.take())
        return []
    if log:
        seen = 0 if got or idle is None else idle()
        store.log_run(con, source, True, len(got), f"idle: 파싱 {seen}건·신규 0" if seen else "", skipped=parse_stats.take())
    if got:
        print(f"[{tier}] {label} {len(got)}건 추가")
    return got


def _enriched_slickdeals(con, fetch, tier: str, label: str):
    def run():
        got = fetch()
        if got:
            try:   # 글 상세에서 정가·브랜드·카테고리 보강 (RSS엔 정가가 거의 없다)
                sources.enrich_slickdeals(got, con)
            except Exception as e:
                print(f"[{tier}] {label} 상세 보강 오류: {type(e).__name__}: {e}")
        return got
    return run


def run_tier(tier: str, con) -> tuple[list, list]:
    """한 티어를 수집→스코어링→중복제거. (발행대상, 전체) 반환."""
    print(f"\n{'='*54}\n[{tier}] 수집 시작  {datetime.now():%Y-%m-%d %H:%M:%S}\n{'='*54}")
    raw = _collect(con, tier, f"watchlist:{tier}", "관심 사이트", lambda: sources.fetch_watchlist(tiers=(tier,)))
    inbox_report: list = []

    if tier == "T1":
        # 슬릭딜 공개 RSS(frontpage/popular) — 커뮤니티가 검증한 가장 뜨거운 딜. 아마존 코드딜의 원천.
        raw += _collect(con, tier, "slickdeals_rss", "Slickdeals RSS",
                        _enriched_slickdeals(con, sources.fetch_slickdeals, tier, "Slickdeals"))
        # Woot 공식 API (WOOT_API_KEY 있을 때만). 키가 있으면 fetch_watchlist 가 woot.com 렌더 경로를 건너뛴다.
        if os.environ.get("WOOT_API_KEY"):   # 키가 없으면 수집 자체가 없으니 기록도 남기지 않는다(0건 오경보 방지)
            raw += _collect(con, tier, "woot_api", "Woot API", sources.fetch_woot)
        # 슬릭딜 딜 알림 메일 — 사용자가 슬릭딜에 걸어둔 키워드 알림. 시간 민감해서 T1 주기.
        raw += _collect(con, tier, "email:sd_alert", "슬릭딜 알림 메일",
                        _enriched_slickdeals(con, sources.fetch_slickdeals_alerts, tier, "슬릭딜 알림"))
        # 뉴스레터 메일(Gmail·네이버 계정 목록) — 메이시스 세일 메일이 네이버로 와서 10분 주기로 읽는다(G5).
        raw += _collect(con, tier, "email", "이메일 뉴스레터", lambda: sources.fetch_email(con), log=False)
        # 노트북 수집 결과(sd-inbox/*.json). 같은 딜이 슬릭딜 RSS 에 있으면 RSS 쪽을 쓴다(작성자 결정).
        raw += _collect(con, tier, "laptop", "노트북 수집",
                        lambda: _drop_rss_duplicates(con, raw, sources.fetch_inbox_deals(con), inbox_report), log=False)

    if tier == "T2":
        # DealsOfAmerica·DealNews·TechBargains(애그리게이터)와 제휴 상품피드. 모두 정적 다운로드라 빠르다.
        raw += _collect(con, tier, "dealsofamerica", "DealsOfAmerica", sources.fetch_dealsofamerica)
        raw += _collect(con, tier, "dealnews", "DealNews", sources.fetch_dealnews)
        raw += _collect(con, tier, "techbargains", "TechBargains", sources.fetch_techbargains)

        # 일본 직구 딜(jp.py) — 커뮤니티 모음 사이트는 '발견용', 판매처 상품 주소가 있는 딜만 공개한다.
        # 12/12 landed-judge 에서 호출이 빠졌던 것을 되살렸다. JP_ENABLE=0 이면 수집도 기록도 하지 않는다(0건 오경보 방지).
        if os.environ.get("JP_ENABLE", "1").strip() not in ("0", "off", "false"):
            import jp
            raw += _collect(con, tier, "jp", "일본 딜", jp.fetch_all, idle=jp.parsed_count)

        import sources_feed
        if sources_feed._load_config():      # 등록된 피드가 없으면 회차를 남기지 않는다(매번 0건 → 헛경보)
            raw += _collect(con, tier, "affiliate_feed", "제휴 상품피드", sources_feed.fetch_feeds)

    # Shopify 공개 상품 목록(products.json) — Shop Simon 아웃렛 등. 2시간 주기(T3).
    if tier == "T3":
        def _shopify():
            import sources_shopify
            return sources_shopify.fetch_shopify_deals()
        raw += _collect(con, tier, "shopify", "Shopify 스토어", _shopify)
        # 패션·스니커즈 딜 서브레딧(공식 OAuth). 키가 없으면 수집도 기록도 하지 않는다(0건 오경보 방지).
        if (os.environ.get("REDDIT_CLIENT_ID") and os.environ.get("REDDIT_CLIENT_SECRET")) or os.environ.get("REDDIT_PULLPUSH") == "1":
            raw += _collect(con, tier, "reddit_fashion", "Reddit 패션 딜", sources.fetch_reddit_fashion)
        # CamelCamelCamel 아마존 가격 하락 RSS — 429 방지로 2시간 주기(T3)에 한 번만 부른다. CAMEL_RSS=0 으로 끈다.
        if os.environ.get("CAMEL_RSS", "1") != "0":
            raw += _collect(con, tier, "camelcamelcamel", "CamelCamelCamel", sources.fetch_camel)

    if not raw:
        print(f"[{tier}] 수집 0건")
        return [], []

    # 수집 시점 정규화: 무의미 제목·가격 없음·할인 역전을 입구에서 정리한다(deal_writer 사후 게이트 부담 감소)
    n0 = len(raw)
    raw = [d for d in (fe.normalize_raw_deal(x) for x in raw) if d]
    if len(raw) < n0:
        print(f"[{tier}] 정규화: {n0 - len(raw)}건 제외(무의미 제목·가격 없음)")
    if not raw:
        return [], []

    # 이메일로 확보한 프로모션 코드를 크롤링 상품에 적용.
    # "이 사이트 30% 추가할인" 공지가 "이 상품 실구매가 $24.49" 로 구체화된다.
    n = store.apply_promos(con, raw)
    if n:
        print(f"[코드] {n}건에 프로모션 코드 적용")

    # 가격 스냅샷 적재 → 축적된 이력으로 보강 (스펙 B항목 활성화 경로)
    store.record_prices(con, raw)
    raw = store.enrich_with_history(con, raw)

    # 슬릭딜 추천 증가 속도(초기 반응) → 점수 신호
    try:
        k = store.track_slickdeals(con, raw)
        if k:
            print(f"[슬릭딜] 추천 추이 {k}건 갱신")
    except Exception as e:
        print(f"[슬릭딜] 추천 추이 오류: {type(e).__name__}: {e}")

    # 가격 이상치 정리(제목 가격·95% 초과 할인)를 총액 계산 전에 한다 — 판정이 정리된 가격을 보게.
    # score_deal 도 다시 부르지만 같은 결과다(멱등). 일본 딜은 jp.score 가 따로 본다.
    for d in raw:
        if getattr(d, "country", "US") != "JP" and (d.currency or "").upper() != "JPY":
            fe.sanitize_prices(d)

    # 환율 정규화 + 관부가세 → 한국 도착 총액
    raw = pricing.enrich(raw)

    # 한국 도착 총액 판정(fit → 총액 → B → A). 채점 전에 해서, V2 에선 국내가가 채점(H2)에도 쓰인다.
    # JUDGE_V2=0 이면 결과는 딜 필드에만 남고 게시는 기존 점수 기준 그대로.
    try:
        n_v2 = fe.judge_all(raw, con)
        print(f"[판정] 새 규칙 통과 {n_v2}/{len(raw)}")
    except Exception as e:
        print(f"[판정] 오류: {type(e).__name__}: {e}")

    scored = fe.process(raw)

    # 레딧 과거 가격(보조 지표) — 아직 알림 안 간 유력 후보만 조회하고, 결과를 반영해 다시 채점한다.
    try:
        import reddit_price
        cands = [d for d in scored if d.passed_hard_filter and d.score >= 60 and d.price_current
                 and getattr(d, "country", "US") != "JP"]          # 레딧 기록은 미국 달러 가격 기준
        cands = store.filter_new(con, cands)
        if cands and reddit_price.annotate(cands):
            ids = {id(d) for d in cands}
            scored = [fe.score_deal(d) if id(d) in ids else d for d in scored]
    except Exception as e:
        print(f"[레딧] 과거 가격 조회 오류: {type(e).__name__}: {e}")

    # detected_at = '처음 본 시각', last_seen = '지금' 으로 설정 → 최신순 정렬과
    # 신선도(오래된 딜 제외)가 제대로 동작한다.
    try:
        store.apply_first_seen(con, scored)
    except Exception as e:
        print(f"[신선도] first_seen 설정 오류: {type(e).__name__}: {e}")

    try:                            # 모음 사이트 글에 판매처 주소가 없으면 판매처 공식 API(베스트바이·이베이, 키가 있을 때만)로 찾는다
        import retailer_lookup
        retailer_lookup.new_run()
        n_rl = retailer_lookup.apply(con, scored)
        if n_rl:
            print(f"[판매처조회] 직접 주소 {n_rl}건 확보")
    except Exception as e:
        print(f"[판매처조회] 오류: {type(e).__name__}: {e}")

    # 제휴 추적 링크로 변환(수익화). 원본 url은 중복제거에 쓰이므로 보존하고,
    # 표시·발송용 buy_url 만 채운다. 제휴 설정이 없으면 원본과 동일하다.
    try:
        import affiliate
        for d in scored:
            # 슬릭딜 글 안에서 판매처 상품 주소를 찾았으면 그쪽으로 보낸다(제휴 태그도 거기에 붙는다)
            direct = (d.signals or {}).get("direct_url") if isinstance(d.signals, dict) else ""
            d.buy_url = affiliate.wrap(direct or d.url, d.source)
    except Exception as e:
        print(f"[제휴] 링크 변환 오류: {type(e).__name__}: {e}")

    # 딜 로그: 발행 여부와 무관하게 점수 매긴 모든 딜을 deal_log 에 쌓는다(판정 통계·낙타류 서비스용 자산)
    import deal_log
    deal_log.log_deals(con, scored)

    _write_inbox_report(inbox_report, scored)

    publishable = [d for d in scored if fe.should_publish(d)]
    fresh = store.filter_new(con, publishable)

    print(f"[{tier}] 수집 {len(scored)} → 발행대상 {len(publishable)} → 신규 {len(fresh)}")
    return fresh, scored


def dispatch(fresh: list, con, pending: list, force: bool = False) -> list:
    """
    FLASH와 슬릭딜 알림 메일 딜은 즉시, 나머지는 슬롯에 맞춰 발송. 남은 건 pending 으로 돌려준다.
    force=True 면 슬롯을 무시하고 즉시 발송한다(수동 테스트 실행용).
    """
    # 사용자가 직접 건 슬릭딜 알림의 딜. 새벽(KST)은 미국 낮이라 슬롯까지 미루면 품절된다(12/13).
    mail_keys = {store.deal_key(d) for d in fresh
                 if getattr(d, "collection_method", "") == "email" and (d.source or "").startswith("slickdeals:")}

    # 첫 화면에는 며칠 된 글이 남아 있다 → 24시간 지난 것은 알림에서만 뺀다(딜보드는 그대로).
    n_before = len(fresh)
    fresh = [d for d in fresh if not store.stale_sd_front(con, d)]
    if n_before > len(fresh):
        print(f"[알림] 24시간 지난 슬릭딜 첫 화면 딜 {n_before - len(fresh)}건 제외")

    # 알림도 변형·도배를 정리해서 보낸다(한 번에 Adornia 10건 쏟지 않도록).
    try:
        import curate
        from dataclasses import asdict
        keep = {d["url"] for d in curate.curate([asdict(x) for x in fresh])}
        fresh = [x for x in fresh if x.url in keep]
    except Exception as e:
        print(f"[큐레이션] 알림 정리 오류: {type(e).__name__}: {e}")

    # 텔레그램은 '구매 가치'가 있는 딜만 — 세일 공지·할인율 모름·무명 잡화·브랜드 오인식·저가 단품 제외,
    # 70점 이상만, 같은 브랜드 2건까지, 한 번에 최대 8건 (alert_gate.py). 딜보드는 지금처럼 넓게 둔다.
    try:
        import alert_gate
        over: list = []
        fresh = alert_gate.select(fresh, alert_gate.sent_today(con), over)
        if over:
            alert_gate.stash_overflow(con, over)       # 일일 예산 초과분 → 저녁 요약
        import notify
        alert_gate.flush_digest(con, notify.send)
    except Exception as e:
        print(f"[알림 게이트] 오류 — 이번 실행은 게이트 없이 진행: {type(e).__name__}: {e}")

    flash, rest, seen = [], [], set()
    for d in fresh:
        k = store.deal_key(d)
        if k in seen:                       # 같은 글이 RSS 와 알림 메일 양쪽에서 옴 → 1번만
            continue
        seen.add(k)
        (flash if d.urgency == "FLASH" or k in mail_keys else rest).append(d)

    if flash:
        print(f"[FLASH·알림메일]  {len(flash)}건 즉시 발송")
        membership.publish(flash, con)      # 유료 즉시 / 무료 지연
        store.mark_notified(con, flash)

    pending = pending + rest
    if pending and (force or in_publish_slot()):
        print(f"[발송] 대기 {len(pending)}건 발송"
              + ("  (테스트 실행이라 슬롯 무시)" if force and not in_publish_slot() else ""))
        membership.publish(pending, con)
        store.mark_notified(con, pending)
        pending = []
    elif rest:
        print(f"[대기] 슬롯 밖 - {len(rest)}건 대기열 적재 (누적 {len(pending)})")
    return pending


# 마지막으로 관측한 뒤 이 시간이 지나도록 다시 안 잡히면 딜보드에서 내린다
# (활성 유지 판단 — last_seen 기준).
BOARD_TTL_HOURS = int(os.environ.get("RADAR_BOARD_TTL_HOURS", "48"))
# '처음 본 지' 이 일수를 넘긴 딜은 오래된 딜로 보고 딜보드에서 제외한다(신선도).
# DoA·리테일러가 같은 딜을 몇 주씩 걸어둬도, 오래된 건 안 보이게 한다.
BOARD_STALE_DAYS = float(os.environ.get("RADAR_BOARD_STALE_DAYS", "10"))


def _reddit_stats(pipe_old: dict) -> dict:
    try:
        import reddit_price
        st = dict(reddit_price.STATS)
    except Exception:
        st = {}
    if not st.get("queried") and pipe_old.get("reddit"):
        return pipe_old["reddit"]
    return st


def _deal_id(d: dict) -> str:
    base = (d.get("url") or "").split("?")[0].rstrip("/")
    # 슬릭딜은 스레드 번호로 통일 — 예전 슬러그 주소 행과 새 표준형 행이 중복되지 않게
    base = sources.slickdeals_canonical(base)
    return base or f"{d.get('source')}:{d.get('title')}"


def _age_hours(now, iso: str) -> float:
    try:
        return (now - datetime.fromisoformat(iso)).total_seconds() / 3600
    except (TypeError, ValueError):
        return 0.0


EMAIL_MONITOR_HOURS = 72      # 메일 수집 기록을 이 시간만큼 남긴다
EMAIL_MONITOR_MAX = 80


def _made_up_price(source: str, list_price) -> bool:
    """예전 뉴스레터 파서가 가격 없는 세일 공지에 붙인 가상 정가($100). 남아 있는 기록을 내린다(2026-12-31)."""
    return list_price == 100.0 and not (source or "").startswith("slickdeals")


def _email_monitor(all_deals: list, old: dict, now) -> dict:
    """
    메일(슬릭딜 알림·뉴스레터)로 들어온 딜을 '발행 여부와 탈락 사유'까지 남긴다.
    딜보드에는 통과한 것만 보이므로, 메일 수집이 실제로 얼마나 도는지 보려면 이 기록이 필요하다.
    공개 파일이므로 링크는 쿼리(추적 파라미터)를 떼고, 제목·가격·점수만 남긴다.
    """
    prev = old.get("email_monitor") or {}
    status = dict(prev.get("status") or {})
    try:
        import sources_email
        status.update(sources_email.STATUS)
    except Exception:
        pass

    rows = {r.get("url"): r for r in (prev.get("recent") or []) if r.get("url")}
    for d in all_deals:
        r = d if isinstance(d, dict) else asdict(d)
        if r.get("collection_method") != "email":
            continue
        url = sources.slickdeals_canonical((r.get("url") or "").split("?")[0])
        if not url:
            continue
        pub = fe.should_publish(d) if not isinstance(d, dict) else bool(r.get("passed_hard_filter"))
        keep = rows.get(url, {})
        rows[url] = {
            "url": url,
            "source": r.get("source"),
            "title": (r.get("title") or "")[:120],
            "price": r.get("price_current"),
            "list_price": r.get("price_list"),
            "discount_pct": r.get("discount_pct"),
            "krw": r.get("krw_effective"),
            "kr_lowest": r.get("kr_lowest_price"),
            "score": r.get("score"),
            "published": pub,
            "reject_reason": r.get("reject_reason") or "",
            "first_seen": keep.get("first_seen") or now.isoformat(timespec="seconds"),
            "last_seen": now.isoformat(timespec="seconds"),
        }
    recent = [r for r in rows.values()
              if _age_hours(now, r.get("first_seen", "")) <= EMAIL_MONITOR_HOURS
              and not _made_up_price(r.get("source"), r.get("list_price"))]
    recent.sort(key=lambda r: r.get("first_seen", ""), reverse=True)
    recent = recent[:EMAIL_MONITOR_MAX]
    return {
        "status": status,
        "recent": recent,
        "totals": {
            "collected_72h": len(recent),
            "published_72h": sum(1 for r in recent if r.get("published")),
        },
    }


# 운영자 픽: 텔레그램 접수 봇에 직접 전달한 딜(threads/inbox.json 의 board_picks) — 2026-12-01
# 지금까지는 스레드에만 올라가고 딜보드에는 빠졌다(11/24~30 접수 87건 중 36건이 딜보드에 한 번도 안 뜸:
# 메이시스·딜스오브아메리카·아마존 단축링크·노드스트롬 등 엔진 수집 경로가 없는 곳).
# 엔진으로 다시 채점하고 signals.editor_pick 을 붙여 점수와 관계없이 딜보드에 올린다.
PICK_HOURS = int(os.environ.get("RADAR_PICK_HOURS", "72"))
INBOX_JSON = os.path.join(os.path.dirname(__file__), "..", "threads", "inbox.json")


def _editor_picks(now) -> dict:
    out = {}
    try:
        with open(INBOX_JSON, encoding="utf-8") as f:
            st = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return out
    from dataclasses import fields as _fields
    names = {f.name for f in _fields(fe.Deal)}
    for v in (st.get("board_picks") or {}).values():
        try:
            if _age_hours(now, v.get("created", "")) > PICK_HOURS:
                continue
            raw = dict(v.get("deal") or {})
            if not raw.get("url") or raw.get("price_current") is None:
                continue
            # 딜보드 카드는 할인율이 핵심 — 정가를 못 읽은 접수 딜은 스레드에만 두고 딜보드에는 올리지 않는다
            if not raw.get("price_list") and not raw.get("passed_hard_filter"):
                continue
            # 제목을 못 읽고 쇼핑몰 이름만 남은 경우(예: "Amazon.com")도 제외
            if (raw.get("title") or "").strip().lower() in ("amazon.com", "amazon", "macy's", "macys.com", ""):
                continue
            # 접수 봇이 상품 페이지에서 직접 읽은 딜은 엔진 필드 일부가 없다(source_tier 등) → 기본값
            raw.setdefault("source", raw.get("store_name") or "telegram")
            raw.setdefault("source_tier", "T2")
            raw.setdefault("title", raw.get("url"))
            raw.setdefault("collection_method", "telegram_pick")
            # 12/04: 접수 때 브랜드 조각이 제목에 남은 딜('Lauren Lauren Mens …')을 정리하고,
            #        상품 페이지 기준 'etc' 로 접수된 딜은 엔진이 카테고리를 다시 정하게 한다(메이시스 → 패션)
            # 접수 때 저장한 Nordstrom 브랜드에 상품명 첫 단어가 붙은 것('… Three')을 떼어 낸다
            if "nordstrom" in raw["url"]:
                fixed = parsers._slug_to_brand(raw["url"], raw.get("title") or "")
                if fixed and str(raw.get("brand") or "").lower().startswith(fixed.lower() + " "):
                    raw["brand"] = fixed
            if raw.get("brand"):
                raw["title"] = brands.clean_title(raw["title"], raw["brand"])
            if raw.get("category") in ("", "etc", None):
                raw["category"] = ""
            d = fe.Deal(**{k: raw[k] for k in raw if k in names})
            d.signals = dict(d.signals) if isinstance(d.signals, dict) else {}
            orig_cat = (v.get("deal") or {}).get("category") or "etc"
            fe.score_deal(d)
            if not d.passed_hard_filter and not raw.get("category"):
                d.category = orig_cat          # 새 카테고리의 브랜드·할인 문턱에 걸리면 예전 분류로 되돌려 채점
                fe.score_deal(d)
            row = asdict(d)
            row["signals"]["editor_pick"] = True
            if not row.get("urgency"):
                row["urgency"] = "STEADY"          # 점수가 낮아도 운영자가 고른 딜이므로 '괜찮은 딜'로 표시
            row["detected_at"] = raw.get("detected_at") or v.get("created")
            row["last_seen"] = now.isoformat()
            if raw.get("title_kr"):
                row["title_kr"] = raw["title_kr"]
            out[_deal_id(row)] = row
        except Exception as e:
            print(f"[운영자 픽] 건너뜀 {type(e).__name__}: {e}")
    return out


def write_board(all_deals: list) -> None:
    """
    딜보드용 JSON 갱신.

    중요: 각 티어(T1/T2/T3/T4)는 자동 실행 시 별도 프로세스로 돈다.
    그래서 이번 실행분만 쓰고 덮어쓰면, T1이 마지막에 돌 때 딜보드가
    아마존 몇 건으로 줄어든다(실제로 발생). 기존 파일과 **병합**하고
    오래된 것만 걷어내야 한다.
    """
    now = datetime.now(timezone.utc)
    fresh = {}
    for d in all_deals:
        if fe.should_publish(d):
            row = asdict(d)
            fresh[_deal_id(row)] = row

    picks = _editor_picks(now)
    for key, row in picks.items():
        if key in fresh:
            fresh[key].setdefault("signals", {})
            if isinstance(fresh[key]["signals"], dict):
                fresh[key]["signals"]["editor_pick"] = True
        else:
            fresh[key] = row
    if picks:
        print(f"[운영자 픽] 텔레그램 접수 {len(picks)}건 딜보드 반영")

    # 기존 딜보드 읽어서 병합 (이번에 안 돈 티어의 딜을 살린다).
    # 살릴지 판단은 '마지막으로 본 시각(last_seen)' 기준 — 최근까지 활성이면 유지.
    merged = dict(fresh)
    old: dict = {}
    try:
        with open(WEB_JSON, encoding="utf-8") as f:
            old = json.load(f)
        _carry_hot_flag(merged, old.get("deals", []))
        for row in old.get("deals", []):
            key = _deal_id(row)
            if key in merged:
                continue                      # 이번 수집분이 최신이므로 우선
            sig = row.get("signals") or {}
            if row.get("country", "US") != "JP" and not sig.get("editor_pick") \
                    and fe.unbuyable_reason(row.get("title") or ""):
                continue                      # 필터 도입 전에 올라간 픽업·회원 전용 딜을 내린다
            if row.get("country", "US") != "JP" and not sig.get("editor_pick") \
                    and not fe.penalize_used_row(row):
                continue                      # 감점 도입 전 리퍼: 감점하고, 기준 미달이면 내린다
            if not sig.get("editor_pick") and generic_parser.is_category_url(row.get("url")):
                continue                      # 상품이 아닌 모음 페이지가 딜로 올라간 것을 내린다
            if row.get("collection_method") == "email" and _made_up_price(row.get("source"), row.get("price_list")):
                continue
            seen = row.get("last_seen") or row.get("detected_at", "")
            if _age_hours(now, seen) <= BOARD_TTL_HOURS:
                merged[key] = row
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    # 신선도 컷: '처음 본 지' 오래된 딜은 제외(재수집돼도 계속 보이던 15일 된 딜 제거).
    stale_h = BOARD_STALE_DAYS * 24
    kept = [r for r in merged.values()
            if _age_hours(now, r.get("detected_at", "")) <= stale_h]

    # 색상/사이즈 변형 묶기 + 브랜드 도배 상한 (Adornia ×10 같은 문제 정리)
    try:
        import curate
        curated = curate.curate(kept)
    except Exception as e:
        print(f"[큐레이션] 오류: {type(e).__name__}: {e}")
        curated = kept
    # 운영자가 고른 딜은 큐레이션(브랜드 도배 상한·변형 묶기)에서 빠지지 않게 되살린다
    have = {_deal_id(r) for r in curated}
    curated += [r for r in kept if (r.get("signals") or {}).get("editor_pick") and _deal_id(r) not in have]

    # STEADY 60점 컷. V2 판정은 점수로 발행을 정하지 않으므로 그때는 적용하지 않는다.
    import curate, landed_cost
    if not landed_cost.judge_v2_on():
        n_before = len(curated)
        curated = curate.drop_low_steady(curated)
        print(f"[딜보드] 기준 점수 미만 STEADY {n_before - len(curated)}건 제외")

    # 슬릭딜 딜 종료 재확인 — 종료된 딜은 내리고, 판매처·직접 링크를 갱신한다 (2026-11-25)
    try:
        con_r = store.connect()
        checked = sources.recheck_slickdeals_rows(curated, con_r)
        con_r.close()
        if checked:
            import affiliate
            alive = []
            for r in curated:
                m = sources._SD_THREAD.search(r.get("url") or "")
                meta = checked.get(m.group(1)) if m else None
                if meta:
                    if meta.get("expired"):
                        continue
                    dom = meta.get("store_domain") or ""
                    if dom and r.get("source") == "slickdeals:slickdeals.net":
                        r["source"] = f"slickdeals:{dom}"
                    if meta.get("direct"):
                        r["buy_url"] = affiliate.wrap(meta["direct"], r.get("source", ""))
                    r["last_seen"] = now.isoformat()    # 슬릭딜에서 아직 살아 있음을 확인
                alive.append(r)
            print(f"[딜보드] 슬릭딜 종료 딜 {len(curated) - len(alive)}건 내림")
            curated = alive
    except Exception as e:
        print(f"[딜보드] 슬릭딜 재확인 오류: {type(e).__name__}: {e}")

    # 품절·종료·가격 변동 재확인 (설계 Phase 1). 실패해도 딜보드 갱신은 계속한다.
    try:
        import deal_watch
        con_w = store.connect()
        deal_watch.watch(curated, con_w, send=notify.send)
        con_w.close()
    except Exception as e:
        print(f"[딜보드] 상태 재확인 오류: {type(e).__name__}: {e}")

    # 카드 표시용 한글 제목(영어 원제는 title 에 그대로 둔다)
    try:
        import kr_names
        import jp, re as _re
        # 12/04: 예전 수집분 정리 — 엔/원이 애매한 가격으로 들어간 일본 딜은 내리고, 링크가 빈 일본 딜엔 검색 링크를 단다
        def _bad_jp(r):
            sig = r.get("signals") or {}
            return (r.get("country") == "JP" and sig.get("krw_posted")
                    and not _re.search(r"\d\s*(만|원)", r.get("title") or ""))
        # 12/04 사용자 결정: 판매처 상품 주소가 없는 일본 딜은 공개하지 않는다(검색·원문 링크로 대신하지 않음)
        def _no_shop(r):
            u = r.get("url") or ""
            return r.get("country") == "JP" and not (jp.jp_domain(u) and _re.search(r"/dp/|item\.rakuten|/product/|/item/", u))
        curated = [r for r in curated if not _bad_jp(r) and not _no_shop(r)]
        for r in curated:
            if r.get("country") == "JP":
                # 공개 JSON 에서 모음 사이트 고유 정보(원문 주소·검색 링크·이미지) 제거
                sig = r.get("signals") or {}
                for k in ("post_url", "search_url", "no_shop_link", "krw_posted"):
                    sig.pop(k, None)
                if r.get("image") and not jp.jp_domain(r["image"]) and "media-amazon" not in r["image"]:
                    r["image"] = ""
        for r in curated:
            if r.get("country") == "JP" or str(r.get("currency") or "").upper() == "JPY":
                # 12/04: 일본 딜 — 일본어 제목은 한국어로 번역, 가격·세일 문구는 걷어낸다
                r["title_kr"] = jp.title_kr(r.get("title") or "")
                continue
            if not r.get("brand"):      # 픽·피드에 브랜드가 비면 카드에 '백팩'만 남는다(12/14)
                r["brand"] = brands.title_brand(r.get("title") or "")
            r["title_kr"] = kr_names.board_title(r.get("brand") or "", r.get("title") or "")
    except Exception as e:
        print(f"[딜보드] 한글 제목 오류: {type(e).__name__}: {e}")

    deals = sorted(curated, key=lambda d: (d.get("stock_status") == "out_of_stock", -d.get("score", 0)))
    # 수집 공백 감시: 직전 갱신과의 간격이 길면(=실행이 멈춰 있었다면) 한 번 알린다.
    gap_min = None
    try:
        prev = old.get("generated_at") if isinstance(old, dict) else None
        if prev:
            gap_min = round((now - datetime.fromisoformat(prev)).total_seconds() / 60)
    except (TypeError, ValueError):
        gap_min = None
    if (gap_min is not None and gap_min >= GAP_ALERT_MIN
            and (os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("DEALONDO_NAS") == "1")):
        try:
            notify.send(f"⚠️ 딜 수집이 {gap_min}분 동안 멈춰 있다가 다시 돌기 시작했어요.\n"
                        + ("자주 반복되면 NAS Container Manager 에서 dealondo 컨테이너 상태를 확인해 주세요."
                           if os.environ.get("DEALONDO_NAS") == "1"
                           else "자주 반복되면 외부 트리거(cron-job.org) 설정을 확인해 주세요."), True)
        except Exception:
            pass
    pipe_old = (old.get("pipeline") or {}) if isinstance(old, dict) else {}
    tier_runs = dict(pipe_old.get("tier_last_run") or {})
    tier_runs.update(PIPELINE["tier_last_run"])
    gaps = [g for g in (pipe_old.get("recent_gaps_min") or [])][-29:]
    if gap_min is not None and gap_min > 0:
        gaps.append(gap_min)
    # 딜 상세 페이지(deal.html)용: 고정 id 와 최근 30일 가격 기록
    try:
        import hashlib
        con_h = store.connect()
        for r in deals:
            r["id"] = hashlib.sha1(_deal_id(r).encode("utf-8")).hexdigest()[:10]
            r["history"] = store.history_series(con_h, r)
            # 그림자 운영(12/26~): 추가 하락 가산점은 기록만 하고 점수·등급에는 반영하지 않는다. 분석은 deals.json 깃 이력으로.
            pct = store.drop_pct(r, now)
            if pct >= 5:
                r["shadow_drop"] = {"pct": pct, "bonus": 8 if pct >= 20 else 0}
            else:
                r.pop("shadow_drop", None)
        con_h.close()
    except Exception as e:
        print(f"[딜보드] 가격 기록 첨부 오류: {type(e).__name__}: {e}")
    try:
        fx = round(pricing.usd_krw(), 1)
    except Exception:
        fx = None
    try:
        fxj = round(pricing.jpy_krw(), 3)              # 1엔당 원(딜보드 일본 딜 환산용)
    except Exception:
        fxj = None
    try:
        con_b = store.connect()
        banner = health_banner(con_b)
        src_sum = source_summary(con_b)
        con_b.close()
    except Exception as e:
        print(f"[딜보드] 감시 배너 계산 오류: {type(e).__name__}: {e}")
        banner, src_sum = "", {}
    payload = {"generated_at": now.isoformat(), "count": len(deals), "deals": deals, "fx_usd_krw": fx,
               "banner": banner,
               "fx_jpy_krw": fxj,
               "pipeline": {"tier_last_run": tier_runs, "recent_gaps_min": gaps,
                            "reddit": _reddit_stats(pipe_old), "sources": src_sum,
                            "weekly_backup": _weekly_backup()},
               "email_monitor": _email_monitor(all_deals, old if isinstance(old, dict) else {}, now)}
    os.makedirs(os.path.dirname(WEB_JSON), exist_ok=True)
    tmp = WEB_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, WEB_JSON)                  # 원자적 교체 (중단돼도 파일 손상 없음)


def main() -> None:
    once = "--once" in sys.argv
    # --once 는 "한 사이클만 돌고 종료"(자동 실행 스케줄러가 이 방식).
    # --force-send 는 "발행 슬롯 무시하고 즉시 발송"(수동 테스트 전용).
    # 둘을 분리하지 않으면, 자동 실행이 슬롯을 무시해 아무 때나 알림이 쏟아진다.
    force_send = "--force-send" in sys.argv
    # --all 은 주기 무시하고 모든 티어를 강제로 돈다(첫 실행/수동 전량 점검용).
    force_all = "--all" in sys.argv
    only_tier = None
    if "--tier" in sys.argv:
        # 쉼표로 여러 티어 지정 가능: --tier T1,T2
        only_tier = sys.argv[sys.argv.index("--tier") + 1]

    con = store.connect()
    if "--health" in sys.argv:          # 감시만 하고 끝낸다(NAS 루프가 T1 앞에 부른다)
        check_health(con)
        try:                            # 월요일 아침 1번: 딜 수집 주간 리포트·영상 주제 후보
            import weekly_ops
            weekly_ops.maybe_send(con)
        except Exception as e:
            print(f"[주간 리포트] 오류: {type(e).__name__}: {e}")
        try:                            # 매일 23시(KST) 이후 첫 회차 1번: 오늘 수집·SNS 게시 요약
            import weekly_ops
            weekly_ops.maybe_send_daily(con)
        except Exception as e:
            print(f"[일일 리포트] 오류: {type(e).__name__}: {e}")
        try:                            # 매일 09시(KST) 이후 첫 회차 1번: 환율 + 관측 최저·국내가 차익 시황(MARKET_BRIEFING=1 일 때만)
            import market_briefing
            market_briefing.maybe_send(con)
        except Exception as e:
            print(f"[시황 브리핑] 오류: {type(e).__name__}: {e}")
        try:                            # 목표가 알림 봇(WATCH_BOT_TOKEN 이 있을 때만): 명령 처리 + 조건에 맞는 딜 알림
            import watch
            r = watch.maybe_run(con)
            if r:
                print(f"[워치] 명령 {r['commands']}건 · 알림 {r['alerts']}건")
        except Exception as e:
            print(f"[워치] 오류: {type(e).__name__}: {e}")
        return
    print(wl.summary())
    print(store.stats(con))
    print(membership.status(con))
    try:
        import renderer as _r
        mb = _r.free_mb()
        mark = "" if mb >= _r.MIN_FREE_MB * 2 else "  ← 여유가 빠듯합니다"
        print(f"[디스크] 여유 {mb:,}MB{mark}")
    except Exception:
        pass
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        print("[안내] 텔레그램 미설정 - 알림은 화면으로 출력됩니다 (SETUP.md 참고)")

    tiers = ([t.strip() for t in only_tier.split(",") if t.strip()]
             if only_tier else ["T1", "T2", "T3", "T4"])
    # 티어별 마지막 실행 시각을 DB에서 불러온다(GitHub Actions처럼 매번 새로 뜨는
    # 환경에서 '지금 돌 차례인 티어'만 골라 돌기 위해). 상주 모드에선 첫 사이클에만 영향.
    last_run = {t: 0.0 for t in tiers}
    last_run.update({t: v for t, v in store.get_tier_last_run(con).items() if t in tiers})
    # --due-only: --tier 로 티어를 지정해도 '주기가 된 것만' 돈다(CI의 빠른/느린 단계 분리용).
    due_only = "--due-only" in sys.argv
    if once and (not only_tier or due_only) and not force_all:
        due_now_list = [t for t in tiers
                        if time.time() - last_run.get(t, 0.0) >= TIER_MINUTES.get(t, 360) * 60]
        skipped = [t for t in tiers if t not in due_now_list]
        if skipped:
            print(f"[스케줄] 이번엔 {due_now_list or '없음'} 만 수집 "
                  f"(주기 안 된 티어 건너뜀: {', '.join(skipped)})")
        tiers = due_now_list
    pending: list = []
    board: dict = {}

    # 한 번의 --once 실행이 절대 넘지 않을 전체 시간 상한(초).
    # 어떤 느린 경로가 있어도 이 시간 안에 멈추고 딜보드를 저장한다 → CI 타임아웃 방지.
    run_budget = int(os.environ.get("RADAR_RUN_BUDGET_SEC", "900"))
    run_deadline = time.time() + run_budget

    while True:
        # 지연 시간이 지난 무료 채널 딜 발송
        try:
            membership.flush_due(con)
        except Exception as e:
            print(f"[티어] 무료 발송 오류: {type(e).__name__}: {e}")

        now = time.time()
        for t in tiers:
            if once and time.time() > run_deadline:
                print(f"[스케줄] 전체 시간 상한({run_budget}s) 도달 — 남은 티어는 다음 실행으로.")
                break
            due = now - last_run[t] >= TIER_MINUTES.get(t, 360) * 60
            if not (due or once):
                continue
            PIPELINE["tier_last_run"][t] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            try:
                fresh, scored = run_tier(t, con)
                pending = dispatch(fresh, con, pending, force=force_send)
                board[t] = scored
                write_board([d for lst in board.values() for d in lst])
            except OSError as e:
                # 디스크 부족(Errno 28)은 수집이 끝난 뒤 저장 단계에서 터진다.
                # 여기서 죽으면 애써 모은 딜을 통째로 잃으므로, 정리 후 안내만 남긴다.
                if getattr(e, "errno", None) == 28:
                    try:
                        import renderer
                        n = renderer.cleanup_temp()
                        print(f"[{t}] 디스크 부족 — 임시파일 {n}개 정리했습니다. "
                              f"현재 여유 {renderer.free_mb()}MB")
                    except Exception:
                        pass
                    print(f"[{t}] 디스크를 정리한 뒤 다시 실행해 주세요.")
                else:
                    print(f"[{t}] 파일 오류: {e}")
            except Exception as e:
                print(f"[{t}] 사이클 오류: {type(e).__name__}: {e}")
            last_run[t] = time.time()
            try:
                store.set_tier_last_run(con, t, last_run[t])   # 다음 실행이 주기를 안다
            except Exception:
                pass

        if once:
            # 이번에 아무 티어도 안 돌았어도(주기 미도래) 딜보드는 병합·갱신해 둔다.
            if not tiers:
                try:
                    write_board([])
                except Exception:
                    pass
            print(f"\n{store.stats(con)}")
            print("--once 완료")
            return

        time.sleep(60)


if __name__ == "__main__":
    main()

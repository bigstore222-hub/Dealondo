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
import sys, time, json, os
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
import filter_engine as fe
import brands
import store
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
KST = timezone(timedelta(hours=9))


def in_publish_slot(now: datetime | None = None) -> bool:
    # 한국시간(KST) 시각으로 판정. 서버가 UTC여도 한국 기준으로 맞춘다.
    base = now or datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    h = base.astimezone(KST).hour
    return any(a <= h < b for a, b in PUBLISH_SLOTS)


def run_tier(tier: str, con) -> tuple[list, list]:
    """한 티어를 수집→스코어링→중복제거. (발행대상, 전체) 반환."""
    print(f"\n{'='*54}\n[{tier}] 수집 시작  {datetime.now():%Y-%m-%d %H:%M:%S}\n{'='*54}")
    raw = sources.fetch_watchlist(tiers=(tier,))

    # DealsOfAmerica는 좋은 해외직구 딜이 자주 올라오는 애그리게이터다.
    # 리테일러 세일페이지에 안 잡히는 딜(아마존 코드 딜 포함)을 여기서 보완한다.
    # 제휴 상품피드(메이시스·아웃넷 등 봇차단 사이트)도 T2에서 함께 읽는다.
    # 둘 다 정적 다운로드라 빠르다.
    # 슬릭딜 공개 RSS(frontpage/popular) — 커뮤니티가 검증한 가장 뜨거운 딜.
    # 아마존 코드딜의 원천이라 자주(빠른 T1 주기) 확인한다.
    if tier == "T1":
        try:
            sd = sources.fetch_slickdeals()
            if sd:
                print(f"[{tier}] Slickdeals RSS {len(sd)}건 추가")
                try:   # 글 상세에서 정가·브랜드·카테고리 보강 (RSS엔 정가가 거의 없다)
                    sources.enrich_slickdeals(sd, con)
                except Exception as e:
                    print(f"[{tier}] Slickdeals 글 상세 보강 오류: {type(e).__name__}: {e}")
                raw = raw + sd
        except Exception as e:
            print(f"[{tier}] Slickdeals 수집 오류: {type(e).__name__}: {e}")
        # Woot 공식 API (WOOT_API_KEY 있을 때만). 키가 있으면 fetch_watchlist가
        # woot.com 렌더 경로를 건너뛰므로, 여기서 반드시 불러야 Woot이 수집된다.
        try:
            wt = sources.fetch_woot()
            if wt:
                print(f"[{tier}] Woot API {len(wt)}건 추가")
                raw = raw + wt
        except Exception as e:
            print(f"[{tier}] Woot API 수집 오류: {type(e).__name__}: {e}")
        # 슬릭딜 딜 알림 메일 — 사용자가 슬릭딜에 걸어둔 키워드 알림(FP·Fire·추천수 기준).
        # 프론트페이지 RSS에 안 뜨는 메이시스·브랜드 딜까지 잡힌다. 시간 민감해서 T1 주기.
        try:
            al = sources.fetch_slickdeals_alerts()
            if al:
                try:
                    sources.enrich_slickdeals(al, con)
                except Exception as e:
                    print(f"[{tier}] 슬릭딜 알림 상세 보강 오류: {type(e).__name__}: {e}")
                print(f"[{tier}] 슬릭딜 알림 메일 {len(al)}건 추가")
                raw = raw + al
        except Exception as e:
            print(f"[{tier}] 슬릭딜 알림 수집 오류: {type(e).__name__}: {e}")

    if tier == "T2":
        try:
            doa = sources.fetch_dealsofamerica()
            print(f"[{tier}] DealsOfAmerica {len(doa)}건 추가")
            raw = raw + doa
        except Exception as e:
            print(f"[{tier}] DoA 수집 오류: {type(e).__name__}: {e}")
        try:
            dn = sources.fetch_dealnews()
            if dn:
                print(f"[{tier}] DealNews {len(dn)}건 추가")
                raw = raw + dn
        except Exception as e:
            print(f"[{tier}] DealNews 수집 오류: {type(e).__name__}: {e}")
        try:
            tb = sources.fetch_techbargains()
            if tb:
                print(f"[{tier}] TechBargains {len(tb)}건 추가")
                raw = raw + tb
        except Exception as e:
            print(f"[{tier}] TechBargains 수집 오류: {type(e).__name__}: {e}")
        # 일본 직구 딜(12/04) — 국내 커뮤니티 모음(딜바고·알구몬·핫딜모음)의 일본 딜 + 窓の杜 기사.
        #   사이트가 막히면 그 회차만 건너뛴다. JP_ENABLE=0 으로 끌 수 있다.
        try:
            import jp
            jd = jp.fetch_all()
            if jd:
                print(f"[{tier}] 일본 딜 {len(jd)}건 추가")
                raw = raw + jd
        except Exception as e:
            print(f"[{tier}] 일본 딜 수집 오류: {type(e).__name__}: {e}")
        try:
            import sources_feed
            feed = sources_feed.fetch_feeds()
            if feed:
                print(f"[{tier}] 제휴 상품피드 {len(feed)}건 추가")
                raw = raw + feed
        except Exception as e:
            print(f"[{tier}] 제휴피드 수집 오류: {type(e).__name__}: {e}")

    # Shopify 공개 상품 목록(products.json) — Shop Simon 아웃렛 등. 2시간 주기(T3).
    if tier == "T3":
        try:
            import sources_shopify
            sh = sources_shopify.fetch_shopify_deals()
            if sh:
                print(f"[{tier}] Shopify 스토어 {len(sh)}건 추가")
                raw = raw + sh
        except Exception as e:
            print(f"[{tier}] Shopify 수집 오류: {type(e).__name__}: {e}")
        # SSENSE 한국 세일 첫 페이지(12/09) — 유럽·캐나다 명품 직구. END.는 위 Shopify 목록에 포함.
        try:
            import sources_ssense
            ss = sources_ssense.fetch_ssense_deals()
            if ss:
                print(f"[{tier}] SSENSE {len(ss)}건 추가")
                raw = raw + ss
        except Exception as e:
            print(f"[{tier}] SSENSE 수집 오류: {type(e).__name__}: {e}")

    # 이메일 뉴스레터(봇차단 사이트의 세일·코드)는 자주 안 바뀌므로 T4(6시간)에만.
    if tier == "T4":
        try:
            em = sources.fetch_email()
            if em:
                print(f"[{tier}] 이메일 뉴스레터 {len(em)}건 추가")
                raw = raw + em
        except Exception as e:
            print(f"[{tier}] 이메일 수집 오류: {type(e).__name__}: {e}")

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

    # 환율 정규화 + 관부가세 + 국내 최저가 → H2 하드필터 활성화
    raw = pricing.enrich(raw)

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

    publishable = [d for d in scored if fe.should_publish(d)]
    fresh = store.filter_new(con, publishable)

    print(f"[{tier}] 수집 {len(scored)} → 발행대상 {len(publishable)} → 신규 {len(fresh)}")
    return fresh, scored


def dispatch(fresh: list, con, pending: list, force: bool = False) -> list:
    """
    FLASH는 즉시, 나머지는 슬롯에 맞춰 발송. 남은 건 pending 으로 돌려준다.
    force=True 면 슬롯을 무시하고 즉시 발송한다(수동 테스트 실행용).
    """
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

    flash = [d for d in fresh if d.urgency == "FLASH"]
    rest = [d for d in fresh if d.urgency != "FLASH"]

    if flash:
        print(f"[FLASH]  {len(flash)}건 즉시 발송")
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


def _naver_stats(pipe_old: dict) -> dict:
    """국내 최저가(네이버) 조회가 실제로 되는지 — 키 누락·호출 실패를 딜보드 파일에서 바로 보이게."""
    try:
        st = dict(pricing.NAVER_STATS)
    except Exception:
        st = {}
    if not st.get("queried") and pipe_old.get("naver"):
        return pipe_old["naver"]          # 이번 실행에서 조회가 없었으면 직전 기록 유지
    return st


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
              if _age_hours(now, r.get("first_seen", "")) <= EMAIL_MONITOR_HOURS]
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
        for row in old.get("deals", []):
            key = _deal_id(row)
            if key in merged:
                continue                      # 이번 수집분이 최신이므로 우선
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
            r["title_kr"] = kr_names.board_title(r.get("brand") or "", r.get("title") or "")
    except Exception as e:
        print(f"[딜보드] 한글 제목 오류: {type(e).__name__}: {e}")

    deals = sorted(curated, key=lambda d: d.get("score", 0), reverse=True)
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
    payload = {"generated_at": now.isoformat(), "count": len(deals), "deals": deals, "fx_usd_krw": fx,
               "fx_jpy_krw": fxj,
               "pipeline": {"tier_last_run": tier_runs, "recent_gaps_min": gaps,
                            "naver": _naver_stats(pipe_old),
                            "reddit": _reddit_stats(pipe_old)},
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

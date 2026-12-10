#!/usr/bin/env bash
# 딜 수집·점수·딜보드 갱신·텔레그램 알림 — GitHub Actions radar.yml 과 같은 순서를 10분마다 반복
source /opt/dealondo/common.sh
prepare_repo || { sleep 300; exit 1; }
cd "$REPO_DIR"
mkdir -p /data/backup
export RADAR_DB=/data/radar.db
export RADAR_WEB_JSON="$REPO_DIR/deals.json"
# 한국 도착 총액 판정: 0 = 그림자 모드(판정만 기록, 게시는 예전 점수 기준), 1 = 새 판정으로 게시. .env 에서 바꾼다.
export JUDGE_V2="${JUDGE_V2:-0}"
# 노트북 수집 결과가 들어오는 폴더(compose 가 호스트 laptop-drop 을 여기로 붙인다)
export SD_IMPORT_DIR="${SD_IMPORT_DIR:-/data/sd-inbox}"
INTERVAL="${RADAR_INTERVAL_SEC:-600}"

# 딜 로그(deal_log) 과거분 채우기 — 처음 한 번만. 깃 이력의 deals.json 전부를 읽어 radar.db 에 쌓는다.
# 수집 루프를 막지 않도록 백그라운드로 돌리고, 끝나면 표시 파일을 남겨 다시 돌지 않게 한다.
if [ ! -f /data/.deal_log_backfilled ]; then
  ( cd "$REPO_DIR" && git fetch -q origin 2>/dev/null; cd scraper \
    && timeout 7200 python deal_log.py --backfill --db /data/radar.db \
    && touch /data/.deal_log_backfilled && log "딜 로그 과거분 채우기 완료" \
    || log "딜 로그 과거분 채우기 실패/중단 — 다음 시작 때 다시" ) &
fi

while true; do
  log_to_file radar
  start=$(date +%s)
  now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
  sync_repo

  log "⓪ 수집처 감시(연속 실패·0건·노트북 공백 → 텔레그램, 같은 알림은 6시간에 1번)"
  (cd scraper && timeout 60 python scheduler.py --health) || log "감시 실패 — 다음 회차에 다시"

  log "① 빠른 수집(T1)"
  (cd scraper && RADAR_RUN_BUDGET_SEC=240 timeout --preserve-status 300 \
     python scheduler.py --once --tier T1 --due-only) || log "T1 시간 상한 — 부분 결과로 진행"
  cp -f web/index.html index.html 2>/dev/null || true
  push "딜보드 갱신(빠른) $(now)" deals.json index.html

  log "② 나머지 수집(T2~T4, 주기 된 것만)"
  (cd scraper && RADAR_RUN_BUDGET_SEC=660 timeout --preserve-status 720 \
     python scheduler.py --once --tier T2,T3,T4 --due-only) || log "시간 상한 — 부분 결과로 진행"
  cp -f web/index.html index.html 2>/dev/null || true
  push "딜보드 갱신 $(now)" deals.json index.html

  # 가격 기록 DB 하루 1번 백업, 14일치 보관
  today="/data/backup/radar-$(date +%Y%m%d).db"
  if [ -f /data/radar.db ] && [ ! -f "$today" ]; then
    python - "$today" <<'PY' && log "DB 백업 완료" || log "DB 백업 실패"
import sqlite3, sys
src = sqlite3.connect("/data/radar.db"); dst = sqlite3.connect(sys.argv[1])
src.backup(dst); dst.close(); src.close()
PY
    ls -1t /data/backup/radar-*.db 2>/dev/null | tail -n +15 | xargs -r rm -f
  fi
  # 주 1번: 최신 일일 백업을 무결성 검사 후 weekly/ 에 8주치 보관, 결과 텔레그램(이번 주 끝났으면 바로 끝남)
  (cd scraper && timeout 300 python backup_weekly.py --backup-dir /data/backup) || log "주간 백업 오류 — 다음 회차에 다시"

  spent=$(( $(date +%s) - start ))
  wait=$(( INTERVAL - spent )); [ "$wait" -lt 30 ] && wait=30
  log "회차 끝 (${spent}초) — ${wait}초 뒤 다시"
  sleep "$wait"
done

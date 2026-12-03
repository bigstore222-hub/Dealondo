#!/usr/bin/env bash
# 딜 수집·점수·딜보드 갱신·텔레그램 알림 — GitHub Actions radar.yml 과 같은 순서를 10분마다 반복
source /opt/dealondo/common.sh
prepare_repo || { sleep 300; exit 1; }
cd "$REPO_DIR"
mkdir -p /data/backup
export RADAR_DB=/data/radar.db
export RADAR_WEB_JSON="$REPO_DIR/deals.json"
INTERVAL="${RADAR_INTERVAL_SEC:-600}"

while true; do
  start=$(date +%s)
  now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
  sync_repo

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

  log "③ 위키·댓글 DB 동기화"
  python scraper/db_sync.py deals.json || log "DB 동기화 실패 — 다음 회차에 다시"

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

  spent=$(( $(date +%s) - start ))
  wait=$(( INTERVAL - spent )); [ "$wait" -lt 30 ] && wait=30
  log "회차 끝 (${spent}초) — ${wait}초 뒤 다시"
  sleep "$wait"
done

#!/usr/bin/env bash
# 텔레그램 접수함 — 새 메시지가 있을 때만 처리하고 기록을 커밋한다.
# GitHub(2분마다 깨움) 대신 20초마다 확인하므로 링크를 보내면 수십 초 안에 처리된다.
source /opt/dealondo/common.sh
prepare_repo || { sleep 300; exit 1; }
cd "$REPO_DIR"
PEEK_SEC="${INBOX_PEEK_SEC:-20}"
OUT=/tmp/peek.out

while true; do
  log_to_file inbox
  # 스레드 토큰: 주 1회 연장하고(파일 저장), 연장된 토큰이 있으면 .env 값보다 우선 사용
  python /opt/dealondo/refresh_threads.py || true
  if [ -s /data/threads_token ]; then
    THREADS_ACCESS_TOKEN="$(cat /data/threads_token)"; export THREADS_ACCESS_TOKEN
  fi
  : > "$OUT"
  (cd scraper && GITHUB_OUTPUT="$OUT" python tg_inbox.py --peek >/dev/null 2>&1)
  if grep -q "has_work=true" "$OUT"; then
    sync_repo
    log "할 일 있음 — 처리 시작"
    (cd scraper && python tg_inbox.py --serve --minutes 9) || log "처리 중 오류 — 다음 회차에 다시"
    push "텔레그램 딜 접수 기록 $(date -u +%Y-%m-%dT%H:%M:%SZ)" threads/inbox.json threads_status.json
    sleep 30                  # 오류가 반복될 때 커밋이 쏟아지지 않게
  fi
  sleep "$PEEK_SEC"
done

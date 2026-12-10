#!/usr/bin/env bash
# 두 컨테이너(radar·inbox)가 함께 쓰는 함수. 레포는 컨테이너마다 따로 받는다(git 잠금 충돌 방지).
set -u
REPO_DIR=/work/repo
: "${GITHUB_REPOSITORY:=bigstore222-hub/Dealondo}"
: "${GITHUB_REF_NAME:=main}"
export GITHUB_REPOSITORY GITHUB_REF_NAME

# .env 를 윈도우 메모장(CRLF)으로 저장했을 때 값 끝에 붙는 \r 을 걷어낸다(토큰 인증 실패 방지)
for _v in $(compgen -e); do
  _val="${!_v}"
  if [[ "$_val" == *$'\r' ]]; then export "$_v=${_val%$'\r'}"; fi
done
unset _v _val

log() { echo "[$(date '+%F %T')] $*"; }

# 출력을 도커 로그와 함께 /data/logs/<이름>-YYYYMMDD.log 에도 남긴다(컨테이너를 다시 빌드해도 남음).
# 회차마다 부르면 날짜가 바뀐 때만 새 파일로 갈아 끼우고, 7일 지난 파일은 지운다.
LOG_DIR=/data/logs
log_to_file() {
  local f="$LOG_DIR/$1-$(date +%Y%m%d).log"
  [ "${_LOG_FILE:-}" = "$f" ] && return 0
  mkdir -p "$LOG_DIR" || return 0
  exec > >(tee -a "$f") 2>&1
  _LOG_FILE="$f"
  find "$LOG_DIR" -name "$1-*.log" -mtime +6 -delete 2>/dev/null
  return 0
}

# NAS 폴더(repo-*)는 NAS 사용자 소유, 컨테이너는 root 로 실행 → git 이 "dubious ownership" 으로
# 모든 명령(rev-parse·pull·push)을 거부한다. 컨테이너 안에서만 쓰는 설정이라 전체 허용으로 둔다.
git config --global --get-all safe.directory 2>/dev/null | grep -qx '\*' \
  || git config --global --add safe.directory '*'

# 토큰이 로그에 찍히지 않게 가린다
mask() { if [ -n "${GH_PUSH_TOKEN:-}" ]; then sed "s/${GH_PUSH_TOKEN}/***/g"; else cat; fi; }

prepare_repo() {
  if [ -z "${GH_PUSH_TOKEN:-}" ]; then
    log "GH_PUSH_TOKEN 이 비어 있습니다 — .env 를 확인하세요"; return 1
  fi
  local url="https://x-access-token:${GH_PUSH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
  if [ ! -d "$REPO_DIR/.git" ]; then
    log "레포 처음 받는 중 (몇 분 걸릴 수 있음)"
    # blob:none = 커밋 이력은 모두, 파일 내용은 필요할 때만 받는다(용량·시간 절약, 푸시 가능)
    git clone -q --filter=blob:none --branch "$GITHUB_REF_NAME" "$url" "$REPO_DIR" 2>&1 | mask
    [ -d "$REPO_DIR/.git" ] || { log "레포 받기 실패"; return 1; }
  fi
  git -C "$REPO_DIR" remote set-url origin "$url"
  return 0
}

sync_repo() {
  if ! git -C "$REPO_DIR" pull -q --rebase --autostash -X theirs origin "$GITHUB_REF_NAME" 2>&1 | mask; then
    git -C "$REPO_DIR" rebase --abort 2>/dev/null
    log "최신 받기 실패 — 이번 회차는 현재 상태로 진행"
  fi
}

push() {  # push "메시지" 파일...
  local msg="$1"; shift
  (cd "$REPO_DIR" && bash .github/scripts/push_files.sh "$msg (NAS)" "$@" 2>&1 | mask)
}

#!/bin/sh
# root 로 도는 곳(NAS 컨테이너)에서 크롬만 nobody 계정 + 빈 환경변수로 띄운다.
# 페이지가 크롬을 뚫어도 비밀키(환경변수·토큰 파일)를 읽지 못하게 하려는 것. safebrowser.py 가 부른다.
set -e
home=/tmp/dealondo-chrome
mkdir -p "$home"
chown -h 65534:65534 "$home"
for a in "$@"; do
  case "$a" in --user-data-dir=*) chown -R 65534:65534 "${a#*=}" ;; esac
done
cd "$home"
exec setpriv --reuid=65534 --regid=65534 --clear-groups \
  env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$home" LANG="${LANG:-C.UTF-8}" TZ="${TZ:-UTC}" \
  "$DEALONDO_CHROME" "$@"

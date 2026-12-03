# 딜온도 NAS 실행 이미지 (시놀로지 DS218+ · x86_64)
# 파이썬 3.12 + git + 한글 글꼴 + Playwright 크로미움(딜 카드 이미지용)
# libatomic1: Playwright 내장 node 실행에 필요(slim 이미지에는 없음)
FROM python:3.12-slim-bookworm

ENV PYTHONUTF8=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Seoul \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates tzdata fonts-noto-cjk libatomic1 libstdc++6 \
 && rm -rf /var/lib/apt/lists/*

# playwright 버전은 레포 requirements.txt 와 같게 유지한다(올릴 땐 두 곳 모두)
RUN pip install --no-cache-dir playwright==1.65.2 \
 && python -m playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*

COPY common.sh loop_radar.sh loop_inbox.sh refresh_threads.py /opt/dealondo/
RUN chmod +x /opt/dealondo/*.sh
WORKDIR /work

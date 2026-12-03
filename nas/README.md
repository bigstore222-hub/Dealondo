# 딜온도 NAS 운영 (시놀로지 DS218+)

GitHub Actions 가 하던 두 가지 일을 NAS 도커로 옮긴다.

| 컨테이너 | 하는 일 | GitHub 에서 끌 워크플로 |
|---|---|---|
| `dealondo-radar` | 10분마다 딜 수집 → 점수 → 텔레그램 알림 → `deals.json` 푸시 → Supabase 동기화 | `radar.yml` (Dealondo Radar) |
| `dealondo-inbox` | 20초마다 텔레그램 봇 확인 → 링크가 오면 스레드 글 작성·게시 → 기록 푸시 | `telegram_inbox.yml` (Dealondo 텔레그램 딜 접수) |

그대로 GitHub 에 두는 것: `threads.yml`(저녁 정보 글), `threads_deal.yml`(수동 타임딜), `wiki_build.yml`(새벽 위키), GitHub Pages(웹사이트).

**좋아지는 점**
- 텔레그램 링크 처리: 최대 2~10분 → 20초 안팎
- 가격 기록 DB(`radar.db`)가 NAS `data/` 에 계속 쌓인다 (Actions 캐시처럼 지워지지 않음). 매일 백업 14일치.
- 수집이 GitHub 예약 지연에 영향받지 않는다.

**바뀌지 않는 점**
- NAS 는 밖으로 요청만 보낸다. 공유기 포트를 열지 않는다.
- 웹사이트는 계속 GitHub Pages. NAS 는 `deals.json` 을 레포에 푸시만 한다.

---

## 1. NAS 에 폴더 만들기 (File Station)

1. `docker` 공유 폴더 안에 `dealondo` 폴더를 만든다 → `/volume1/docker/dealondo`
2. PC `F:\dealondo\Dealondo\nas\` 안의 파일을 모두 그 폴더에 복사한다
   (`Dockerfile`, `docker-compose.yml`, `common.sh`, `loop_radar.sh`, `loop_inbox.sh`, `refresh_threads.py`, `.env`)
3. 같은 폴더에 빈 폴더 3개를 만든다: `data`, `repo-radar`, `repo-inbox`

## 2. 푸시용 토큰 만들기 (GitHub)

GitHub → Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → Generate
- Repository access: **Only select repositories → Dealondo**
- Permissions → Repository → **Contents: Read and write** (다른 권한은 주지 않음)
- 만료일: 1년 권장 (만료되면 푸시가 멈추고 딜보드가 갱신 안 됨 → 새로 발급해 `.env` 교체)

## 3. `.env` 채우기

1. `.env.example` 을 복사해 이름을 `.env` 로 바꾼다
2. 값은 따옴표 없이 `이름=값` 으로 넣는다. 값은 GitHub Secrets 에 넣었던 것과 같다
3. `.env` 는 이 NAS 폴더에만 둔다. PC 레포에는 만들지 않는다

## 4. (선택) 가격 기록 이어받기

기존 PC 기록을 이어 쓰려면 PC 의 `%LOCALAPPDATA%\hotdeal_radar\radar.db` 를
NAS `dealondo/data/radar.db` 로 복사한다. 없으면 새로 쌓기 시작한다.

## 5. 전환 순서 (순서 중요 — 같은 봇을 두 곳에서 받으면 409 오류)

1. **cron-job.org** 에서 Dealondo Radar·텔레그램 접수함을 깨우는 작업을 **일시정지**
2. GitHub → Actions → `Dealondo Radar` → ⋯ → **Disable workflow**
3. GitHub → Actions → `Dealondo 텔레그램 딜 접수` → ⋯ → **Disable workflow**
4. 진행 중인 실행이 끝날 때까지 10분 정도 기다린다
5. DSM → **Container Manager → 프로젝트 → 생성**
   - 프로젝트 이름: `dealondo`
   - 경로: `/docker/dealondo`
   - 원본: **기존 docker-compose.yml 사용**
   - 웹 포털: 설정 안 함 → 완료 (첫 빌드 10~20분)

## 6. 확인

- Container Manager → 컨테이너 → `dealondo-radar` → 로그: `① 빠른 수집(T1)` … `회차 끝` 이 10분마다 보이면 정상
- `dealondo-inbox` 로그: 텔레그램 봇에 상품 링크를 보내면 `할 일 있음 — 처리 시작`
- GitHub 커밋 기록에 `(NAS)` 가 붙은 커밋이 올라오면 푸시 정상
- 딜보드(`bigstore222-hub.github.io/Dealondo`)의 갱신 시각 확인

## 7. 되돌리기 (문제 생기면)

1. Container Manager → 프로젝트 `dealondo` → **중지**
2. GitHub 에서 두 워크플로 **Enable workflow**, cron-job.org 작업 재개
3. NAS `data/radar.db` 는 그대로 남는다 (다시 NAS 로 올 때 이어서 사용)

## 8. 업데이트

- 레포 코드(`scraper/*.py`)를 고쳐 푸시하면 NAS 는 다음 회차에 자동으로 받아 쓴다 (재시작 불필요)
- `nas/` 안의 파일(Dockerfile·스크립트)을 고쳤을 때만: NAS 폴더에 다시 복사 → 프로젝트 **중지 → 빌드 → 시작**

## 알아둘 점

- 스레드 토큰: NAS 가 주 1회 스스로 연장해 `data/threads_token` 에 저장하고, 그 값을 `.env` 보다 우선 쓴다.
  연장이 실패하면 텔레그램으로 알린다 → `17_스레드설정.bat` 으로 새 토큰을 만들어 `.env` 를 바꾸고 `data/threads_token` 파일을 지운 뒤 프로젝트 재시작
- 인스타 토큰은 자동 연장이 없다. 새로 발급하면 GitHub Secret 과 NAS `.env` **둘 다** 바꾸고 프로젝트 재시작

- 토큰은 `repo-*/.git/config` 에도 저장된다 (NAS 안). NAS 관리자 계정 보안(2단계 인증)을 켜 둘 것
- 슬릭딜 RSS 를 집 IP 에서 받을 때의 차단 빈도는 아직 확인 전 — 첫 1주 로그로 확인
- 로그는 컨테이너당 최대 15MB 까지만 보관

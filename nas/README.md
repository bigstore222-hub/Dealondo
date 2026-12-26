# 딜온도 NAS 운영 (시놀로지 DS218+)

GitHub Actions 가 하던 두 가지 일을 NAS 도커로 옮긴다.

**멈췄거나 되돌려야 하면 [RUNBOOK.md](RUNBOOK.md).**

| 컨테이너 | 하는 일 | GitHub 에서 끌 워크플로 |
|---|---|---|
| `dealondo-radar` | 10분마다 수집처 감시 → 딜 수집 → 한국 도착 총액 판정 → 점수 → 텔레그램 알림 → `deals.json` 푸시 | `radar.yml` (Dealondo Radar, 이제 수동 실행만) |
| `dealondo-inbox` | 20초마다 텔레그램 봇 확인 → 링크가 오면 스레드 글 작성·게시 → 기록 푸시 | `telegram_inbox.yml` (Dealondo 텔레그램 딜 접수) |

그대로 GitHub 에 두는 것: GitHub Pages(웹사이트). `threads.yml`·`threads_deal.yml`·`wiki_build.yml` 은 2026-12 에 보관했다(원본 `archive/workflows/`).

**좋아지는 점**
- 텔레그램 링크 처리: 최대 2~10분 → 20초 안팎
- 가격 기록 DB(`radar.db`)가 NAS `data/` 에 계속 쌓인다 (Actions 캐시처럼 지워지지 않음). 매일 백업 14일치, 주 1번 무결성 검사한 사본을 `data/backup/weekly/` 에 8주치(결과는 텔레그램 🗄/🔴).
  NAS 밖 사본: DSM **Cloud Sync**(구글드라이브, 단방향 업로드) 또는 **Hyper Backup** 으로 `dealondo/data/backup/weekly` 폴더를 올린다.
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
  - 복사 원본은 최신 main 이어야 한다(옛 브랜치 체크아웃의 `nas/` 를 복사하면 반영 안 됨).
  - 빌드 뒤에도 옛 이미지로 뜰 때가 있다(12/11 실측). 확인: `deals.json` 의 `pipeline.weekly_backup.image_loop_calls_weekly` 가 true.
    false 면 컨테이너 탭에서 dealondo-radar·dealondo-inbox 삭제 → 이미지 탭에서 dealondo 이미지 삭제 → 프로젝트 빌드.

## 9. 노트북 수집 폴더 `laptop-drop` (2026-12)

노트북 수집기(`laptop/collect_blocked.py`)가 결과 JSON 을 여기에 넣고, radar 컨테이너가 `/data/sd-inbox` 로 읽는다.

1. File Station → `dealondo` 공유 폴더가 없으면 만든다 → 그 안에 `laptop-drop` 폴더 → `/volume1/dealondo/laptop-drop`
2. 제어판 → 사용자 → 생성: `laptop-drop` 전용 계정. 다른 공유 폴더 권한은 모두 **액세스 없음**
3. 제어판 → 공유 폴더 → `dealondo` → 편집 → 권한 → `laptop-drop` 계정에 **읽기/쓰기**
   → 고급 권한(ACL)에서 `laptop-drop` 폴더에 대해 **삭제·하위 폴더 및 파일 삭제** 를 끈다(쓰기·이름 바꾸기만)
4. 제어판 → 파일 서비스 → SMB 켜기. 노트북 연결 방법은 `laptop/README.md`
5. 컨테이너는 이 폴더에서 다 읽은 파일을 `done/`·`bad/` 로 옮기고, `done/` 은 14일 뒤 지운다(root 권한이라 가능)

## 10. 네이버 메일(IMAP) 켜기 (2026-12)

메이시스 세일 메일을 받는 네이버 계정을 radar 가 읽는다.

1. 네이버 메일 → 환경설정 → POP3/IMAP 설정 → **IMAP/SMTP 사용: 사용함** → 저장
2. 네이버 → 내정보 → 보안설정 → 2단계 인증 켜기 → **애플리케이션 비밀번호 관리** → 종류 "기타", 이름 `dealondo-nas` → 생성
3. `.env` 에 `RADAR_IMAP_ACCOUNTS=gmail,naver`, `RADAR_IMAP_NAVER_USER=아이디@naver.com`, `RADAR_IMAP_NAVER_PASS=앱비밀번호`
4. 프로젝트 재시작 → 로그에 `[email:naver] 최근 2일 메일 N통 검사` 가 보이면 정상. `로그인 실패` 면 앱 비밀번호·IMAP 사용 설정 확인
5. 비밀번호는 `.env` 에만 둔다. 레포·채팅·스크린샷에 남기지 않는다

## 11. 새 판정(JUDGE_V2) 켜기와 되돌리기 (2026-12)

처음에는 `JUDGE_V2=0`(그림자 모드)으로 둔다. 새 판정 결과는 `radar.db` 의 `deal_log` 에만 쌓이고, 게시·알림은 예전 점수 기준 그대로다.

**켜기 전 1주 확인**
1. `python tools/audit_data.py --db data/radar.db --shadow` → 예전/새 판정 차이 표와 "새 규칙 통과 건수/일"
2. `python tools/review_sample.py --db data/radar.db --out <레포 밖 폴더>` → CSV 50건의 `keep` 열에 1(올릴 딜)·0(안 올릴 딜)을 채운다
3. `python tools/review_sample.py --score <채운 CSV>` → 일치율이 기준(설계 G2) 이상인지 본다

**켜기**: `.env` 의 `JUDGE_V2=1` → 프로젝트 재시작. 다음 회차부터 게시가 새 판정(`v2_publish`)을 따른다.

**되돌리기**: `.env` 의 `JUDGE_V2=0` → 프로젝트 재시작. 코드·DB 는 그대로 두면 된다(판정 기록은 계속 쌓인다).
코드 문제로 되돌릴 때는 레포에서 해당 커밋을 `git revert` 해 푸시하면 NAS 가 다음 회차에 받는다.

## 12. 감시 알림

매 회차 수집 전에 `scheduler.py --health` 가 돈다. 아래가 보이면 텔레그램으로 알리고, 같은 알림은 6시간에 1번만 보낸다.
- 수집처가 3회 연속 실패 · 3회 연속 0건(메일·노트북은 0건이 정상이라 제외)
- 노트북 생존 파일이 120분 넘게 안 바뀜
- 최근 3회차에 성공한 수집처가 절반 미만이면 딜보드 위에 "수집 지연" 배너가 뜬다

기준값은 `scraper/scheduler.py` 상단(`FAIL_STREAK_K` 등) 한 곳에 있다.

## 알아둘 점

- 스레드 토큰: NAS 가 주 1회 스스로 연장해 `data/threads_token` 에 저장하고, 그 값을 `.env` 보다 우선 쓴다.
  연장이 실패하면 텔레그램으로 알린다 → `17_스레드설정.bat` 으로 새 토큰을 만들어 `.env` 를 바꾸고 `data/threads_token` 파일을 지운 뒤 프로젝트 재시작
- 인스타 토큰은 자동 연장이 없다. 새로 발급하면 GitHub Secret 과 NAS `.env` **둘 다** 바꾸고 프로젝트 재시작

- 토큰은 `repo-*/.git/config` 에도 저장된다 (NAS 안). NAS 관리자 계정 보안(2단계 인증)을 켜 둘 것
- 슬릭딜 RSS 를 집 IP 에서 받을 때의 차단 빈도는 아직 확인 전 — 첫 1주 로그로 확인
- 도커 로그는 컨테이너당 최대 15MB. 같은 내용이 `data/logs/radar-YYYYMMDD.log`·`inbox-YYYYMMDD.log` 에도 7일치 남는다(재빌드해도 유지)
- NAS 가 멈췄는지는 GitHub Actions `watchdog.yml` 이 NAS 밖에서 감시한다(딜보드 60분 무갱신 → 🔴, 하루 2번 생존 요약)

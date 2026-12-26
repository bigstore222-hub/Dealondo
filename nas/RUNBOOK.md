# 딜온도 장애·롤백 런북

설치·설정은 [README.md](README.md). 이 문서는 **멈췄을 때** 본다.
NAS 폴더는 `/volume1/docker/dealondo`, 컨테이너는 `dealondo-radar`(수집·발행)와 `dealondo-inbox`(텔레그램 접수).

## 0. 먼저 1분 확인

PC(PowerShell)에서 딜보드 갱신 시각을 본다. 평소 10~30분 안쪽이어야 한다(시각은 UTC).

```powershell
(Invoke-RestMethod "https://bigstore222-hub.github.io/Dealondo/deals.json").generated_at
```

| 결과 | 다음 |
|---|---|
| 시각이 최신인데 알림만 안 옴 | 4번 |
| 60분 넘게 멈춤 | 1번 |
| 댓글이 안 되거나 "댓글 준비 중" | 6번 |

로그: DSM → Container Manager → 컨테이너 → 해당 컨테이너 → 로그.
파일로는 `data/logs/radar-YYYYMMDD.log`, `inbox-YYYYMMDD.log`(7일치).
정상이면 radar 로그에 `① 빠른 수집(T1)` … `회차 끝` 이 반복된다.

## 1. 컨테이너가 죽었거나 회차가 안 돈다

1. Container Manager → 컨테이너에서 상태를 본다. `restart: unless-stopped` 라 보통 스스로 다시 뜬다.
2. 로그 마지막 줄로 원인을 고른다.

| 로그 | 원인 | 조치 |
|---|---|---|
| `GH_PUSH_TOKEN 이 비어 있습니다` | `.env` 누락 | `.env` 를 채우고 프로젝트 재시작 |
| `레포 받기 실패`, 인증 오류 | 푸시 토큰 만료 | 새 토큰 발급(README 2번) → `.env` 교체 → 재시작 |
| `최신 받기 실패` 반복, git 오류 | `repo-radar` 손상 | 3번 |
| 디스크 부족 | NAS 여유 500MB 미만 | 저장 공간 확보 후 재시작 |

3. 프로젝트 `dealondo` → **중지 → 시작**.
4. 확인: 10분 안에 `회차 끝` 로그와 `(NAS)` 커밋이 생긴다.

## 2. 수집이 0건이거나 사이트 구조가 바뀌었다

증상: 텔레그램에 "수집처 연속 실패/0건" 알림, 또는 딜보드 위 "수집 지연" 배너.

1. 알림에 나온 수집처 이름으로 radar 로그를 찾는다.
2. 한 곳만 실패하면 급하지 않다. 나머지는 계속 돈다.
3. 코드를 고쳐 `main` 에 푸시하면 NAS 가 다음 회차에 받는다(재시작 불필요).
4. 최근 코드 변경이 원인이면 7번으로 되돌린다.

## 3. git 이 꼬였다 (`repo-radar` / `repo-inbox` 새로 받기)

1. 프로젝트 **중지**.
2. File Station 에서 문제 폴더(`repo-radar` 또는 `repo-inbox`) 이름 뒤에 `.old` 를 붙이고, 원래 이름의 빈 폴더를 만든다.
3. 프로젝트 **시작** → `레포 처음 받는 중` 로그 확인(몇 분).
4. 정상 확인 뒤 `.old` 폴더를 지운다. 가격 기록(`data/`)은 영향 없다.

## 4. 텔레그램 알림·접수가 안 된다

1. inbox 로그에 `409` 가 있으면 같은 봇을 다른 곳에서도 받고 있다. GitHub 의 텔레그램 접수 워크플로와 cron-job.org 작업이 꺼져 있는지 본다.
2. `401` 이면 봇 토큰이 바뀐 것이다. `.env` 의 `TELEGRAM_BOT_TOKEN` 을 교체하고 재시작.
3. 링크를 보내면 수십 초 안에 `할 일 있음 — 처리 시작` 이 보여야 한다.
4. 스레드 게시만 실패하면 README "알아둘 점"의 스레드 토큰 절차를 따른다.

## 5. 가격 기록 DB 오류 (`database is locked`, `malformed`)

- `locked` 가 한두 번이면 다음 회차에 풀린다. 계속되면 프로젝트 **중지 → 시작**. `radar.db` 를 다른 프로그램으로 열어 두지 않는다.
- `malformed`(손상)이면 백업에서 복원한다.

1. 프로젝트 **중지**.
2. `data/radar.db` 를 `radar.db.broken` 으로 이름을 바꾼다. `radar.db-wal`, `radar.db-shm` 이 있으면 같이 바꾼다.
3. `data/backup/radar-YYYYMMDD.db`(14일치, 없으면 `data/backup/weekly/`)를 복사해 `data/radar.db` 로 둔다.
4. **시작**. 백업 이후의 가격 기록은 없어진다.

## 6. 댓글·Supabase

동기화는 NAS 가 아니라 GitHub Actions `Dealondo DB Sync` 가 한다(`deals.json` 푸시마다).

```powershell
gh run list --workflow=db_sync.yml --limit 5 -R bigstore222-hub/Dealondo
```

| 증상 | 조치 |
|---|---|
| 실행 실패 | `gh run view <번호> --log-failed -R bigstore222-hub/Dealondo` 로 원인 확인 |
| 주소를 못 찾음(DNS) | Supabase 대시보드에서 프로젝트 일시정지 여부 확인 → 복원 |
| `보드가 N건뿐이라 종료 처리를 건너뜀` | 수집 실패. 1·2번 확인 |
| 가격 없는 이벤트 딜만 "댓글 준비 중" | 정상(DB 가 가격 없는 딜을 저장하지 않음) |

## 7. 롤백

**코드(`scraper/`, `web/`, `config/`, `deal.html`)**: PC 에서 문제 커밋을 되돌려 푸시한다. `(NAS)` 딜보드 커밋은 되돌리지 않는다.

```powershell
git log --oneline --invert-grep --grep="NAS" -10
```

```powershell
git revert <커밋>
```

```powershell
git pull --rebase; git push
```

확인: 다음 회차 로그에 오류가 없고 딜보드 갱신 시각이 최신이다.

**새 판정**: `.env` `JUDGE_V2=0` → 재시작.

**NAS 이미지·루프 스크립트(`nas/`)**: 이미지 태그는 `latest` 하나라 "이전 이미지"가 남지 않는다. 직전 정상 커밋의 `nas/` 파일(`.env` 제외)을 NAS 폴더에 덮어쓰고 **중지 → 빌드 → 시작**. 옛 이미지로 뜨면 README 8번.

**NAS 전체를 포기**: README 7번(GitHub Actions 로 복귀). 급한 동안만이면 Actions `Dealondo Radar` 를 `force` 체크해 수동 실행한다. 이때 NAS 는 반드시 중지한다(알림 중복).

## 8. 복구 후 확인

- [ ] 0번의 갱신 시각이 최신
- [ ] radar 로그에 `회차 끝`
- [ ] GitHub 에 `(NAS)` 커밋
- [ ] 텔레그램에 링크 1개를 보내 처리되는지 확인(**실제 스레드에 게시되므로** 올려도 되는 상품으로)
- [ ] `Dealondo DB Sync` 최근 실행 성공
- [ ] GitHub Actions `Dealondo 생존 감시` 의 ✅ 복구 알림

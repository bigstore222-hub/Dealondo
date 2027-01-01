# 노트북 수집기

서버(NAS)에서 막히는 세일 페이지(메이시스 세일, Slickdeals 프론트페이지)를 노트북의 ego lite 로 읽어
NAS 공유 폴더에 JSON 으로 넘긴다. NAS 는 이 파일을 검사한 뒤 판정에 넣는다(`scraper/sources.py` `fetch_inbox_deals`).

## 지키는 것

- robots.txt 를 먼저 브라우저로 받는다. `*` 기준으로 허용될 때만 페이지를 연다.
- 페이지에 captcha, Access Denied, Just a moment 같은 화면이 보이면 그 사이트는 그 회차에 건너뛴다. 결과 파일에는 `status: "blocked"`로 남긴다. 풀거나 다시 시도하지 않는다.
- 프록시를 쓰지 않는다. UA 를 바꾸지 않는다. 로그인하지 않은 전용 프로필만 쓴다.
- 실행 시작 때 0~5분 무작위로 기다린다. 사이트 사이에는 1~3분 기다린다. 사이트별 `min_interval_min`이 안 지났으면 건너뛴다. 이 값은 대기 편차 때문에 회차를 놓치지 않도록 목표 주기(30·60·120분)보다 조금 짧게 둔다.

슬릭딜 핫딜 게시판(`slickdeals_hot`)은 추천 점수 `min_score` 이상, 만료 아님, 오늘·어제 등록한 글만 넘긴다. `/forums/filtered/` 주소는 robots.txt 금지라 쓰지 않는다.

## 1. 준비

1. ego lite 와 `ego-browser` CLI 를 설치한다. `ego-browser skill`이 안내문을 출력하면 된다.
2. ego lite 에서 수집 전용 프로필을 새로 만든다. 이 프로필로는 어떤 사이트에도 로그인하지 않는다.
3. 프로필 id 를 확인한다. 아래 내용을 `profiles.mjs`(UTF-8)로 저장하고 실행한다.

   ```js
   console.log(await profiles());
   ```

   ```powershell
   ego-browser nodejs -e "await import('file:///C:/dealondo/laptop/profiles.mjs')"
   ```

4. Python 3.10 이상을 설치한다. 추가 패키지는 없다.

## 2. NAS 공유 폴더 연결

- NAS 의 `/data/sd-inbox`를 SMB 공유 `laptop-drop`으로 연다.
- 노트북 전용 계정을 만든다. 이 계정은 쓰기와 이름 바꾸기만 할 수 있고, 삭제는 못 하게 한다.
- 노트북에서 한 번 연결하고 자격 증명을 저장한다.

  ```powershell
  net use \\NAS\laptop-drop /user:laptop-drop /persistent:yes
  ```

  비밀번호는 Windows 자격 증명 관리자에만 둔다. 저장소나 스크립트에 적지 않는다.

## 3. 처음 한 번: 셀렉터 확인

`sites.json`의 `extract`는 처음에 `"jsonld"`다. 페이지의 상품 JSON-LD 만 읽는다는 뜻이다. 결과를 NAS 에 쓰지 않고 화면으로만 확인한다.

```powershell
python C:\dealondo\laptop\collect_blocked.py --drop \\NAS\laptop-drop --profile <프로필id> --no-wait --probe --only macys_sale
```

항목이 0개이고 `JSON-LD 0개`로 나오면, 그 페이지는 목록을 JSON-LD 로 주지 않는 것이다. 이때는 페이지 구조를 보고 `extract`를 셀렉터로 바꾼다.

```json
"extract": {"list_selector": "li.product", "fields": {"title": ".name", "price": ".price", "list_price": ".was", "url": "a"}}
```

셀렉터 값은 예시다. 실제 페이지에 맞춰 적는다.

## 4. 작업 스케줄러 등록 (30분마다)

```powershell
schtasks /Create /TN "Dealondo\collect_blocked" /SC MINUTE /MO 30 /TR "python C:\dealondo\laptop\collect_blocked.py --drop \\NAS\laptop-drop --profile <프로필id>"
```

- 실행할 때마다 `\\NAS\laptop-drop\_heartbeat\<컴퓨터이름>.json`을 덮어쓴다. NAS 는 이 파일의 수정 시각으로 노트북이 살아 있는지 본다.
- 결과 파일은 `<사이트>-<시각>.json.tmp`로 쓴 뒤 이름을 바꾼다. NAS 는 `.json`만 읽는다.

## 5. 중지

```powershell
schtasks /Change /TN "Dealondo\collect_blocked" /DISABLE
```

완전히 지우려면 `schtasks /Delete /TN "Dealondo\collect_blocked" /F`를 실행한다. 노트북을 끄거나 집 밖으로 가져가도 수집은 멈춘다. 이때 NAS 감시가 생존 파일이 오래됐다고 알린다.

---
name: deal-parser-fix
description: 쇼핑몰·딜 소스 파싱이 깨졌거나(HTML 구조 변경, 가격·제목 0건) 403/418/429/503 차단이 반복될 때, 원인 진단부터 파서 수정·회귀 테스트 추가까지의 절차. 딜온도 scraper 수정 시 사용.
---

# 딜 파서 수정 절차

1. **증상 확정**: 어느 소스가 몇 회 연속 0건/오류인지 본다. 소스 이름은 `scraper/scheduler.py`의 tier 목록과 헬스 알림 문구 기준. 0건이 정상인 소스(이메일 계열, `watchlist:T1`)는 `EXPECTED_ZERO_OK` 예외이니 알림 오탐부터 의심한다.
2. **원인 분류** (HTML을 고치기 전에):
   - 차단(403/418/429/503) → 파서 문제가 아니다. `crawl_allowed` 정책, `scraper/recheck_blocked.py`, `scraper/diag_sources.py`로 확인. 우회 시도 금지, 해당 사이트는 수집 제외 또는 대체 경로(RSS/API/이메일).
   - 구조 변경 → 아래 3단계로.
   - 인증 필요(API 키 없음) → 소스 모듈의 키 게이트(`WOOT_API_KEY` 등)를 확인하고 조용히 건너뛰게 둔다.
3. **샘플 확보**: 실제 응답을 `scraper/fixtures/`에 저장한다. 크기가 크면 문제 부분만 잘라 저장한다. 비밀값·쿠키·개인정보는 제거.
4. **파서 수정**: 사이트별은 `scraper/parsers.py`, 범용은 `scraper/generic_parser.py`, 소스 어댑터는 `scraper/sources*.py`. 가격·할인율·관부가세 계산은 파서에서 하지 말고 `scraper/pricing.py`, `scraper/filter_engine.py`에 맡긴다.
5. **테스트 추가**: `tests/`에 fixture를 읽는 케이스를 추가한다. 잘못 통과하는 경우(가격 정상/품절/목록가 없음)도 한 건씩 넣는다. 실행: `python -m pytest tests scraper -q` (현재 약 4초).
6. **확인**: 전체 통과 후 해당 소스를 실제로 1회 돌려 건수를 본다. 못 돌렸으면 못 돌렸다고 보고한다.

수정은 최소 diff로 한다. 관련 없는 소스의 파서를 같이 손대지 않는다.

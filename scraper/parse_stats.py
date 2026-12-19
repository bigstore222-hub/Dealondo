"""parse_stats.py — 파서가 '형식이 깨져서' 건너뛴 항목 수 (source_run.n_skipped 용)

연령·할인율 같은 정상 필터로 거른 항목은 세지 않는다. 기대한 구조(제목 형식·가격 JSON·통화)가 아니라서
못 읽은 항목만 skip() 한다. scheduler._collect 가 수집 직전 take() 로 비우고 직후 take() 로 읽는다.
"""
_n = 0


def skip(n: int = 1) -> None:
    global _n
    _n += n


def take() -> int:
    global _n
    n, _n = _n, 0
    return n

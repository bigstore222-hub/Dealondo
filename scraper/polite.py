"""
polite.py — 남의 사이트를 읽을 때 지키는 규칙 (12/04, 법적 분쟁 예방용 공통 모듈)

지키는 것
  1) 정체 밝히기     실명 User-Agent(DealondoBot) + 수집 정책 페이지 주소. 브라우저인 척하지 않는다.
  2) robots.txt      이 UA 기준으로 막힌 주소는 요청하지 않는다(사이트별 24시간 캐시).
  3) 수집 거부 목록  data/optout.txt 에 적힌 도메인은 아예 요청하지 않는다(요청 오면 한 줄 추가로 즉시 중단).
  4) 천천히          같은 사이트에 연달아 요청할 때 최소 POLITE_MIN_GAP(기본 4초) + 무작위 0~4초 대기.
  5) 막히면 물러남   403·429·503·봇 확인 화면이면 그 사이트를 6→12→24→48시간 쉰다(우회·IP 변경·프록시 없음).
  6) 바뀐 것만       RSS 등은 ETag/Last-Modified 로 조건부 요청 → 304 면 본문을 받지 않는다.
  7) 무한 대기 없음  타임아웃 15초, 자동 재시도 없음.

상태 파일: RADAR_DB 와 같은 폴더의 polite_state.json (NAS: /data/polite_state.json)
"""
from __future__ import annotations

import netguard
import json
import os
import random
import time
import urllib.error
import urllib.request
import urllib.robotparser
from pathlib import Path
from urllib.parse import urlparse

BOT_PAGE = os.environ.get("POLITE_BOT_PAGE", "https://bigstore222-hub.github.io/Dealondo/bot.html")
UA = f"DealondoBot/1.0 (+{BOT_PAGE})"
MIN_GAP = float(os.environ.get("POLITE_MIN_GAP", "4"))
JITTER = float(os.environ.get("POLITE_JITTER", "4"))
BACKOFF_H = [6, 12, 24, 48]
ROOT = Path(__file__).resolve().parent.parent
OPTOUT_FILE = ROOT / "data" / "optout.txt"

_state: dict | None = None
_stamp_seen = None
_robots: dict = {}                       # 호스트 → (robots 판정, 만료 시각)
_ROBOTS_OK_TTL, _ROBOTS_FAIL_TTL = 24 * 3600, 15 * 60
_last: dict = {}


class Blocked(Exception):
    """robots·수집 거부·백오프 때문에 요청하지 않음(또는 차단 응답)."""


def _state_path() -> str:
    db = os.environ.get("RADAR_DB") or ""
    base = os.path.dirname(db) if db else os.path.join(os.path.expanduser("~"), ".cache", "dealondo")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "polite_state.json")


def _stamp(p: str):
    """상태 파일이 바뀌었는지 보는 표지(수정 시각 ns, 크기). 파일이 없으면 None."""
    try:
        s = os.stat(p)
        return (s.st_mtime_ns, s.st_size)
    except OSError:
        return None


def _load() -> dict:
    """다른 프로세스(NAS 루프·노트북·텔레그램 봇)가 파일을 바꿨으면 다시 읽는다.
    변경은 항상 _load() 직후에 하고 _save() 로 바로 쓴다 → 다른 프로세스가 남긴 백오프가 덮어써져 사라지지 않는다."""
    global _state, _stamp_seen
    p = _state_path()
    stamp = _stamp(p)
    if _state is None or stamp != _stamp_seen:
        try:
            with open(p, encoding="utf-8") as f:
                _state = json.load(f)
        except Exception:
            _state = {}
        _state.setdefault("backoff", {})
        _state.setdefault("cond", {})
        _stamp_seen = stamp
    return _state


def _save() -> None:
    global _stamp_seen
    try:
        p = _state_path()
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(_state, f, ensure_ascii=False)
        os.replace(p + ".tmp", p)
        _stamp_seen = _stamp(p)
    except Exception as e:
        print(f"[polite] 상태 저장 실패: {type(e).__name__}")      # 예전엔 조용히 삼켰다(백오프가 사라지는 줄 몰랐다)


def host(url: str) -> str:
    h = urlparse(url).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def _bkey(url: str) -> str:
    """차단 기록 단위 = 도메인 + 첫 경로(예: slickdeals.net/f). 글 상세가 막혀도 RSS 는 따로 판단한다."""
    seg = (urlparse(url).path.strip("/").split("/") or [""])[0]
    return f"{host(url)}/{seg}"


def optout() -> set:
    out = set()
    try:
        for ln in OPTOUT_FILE.read_text(encoding="utf-8").splitlines():
            ln = ln.split("#")[0].strip().lower()
            if ln:
                out.add(ln[4:] if ln.startswith("www.") else ln)
    except FileNotFoundError:
        pass
    out |= {x.strip().lower() for x in os.environ.get("POLITE_OPTOUT", "").split(",") if x.strip()}
    return out


def opted_out(url: str) -> bool:
    h = host(url)
    return any(h == d or h.endswith("." + d) for d in optout())


def backing_off(url: str) -> float:
    """쉬는 중이면 남은 시간(시), 아니면 0."""
    b = _load()["backoff"].get(_bkey(url))
    if not b:
        return 0.0
    left = (b.get("until", 0) - time.time()) / 3600
    return max(0.0, left)


def _mark_blocked(url: str, status: int) -> None:
    st = _load()
    h = _bkey(url)
    b = st["backoff"].get(h) or {"n": 0}
    n = min(b.get("n", 0), len(BACKOFF_H) - 1)
    hours = BACKOFF_H[n]
    st["backoff"][h] = {"n": b.get("n", 0) + 1, "until": time.time() + hours * 3600, "status": status,
                        "at": time.strftime("%Y-%m-%d %H:%M")}
    _save()
    print(f"[polite] {h} 차단 응답 {status} → {hours}시간 쉼(우회하지 않음)")


def _clear_block(url: str) -> None:
    st = _load()
    if st["backoff"].pop(_bkey(url), None) is not None:
        _save()


def allowed(url: str) -> bool:
    """robots.txt 기준 허용 여부(이 UA). RFC 9309: 파일이 없으면(4xx) 허용, 읽을 수 없으면(5xx·네트워크 오류) 금지.
    401·403 은 기존대로 금지(더 보수적). 성공은 24시간, 실패는 15분 캐시한다."""
    p = urlparse(url)
    h = p.netloc
    ent = _robots.get(h)
    if ent is None or time.time() > ent[1]:
        ttl = _ROBOTS_OK_TTL
        rp = urllib.robotparser.RobotFileParser()
        try:
            req = urllib.request.Request(f"{p.scheme}://{h}/robots.txt", headers={"User-Agent": UA})
            with netguard.urlopen(req, timeout=8) as r:
                rp.parse(netguard.read_limited(r).decode("utf-8", "replace").splitlines())
        except urllib.error.HTTPError as e:
            rp = e.code not in (401, 403, 429) and e.code < 500      # 429 = 우리가 제한당하는 중 → 금지로 보고 잠시 뒤 재시도
            if e.code >= 500 or e.code == 429:
                ttl = _ROBOTS_FAIL_TTL
        except Exception:
            rp, ttl = False, _ROBOTS_FAIL_TTL
        ent = _robots[h] = (rp, time.time() + ttl)
    rp = ent[0]
    return rp if isinstance(rp, bool) else rp.can_fetch(UA, url)


def _wait(url: str) -> None:
    h = host(url)
    gap = MIN_GAP + random.uniform(0, JITTER)
    last = _last.get(h)
    if last:
        rest = gap - (time.time() - last)
        if rest > 0:
            time.sleep(rest)
    _last[h] = time.time()


def get(url: str, timeout: int = 15, conditional: bool = False, accept: str = "text/html,*/*") -> tuple[int, str, str]:
    """
    (status, 본문, 최종 주소). 요청하지 않은 경우 status 는 음수:
      -1 robots 금지 / -2 수집 거부 목록 / -3 쉬는 중(백오프) / 304 바뀐 것 없음(본문 '')
    """
    if opted_out(url):
        return -2, "", url
    left = backing_off(url)
    if left:
        return -3, "", url
    if not allowed(url):
        return -1, "", url
    _wait(url)
    h = {"User-Agent": UA, "Accept": accept, "Accept-Language": "ko-KR,ko;q=0.9,ja;q=0.8,en;q=0.7"}
    if conditional:
        c = _load()["cond"].get(url) or {}
        if c.get("etag"):
            h["If-None-Match"] = c["etag"]
        if c.get("lm"):
            h["If-Modified-Since"] = c["lm"]
    try:
        req = urllib.request.Request(url, headers=h)
        with netguard.urlopen(req, timeout=timeout) as r:
            body = netguard.read_limited(r).decode("utf-8", "replace")
            final = r.geturl()
            if final != url and opted_out(final):
                return -2, "", final
            if "Just a moment" in body[:3000] and "challenge" in body[:8000]:
                _mark_blocked(url, 403)              # 봇 확인 화면 = 차단으로 본다(누르지도, 풀지도 않는다)
                return 403, "", final
            if conditional:
                _load()["cond"][url] = {"etag": r.headers.get("ETag") or "", "lm": r.headers.get("Last-Modified") or ""}
                _save()
            _clear_block(url)
            return r.status, body, final
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, "", url
        if e.code in (403, 429, 503):
            _mark_blocked(url, e.code)
        return e.code, "", url
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}", url


def text(url: str, timeout: int = 15) -> str:
    """예전 _http_get 과 같은 쓰임(본문 문자열, 실패면 예외)."""
    s, body, _ = get(url, timeout=timeout)
    if s == 200:
        return body
    raise Blocked(f"{host(url)} status={s}")


def status_summary() -> dict:
    st = _load()
    now = time.time()
    return {h: {"남은시간": round((b["until"] - now) / 3600, 1), "응답": b.get("status")}
            for h, b in st["backoff"].items() if b.get("until", 0) > now}

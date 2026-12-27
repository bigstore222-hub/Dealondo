"""
netguard.py — 바깥 주소를 읽을 때의 안전장치 (OWASP 점검 2026-12-27)

- http/https 만 연다. 내부망·자기 자신(127.0.0.1, 192.168.x.x 등)은 열지 않는다. 리다이렉트 목적지도 검사한다.
- 본문은 MAX_BYTES 까지만 받는다.
한계: 검사한 뒤 접속 전에 DNS 답이 바뀌는 공격(DNS rebinding)까지는 막지 못한다.
"""
from __future__ import annotations
import ipaddress, socket, urllib.parse, urllib.request

MAX_BYTES = 10_000_000   # 큰 상품·세일 목록 페이지도 보통 몇 MB 이하(추정)


class Blocked(ValueError):
    """열면 안 되는 주소."""


class TooLarge(ValueError):
    """본문이 상한을 넘음."""


def check_url(url: str) -> None:
    p = urllib.parse.urlsplit(url)
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        raise Blocked(f"http/https 주소가 아님: {p.scheme}")
    try:
        infos = socket.getaddrinfo(p.hostname, None)
    except (socket.gaierror, UnicodeError):
        return                      # 이름을 못 찾으면 어차피 접속에서 실패한다
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global:
            raise Blocked(f"내부망 주소는 열지 않음: {p.hostname}")


def is_public(url: str) -> bool:
    try:
        check_url(url)
        return True
    except ValueError:
        return False


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_Redirect)


def urlopen(req, timeout: float):
    check_url(req.full_url if isinstance(req, urllib.request.Request) else req)
    return _opener.open(req, timeout=timeout)


def read_limited(resp, limit: int = MAX_BYTES) -> bytes:
    data = resp.read(limit + 1)
    if len(data) > limit:
        raise TooLarge(f"본문이 {limit:,} 바이트를 넘음")
    return data

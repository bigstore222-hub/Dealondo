"""
safebrowser.py — 바깥 웹페이지를 여는 브라우저는 반드시 여기서 띄운다.

- 크롬 샌드박스를 켠다. 켤 수 없는 환경이면 끄고 띄운다.
- root(NAS 컨테이너)면 크롬을 nobody 계정으로 낮춘다(chrome_drop.sh).
- 브라우저에는 비밀값이 든 환경변수를 넘기지 않는다.
- 브라우저가 내부망 주소를 요청하면 끊는다. (한계: 리다이렉트 중간 단계는 가로채지 못한다)
로컬에서 만든 카드 HTML(file://)을 찍는 곳은 대상이 아니다.
"""
from __future__ import annotations
import os
from pathlib import Path

import netguard

_WRAPPER = Path(__file__).resolve().parent / "chrome_drop.sh"
_SECRET_FILES = (Path(__file__).resolve().parent.parent / ".git" / "config", Path("/data/threads_token"))
_KEEP_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "DISPLAY", "XDG_RUNTIME_DIR")


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def launch(p, args=()):
    kw: dict = {"args": list(args)}
    if os.name == "posix":
        kw["env"] = {k: os.environ[k] for k in _KEEP_ENV if k in os.environ}
    if _is_root():
        for f in _SECRET_FILES:            # nobody 가 읽지 못하게(git 주소에 푸시 토큰이 들어 있다)
            try:
                f.chmod(0o600)
            except OSError:
                pass
        kw["env"]["DEALONDO_CHROME"] = p.chromium.executable_path
        kw["executable_path"] = str(_WRAPPER)
    try:
        return p.chromium.launch(chromium_sandbox=True, **kw)
    except Exception as e:  # noqa: BLE001
        who = "nobody 계정으로" if _is_root() else "현재 계정으로"
        print(f"[browser] 샌드박스를 켤 수 없어 끄고 {who} 실행 ({type(e).__name__})")
        return p.chromium.launch(chromium_sandbox=False, **kw)


def _route(route):
    url = route.request.url
    if url.startswith(("http:", "https:")) and not netguard.is_public(url):
        route.abort()
    else:
        route.fallback()


def new_page(browser, **kw):
    """내부망 요청을 끊는 새 페이지. 서비스워커는 가로채기를 피해 가므로 막는다."""
    ctx = browser.new_context(service_workers="block", **kw)
    ctx.route("**/*", _route)
    return ctx.new_page()

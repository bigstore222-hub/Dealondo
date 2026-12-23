"""
ig_api.py — 인스타그램 공식 API 최소 클라이언트 (표준 라이브러리만 사용, threads_api.py 와 같은 방식)

2026-11 이후 앱 대시보드 기본값인 'Instagram API with Unified Login' 기준 (페이스북 페이지 연결 불필요).
- 호스트 graph.facebook.com, 게시할 계정 ID 는 /me/assigned_instagram_accounts 로 확인
- 토큰은 '비즈니스 통합 시스템 사용자 토큰' — 만료 기간은 대시보드 설정에 따름(60일 refresh 방식 아님)
- 예전 'Instagram Login' 토큰을 쓰려면 IG_LOGIN=instagram (호스트 graph.instagram.com, 60일 refresh)
문서: https://developers.facebook.com/documentation/instagram-platform/content-publishing
- 캐러셀 게시: 이미지마다 항목 컨테이너(is_carousel_item) → 캐러셀 컨테이너(children) → 처리 대기 → media_publish
- 이미지는 공개 주소(image_url)여야 하고 JPEG 만 받는다.
- 캐러셀은 API 로 최대 10장, 24시간에 게시 50회 한도(캐러셀 1개 = 1회).
환경변수: IG_ACCESS_TOKEN, IG_USER_ID, (선택) IG_LOGIN, IG_API_VERSION
"""
from __future__ import annotations
import json, os, time, urllib.parse, urllib.request, urllib.error

LOGIN = os.environ.get("IG_LOGIN", "unified").lower()     # unified | instagram
GRAPH = "https://graph.instagram.com" if LOGIN == "instagram" else "https://graph.facebook.com"
VER = os.environ.get("IG_API_VERSION", "v26.0")


class IGError(RuntimeError):
    pass


def _req(method: str, path: str, params: dict, timeout: int = 60, versioned: bool = True) -> dict:
    url = f"{GRAPH}/{VER + '/' if versioned else ''}{path.lstrip('/')}"
    data = None
    if method == "GET":
        url += "?" + urllib.parse.urlencode(params)
    else:
        data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            err = json.loads(body).get("error", {})
            msg = (f"HTTP {e.code} · {err.get('type', '')} {err.get('code', '')}/{err.get('error_subcode', '')}: "
                   f"{err.get('error_user_msg') or err.get('message', body[:200])}")
        except Exception:
            msg = f"HTTP {e.code} · {body[:200]}"
        raise IGError(msg) from None


# ── 토큰 · 계정 ───────────────────────────────────────
def refresh_long_lived(token: str) -> dict:
    """(IG_LOGIN=instagram 전용) 장기 토큰 연장. 반환: {access_token, token_type, expires_in}"""
    return _req("GET", "refresh_access_token", {"grant_type": "ig_refresh_token", "access_token": token},
                versioned=False)


def me(token: str) -> dict:
    if LOGIN == "instagram":
        return _req("GET", "me", {"fields": "user_id,username,account_type,followers_count,media_count",
                                  "access_token": token})
    return _req("GET", "me", {"fields": "id,name", "access_token": token})


def accounts(token: str) -> list[dict]:
    """Unified Login: 이 토큰으로 게시할 수 있는 인스타 계정 목록 — 여기 id 가 IG_USER_ID."""
    if LOGIN == "instagram":
        m = me(token)
        return [{"id": m.get("user_id"), "username": m.get("username")}]
    res = _req("GET", "me/assigned_instagram_accounts", {"fields": "id,username", "access_token": token})
    return res.get("data", [])


def account_info(uid: str, token: str) -> dict:
    """팔로워·게시물 수. Unified Login 은 {ig-user-id}, Instagram Login 은 me 로 조회."""
    f = "username,followers_count,media_count"
    return _req("GET", "me" if LOGIN == "instagram" else uid, {"fields": f, "access_token": token})


def token_info(token: str) -> dict:
    """토큰 상태(유효 여부·만료 시각). Unified Login 은 debug_token, 안 되면 빈 dict.
    반환 예: {"is_valid": True, "expires_at": 1767225600(0 이면 만료 없음), "data_access_expires_at": …}"""
    if LOGIN == "instagram":
        return {}
    try:
        return _req("GET", "debug_token", {"input_token": token, "access_token": token}).get("data", {})
    except IGError:
        return {}


def publishing_limit(uid: str, token: str) -> dict:
    res = _req("GET", f"{uid}/content_publishing_limit", {"fields": "config,quota_usage", "access_token": token})
    return (res.get("data") or [{}])[0]


# ── 게시 ──────────────────────────────────────────────
def _wait(cid: str, token: str, tries: int = 30, gap: float = 4.0) -> None:
    for _ in range(tries):
        st = _req("GET", cid, {"fields": "status_code,status", "access_token": token})
        code = st.get("status_code")
        if code in ("FINISHED", "PUBLISHED"):
            return
        if code in ("ERROR", "EXPIRED"):
            raise IGError(f"컨테이너 {cid} 처리 실패: {st.get('status') or code}")
        time.sleep(gap)
    raise IGError(f"컨테이너 {cid} 처리 대기 시간 초과")


def is_video(url: str) -> bool:
    return url.lower().split("?")[0].endswith((".mp4", ".mov"))


def post_carousel(uid: str, token: str, media_urls: list[str], caption: str) -> str:
    """공개 주소 2~10개(JPEG 이미지 또는 MP4 영상)로 캐러셀을 올리고 게시물 id 를 돌려준다.
    영상 항목은 media_type=VIDEO + video_url, 처리 시간이 길어 최대 약 5분 기다린다."""
    if not 2 <= len(media_urls) <= 10:
        raise IGError(f"캐러셀은 2~10장이어야 해요(지금 {len(media_urls)}장).")
    kids = []
    for u in media_urls:
        if is_video(u):
            r = _req("POST", f"{uid}/media", {"media_type": "VIDEO", "video_url": u, "is_carousel_item": "true",
                                              "access_token": token})
        else:
            r = _req("POST", f"{uid}/media", {"image_url": u, "is_carousel_item": "true", "access_token": token})
        kids.append((r["id"], is_video(u)))
    for k, vid in kids:
        _wait(k, token, tries=75 if vid else 30)
    c = _req("POST", f"{uid}/media", {"media_type": "CAROUSEL", "children": ",".join(k for k, _ in kids),
                                      "caption": caption[:2200], "access_token": token})
    _wait(c["id"], token, tries=75)
    r = _req("POST", f"{uid}/media_publish", {"creation_id": c["id"], "access_token": token})
    return r["id"]


def post_reel(uid: str, token: str, path, caption: str) -> str:
    """로컬 MP4 를 릴스로 올리고 게시물 id 를 돌려준다. 직접 업로드(rupload)라 공개 주소가 필요 없다(Unified/Facebook Login 만)."""
    c = _req("POST", f"{uid}/media", {"media_type": "REELS", "upload_type": "resumable", "share_to_feed": "true",
                                      "caption": caption[:2200], "access_token": token})
    data = open(path, "rb").read()
    req = urllib.request.Request(f"https://rupload.facebook.com/ig-api-upload/{VER}/{c['id']}", data=data, method="POST",
                                 headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(data))})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            r.read()
    except urllib.error.HTTPError as e:
        raise IGError(f"영상 업로드 {e.code}: {e.read().decode('utf-8', 'replace')[:200]}")
    _wait(c["id"], token, tries=75)
    return _req("POST", f"{uid}/media_publish", {"creation_id": c["id"], "access_token": token})["id"]


def permalink(media_id: str, token: str) -> str:
    try:
        return _req("GET", media_id, {"fields": "permalink", "access_token": token}).get("permalink", "")
    except IGError:
        return ""


# ── 성과 ──────────────────────────────────────────────
def recent_media(uid: str, token: str, limit: int = 50) -> list[dict]:
    """계정의 최근 게시물(릴스·캐러셀 모두)."""
    path = "me/media" if LOGIN == "instagram" else f"{uid}/media"
    return _req("GET", path, {"fields": "id,timestamp,permalink,media_product_type", "limit": limit,
                              "access_token": token}).get("data", [])


def media_insights(media_id: str, token: str) -> dict:
    """게시물 지표: views, reach, saved, shares, likes, comments, total_interactions (없는 항목은 빠짐)."""
    metrics = "views,reach,saved,shares,likes,comments,total_interactions"
    res = _req("GET", f"{media_id}/insights", {"metric": metrics, "access_token": token})
    out = {}
    for m in res.get("data", []):
        vals = m.get("values") or [{}]
        out[m.get("name")] = vals[0].get("value", m.get("total_value", {}).get("value"))
    return out


if __name__ == "__main__":
    tok, uid = os.environ.get("IG_ACCESS_TOKEN", ""), os.environ.get("IG_USER_ID", "")
    if not tok:
        print("IG_ACCESS_TOKEN 이 없어요.")
    else:
        print("로그인 방식:", LOGIN, "·", GRAPH)
        try:
            print("토큰 주인:", me(tok))
        except IGError as e:
            print("토큰 주인 확인 실패:", e)
        for a in accounts(tok):
            print("게시 가능한 인스타 계정:", a.get("username"), "→ IG_USER_ID =", a.get("id"))
        if uid:
            print("게시 한도:", publishing_limit(uid, tok))

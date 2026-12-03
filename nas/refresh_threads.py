"""NAS 전용 — 스레드 장기 토큰을 주 1회 연장해 /data/threads_token 에 저장한다.

GitHub 에서는 threads.yml 이 매주 연장해 GitHub 시크릿을 바꿨지만, NAS 는 .env 를 읽으므로
연장된 토큰을 파일로 들고 있어야 한다. loop_inbox.sh 가 매 회차 이 파일을 우선 사용한다.
"""
import json, os, sys, time, urllib.parse, urllib.request

sys.path.insert(0, "/work/repo/scraper")
import threads_api as T  # noqa: E402

TOKEN_FILE = "/data/threads_token"
STAMP = "/data/threads_token.stamp"
WEEK = 6 * 86400


def tg(text: str) -> None:
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not (tok and chat):
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=20)
    except Exception:
        pass


def main() -> int:
    if os.path.exists(STAMP) and time.time() - os.path.getmtime(STAMP) < WEEK:
        return 0
    token = (os.environ.get("THREADS_ACCESS_TOKEN") or "").strip()
    if not token:
        return 0
    try:
        res = T.refresh_long_lived(token)
    except Exception as e:
        tg(f"⚠️ [NAS] 스레드 토큰 연장 실패: {e}\n17_스레드설정.bat 으로 새 토큰을 만든 뒤 NAS .env 를 바꿔 주세요.")
        print("연장 실패:", e)
        # 실패하면 하루 뒤에 다시 시도(20초마다 알림이 쏟아지지 않게)
        with open(STAMP, "w") as f:
            f.write("fail")
        t = time.time() - WEEK + 86400
        os.utime(STAMP, (t, t))
        return 1
    new = (res.get("access_token") or "").strip()
    days = int(res.get("expires_in", 0)) // 86400
    if new:
        tmp = TOKEN_FILE + ".tmp"
        with open(tmp, "w") as f:
            f.write(new)
        os.chmod(tmp, 0o600)
        os.replace(tmp, TOKEN_FILE)
    with open(STAMP, "w") as f:
        f.write(json.dumps({"at": int(time.time()), "days": days}))
    print(f"스레드 토큰 연장 완료 — 약 {days}일")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""
youtube_auth.py — 쇼츠 업로드용 유튜브 권한 받기(한 번만, 사람이 직접).

준비
  1) Google Cloud 콘솔 → (TTS 와 같은) 프로젝트 → API 및 서비스 → 'YouTube Data API v3' 사용 설정
  2) OAuth 동의 화면: 외부, 테스트 사용자에 채널 주인 구글 계정 추가
     (게시 상태가 '테스트'면 갱신 토큰이 7일 뒤 만료된다 → 계속 쓰려면 '프로덕션'으로 게시)
  3) 사용자 인증 정보 → OAuth 클라이언트 ID → 유형 '데스크톱 앱' → JSON 다운로드

실행: python tools/youtube_auth.py 내려받은_클라이언트.json
브라우저가 열리면 채널 주인 계정으로 로그인·허용 → 아래 세 값을 GitHub 저장소 Settings → Secrets 에 넣는다.
  YT_CLIENT_ID · YT_CLIENT_SECRET · YT_REFRESH_TOKEN
화면에 비밀값이 찍히니 다른 사람이 보는 화면에서는 실행하지 않는다. 클라이언트 JSON 은 레포에 넣지 않는다.
"""
import json
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    flow = InstalledAppFlow.from_client_secrets_file(sys.argv[1], SCOPES)
    cred = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    if not cred.refresh_token:
        print("갱신 토큰을 받지 못했어요. 구글 계정 → 보안 → 타사 액세스에서 이 앱을 지우고 다시 실행하세요.")
        return 1
    print(json.dumps({"YT_CLIENT_ID": cred.client_id, "YT_CLIENT_SECRET": cred.client_secret,
                      "YT_REFRESH_TOKEN": cred.refresh_token}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

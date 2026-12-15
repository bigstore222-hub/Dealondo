"""PreToolUse 가드: 위험 명령과 비밀 파일 접근을 실행 직전에 차단한다.

CLAUDE.md 규칙은 긴 세션에서 놓칠 수 있어 코드로 강제한다.
차단하면 permissionDecision=deny JSON 을 stdout 에 내고 exit 0.
"""
import json
import re
import sys

# 명령줄 규칙: (정규식, 차단 이유)
BASH_RULES = [
    (r"\brm\s+(-\w*r\w*f|-\w*f\w*r|-r\s+-f|-f\s+-r)\b|Remove-Item\b[^\n;|&]*-Recurse",
     "재귀 강제 삭제(rm -rf / Remove-Item -Recurse) 금지"),
    (r"\b(rm|del|Remove-Item)\b[^\n;|&]*\.db(-shm|-wal)?\b",
     "radar.db 등 DB 파일 삭제 금지"),
    (r"\bDROP\s+(TABLE|DATABASE)\b|\bTRUNCATE\b",
     "DROP/TRUNCATE 금지"),
    (r"\bDELETE\s+FROM\b(?!.*\bWHERE\b)",
     "WHERE 없는 DELETE FROM 금지"),
    (r"\bgit\s+add\b[^\n;|&]*(docs_private|(^|[\s/\\])\.env\b|\.db\b)",
     "docs_private / .env / *.db 는 git add 금지"),
    (r"\bgit\s+push\b[^\n;|&]*(--force\b|\s-f\b)",
     "force push 금지"),
]

# .env 계열 (예시 파일은 허용)
ENV_RE = re.compile(r"(^|[\\/])\.env(\.(?!example$|sample$)[^\\/]*)?$")


def deny(reason):
    json.dump({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": f"[딜온도 가드] {reason}. 필요하면 사용자가 직접 실행.",
    }}, sys.stdout, ensure_ascii=False)
    sys.exit(0)


def main():
    data = json.load(sys.stdin)
    tool, args = data.get("tool_name", ""), data.get("tool_input", {})
    if tool == "Bash":
        cmd = args.get("command", "")
        for pattern, reason in BASH_RULES:
            if re.search(pattern, cmd, re.I):
                deny(reason)
    elif tool in ("Read", "Edit", "Write", "MultiEdit"):
        path = args.get("file_path", "")
        if ENV_RE.search(path):
            deny(f".env 접근 금지 ({path})")


if __name__ == "__main__":
    main()

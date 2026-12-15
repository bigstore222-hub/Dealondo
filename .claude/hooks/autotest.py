"""PostToolUse: 파이썬 소스 수정 직후 전체 테스트(약 4초)를 돌려 정규화·가격 규칙 회귀를 즉시 잡는다.

실패하면 exit 2 + stderr 로 요약을 Claude 에게 돌려준다.
"""
import json
import os
import subprocess
import sys

data = json.load(sys.stdin)
path = data.get("tool_input", {}).get("file_path", "")
if not path.endswith(".py"):
    sys.exit(0)

root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or "."
try:
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "scraper", "-q", "-x", "--no-header"],
        cwd=root, capture_output=True, text=True, timeout=120,
    )
except subprocess.TimeoutExpired:
    print("[딜온도 자동테스트] 120초 초과", file=sys.stderr)
    sys.exit(2)

if r.returncode != 0:
    tail = "\n".join((r.stdout + r.stderr).strip().splitlines()[-25:])
    print(f"[딜온도 자동테스트] 실패 — {os.path.basename(path)} 수정 후 pytest 깨짐:\n{tail}", file=sys.stderr)
    sys.exit(2)

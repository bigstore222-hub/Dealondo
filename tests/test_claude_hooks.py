"""`.claude/hooks/guard.py` 차단 규칙 회귀 테스트."""
import json
import subprocess
import sys
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "guard.py"


def denied(tool, **tool_input):
    r = subprocess.run([sys.executable, str(GUARD)], capture_output=True, text=True,
                       input=json.dumps({"tool_name": tool, "tool_input": tool_input}))
    assert r.returncode == 0
    return '"deny"' in r.stdout


def test_blocks_dangerous_bash():
    for cmd in ["rm -rf build", "rm -fr x", "sqlite3 radar.db 'DROP TABLE deals'",
                "sqlite3 radar.db 'DELETE FROM deals'", "git add docs_private/a.md",
                "git add nas/.env", "git add radar.db", "git push --force origin main",
                "rm radar.db-wal"]:
        assert denied("Bash", command=cmd), cmd


def test_allows_normal_bash():
    for cmd in ["git add scraper/sources.py", "sqlite3 radar.db 'DELETE FROM deals WHERE id=1'",
                "python -m pytest tests -q", "git push origin feat/x", "rm tmp.txt"]:
        assert not denied("Bash", command=cmd), cmd


def test_env_files():
    assert denied("Read", file_path="F:/x/nas/.env")
    assert denied("Edit", file_path="C:\\x\\.env.production")
    assert not denied("Read", file_path="F:/x/nas/.env.example")
    assert not denied("Read", file_path="F:/x/scraper/env_utils.py")

"""
rules.py — config/curation_rules.json 로더. 큐레이션 기준(숫자·사전·정규식)의 유일한 원본.
JS 쪽(dealondo-ops/scripts/ego/curation.mjs)도 같은 파일을 읽는다. 없거나 깨졌으면 예전 값으로 돌지 않고 바로 죽는다.
"""
from __future__ import annotations
import json
import os
import re

SUPPORTED_MAJOR = "1"
PATH = os.environ.get("RADAR_CURATION_RULES") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "curation_rules.json")


def _load() -> dict:
    with open(PATH, encoding="utf-8") as f:
        r = json.load(f)
    ver = str(r.get("schema_version", ""))
    if ver.split(".")[0] != SUPPORTED_MAJOR:
        raise RuntimeError(f"curation_rules.json schema_version {ver!r} 미지원(필요: {SUPPORTED_MAJOR}.x) — {PATH}")
    for k in ("thresholds", "brands", "tech_brands", "category_keywords", "excluded", "voltage"):
        if k not in r:
            raise RuntimeError(f"curation_rules.json 에 '{k}' 없음 — {PATH}")
    return r


R = _load()
T = R["thresholds"]


def rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.I)

"""Clean-room IP firewall & zero-emoji verification suite."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_TERMS = [
    re.compile(r"\bpilz\b", re.IGNORECASE),
    re.compile(r"\bsafespec\b", re.IGNORECASE),
    re.compile(r"\biso[\s_-]?13849\b", re.IGNORECASE),
    re.compile(r"\b2023/1230\b", re.IGNORECASE),
    re.compile(r"\bpnoz", re.IGNORECASE),
    re.compile(r"\bsovos\b", re.IGNORECASE),
    re.compile(r"\bwebrunner\b", re.IGNORECASE),
]

EMOJI_RE = re.compile(
    "[\U0001F300-\U0001F6FF\U0001F900-\U0001FAFF\U00002600-\U000027BF]",
    flags=re.UNICODE,
)

SCAN_EXTENSIONS = {".py", ".html", ".json", ".toml", ".md", ".yml", ".yaml", ".svg"}
SKIP_DIRS = {".venv", ".git", "__pycache__", ".pytest_cache", ".ruff_cache", "dist", "build"}


def _iter_project_files() -> list[Path]:
    files: list[Path] = []
    for p in ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.is_file() and p.suffix.lower() in SCAN_EXTENSIONS and p.name != "test_clean_room_ip.py":
            files.append(p)
    return files


def test_clean_room_ip_and_zero_emojis():
    violations: list[str] = []
    for path in _iter_project_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        rel = path.relative_to(ROOT)
        for pattern in FORBIDDEN_TERMS:
            if pattern.search(text):
                violations.append(f"Forbidden term {pattern.pattern} found in {rel}")
        if EMOJI_RE.search(text):
            violations.append(f"Emoji character found in {rel}")
    assert not violations, "\n".join(violations)

#!/usr/bin/env python3
"""Repository hygiene checks run in CI. Stdlib only; run locally with:

    python3 .github/scripts/check_repo.py
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Files that hold personal data and must never be committed (mirrors .gitignore).
FORBIDDEN = re.compile(
    r"^(cvs|job-search-config|\.job-search-state)/"
    r"|\.(pdf|xlsx|xls|docx|db|sqlite3?)$"
    r"|(^|/)\.claude/settings\.local\.json$"
    r"|(^|/)\.env(\..*)?$",
    re.IGNORECASE,
)

JSON_GLOBS = ["registry/*.json", "config/*.json", "tests/fixtures/**/*.json", ".claude/settings.json"]


def tracked_files():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    return [p for p in out.stdout.decode().split("\0") if p]


def frontmatter_name(path):
    text = path.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    if not m:
        return None
    for line in m.group(1).splitlines():
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    return None


def main():
    errors = []

    for f in tracked_files():
        if FORBIDDEN.search(f):
            errors.append(f"{f}: personal-data file type or folder must not be committed")

    for pattern in JSON_GLOBS:
        for p in sorted(ROOT.glob(pattern)):
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except ValueError as e:
                errors.append(f"{p.relative_to(ROOT)}: invalid JSON ({e})")

    for skill in sorted((ROOT / ".claude/skills").glob("*/SKILL.md")):
        name = frontmatter_name(skill)
        if name != skill.parent.name:
            errors.append(f"{skill.relative_to(ROOT)}: frontmatter name {name!r} must be {skill.parent.name!r}")

    for agent in sorted((ROOT / ".claude/agents").glob("*.md")):
        name = frontmatter_name(agent)
        if name != agent.stem:
            errors.append(f"{agent.relative_to(ROOT)}: frontmatter name {name!r} must be {agent.stem!r}")

    for e in errors:
        print(f"::error::{e}" if "GITHUB_ACTIONS" in os.environ else f"error: {e}")
    if errors:
        return 1
    print("Repository checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

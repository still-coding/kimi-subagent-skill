#!/usr/bin/env python3
"""Print the kimi-subagent skill version and where it comes from.

  skill_version.py           one line: version, git state, install type
  skill_version.py --json    the same as JSON, plus the last auto-update log line

The version is kimi-subagent/VERSION. In a git checkout, `git describe` adds how far the
checkout is from the release tag (v1.0.1-3-gabc1234) and whether it has local changes.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = SKILL_DIR.parent
MARKER = ".kimi-skill-auto-update"


def version() -> str:
    try:
        return (SKILL_DIR / "VERSION").read_text().strip() or "unknown"
    except OSError:
        return "unknown"


def git_describe() -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(REPO_DIR), "describe", "--tags", "--match", "v*", "--dirty", "--always"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip() or None


def install_type() -> str:
    if (REPO_DIR / MARKER).is_file():
        return "auto-update"
    if (REPO_DIR / ".git").exists():
        return "git checkout"
    return "copy"


def last_update() -> str | None:
    log = Path.home() / ".cache" / "kimi-subagent" / "update.log"
    try:
        lines = log.read_text().splitlines()
    except OSError:
        return None
    return lines[-1] if lines else None


def info() -> dict:
    data = {"version": version(), "git": git_describe(), "install": install_type(), "path": str(SKILL_DIR)}
    if data["install"] == "auto-update":
        data["last_update"] = last_update()
    return data


def one_line(data: dict) -> str:
    line = f"kimi-subagent {data['version']}"
    extra = [data["install"]]
    if data["git"] and data["git"] != f"v{data['version']}":
        extra.insert(0, data["git"])
    return f"{line} ({', '.join(extra)}) {data['path']}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true", help="print JSON, including the last auto-update result")
    args = ap.parse_args(argv)
    data = info()
    print(json.dumps(data, indent=2) if args.json else one_line(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())

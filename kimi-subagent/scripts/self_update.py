#!/usr/bin/env python3
"""Fast-forward an auto-update installation without blocking session startup."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

MARKER = ".kimi-skill-auto-update"
CHECK_INTERVAL_SECONDS = 6 * 60 * 60
GIT_TIMEOUT_SECONDS = 30


def repository_root() -> Path:
    return Path(__file__).resolve().parents[2]


def cache_dir() -> Path:
    return Path.home() / ".cache" / "kimi-subagent"


def stamp_path() -> Path:
    return cache_dir() / "last-update-check"


def recently_checked() -> bool:
    try:
        return time.time() - stamp_path().stat().st_mtime < CHECK_INTERVAL_SECONDS
    except OSError:
        return False


def write_stamp() -> None:
    stamp = stamp_path()
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.touch()


def log(message: str) -> None:
    path = cache_dir() / "update.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with path.open("a") as stream:
        stream.write(f"{timestamp} {message}\n")


def git(repo: Path, arguments: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *arguments],
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_SECONDS,
    )


def output_detail(result: subprocess.CompletedProcess) -> str:
    return " ".join((result.stderr or result.stdout).strip().split())


def head(repo: Path) -> Optional[str]:
    result = git(repo, ["rev-parse", "HEAD"])
    return result.stdout.strip() if result.returncode == 0 else None


def update(repo: Path) -> None:
    try:
        status = git(repo, ["status", "--porcelain"])
        if status.returncode != 0:
            log(f"skipped: git status failed: {output_detail(status)}")
            return
        if status.stdout.strip():
            log("skipped: working tree is not clean")
            return

        upstream = git(repo, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
        if upstream.returncode != 0:
            log("skipped: current branch has no upstream")
            return

        before = head(repo)
        try:
            fetched = git(repo, ["fetch", "--quiet"])
        except subprocess.TimeoutExpired:
            log("failed: git fetch timed out after 30 seconds")
            return
        if fetched.returncode != 0:
            log(f"failed: git fetch failed: {output_detail(fetched)}")
            return

        merged = git(repo, ["merge", "--ff-only", "@{u}"])
        if merged.returncode != 0:
            log(
                "skipped: history diverged or merge was not fast-forward; "
                f"left unchanged: {output_detail(merged)}"
            )
            return
        after = head(repo)
        if before == after:
            log("updated: already up to date")
        else:
            log(f"updated: fast-forwarded {before or 'unknown'} to {after or 'unknown'}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"failed: {exc}")


def start_detached_child() -> None:
    with open(os.devnull, "rb") as stdin, open(os.devnull, "wb") as stdout, open(
        os.devnull, "wb"
    ) as stderr:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--child"],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
            close_fds=True,
        )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--now", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.child:
        try:
            update(repository_root())
        except Exception:
            pass
        return 0

    try:
        if os.environ.get("KIMI_SKILL_AUTO_UPDATE") == "off":
            return 0
        if recently_checked():
            return 0
        repo = repository_root()
        if not (repo / MARKER).is_file():
            return 0
        write_stamp()
        if args.now:
            update(repo)
        else:
            start_detached_child()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

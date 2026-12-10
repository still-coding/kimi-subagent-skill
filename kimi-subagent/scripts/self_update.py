#!/usr/bin/env python3
"""Update an auto-update installation to the newest verified release tag."""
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


def allowed_signers_path() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config) if config else Path.home() / ".config"
    return base / "kimi-subagent" / "allowed_signers"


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


def current_tag(repo: Path) -> Optional[str]:
    result = git(repo, ["tag", "--points-at", "HEAD", "--list", "v*", "--sort=-version:refname"])
    tags = result.stdout.splitlines() if result.returncode == 0 else []
    return tags[0] if tags else None


def verify_tag(repo: Path, tag: str, signers: Path) -> subprocess.CompletedProcess:
    return git(
        repo,
        [
            "-c",
            f"gpg.ssh.allowedSignersFile={signers}",
            "verify-tag",
            tag,
        ],
    )


def update(repo: Path) -> None:
    try:
        status = git(repo, ["status", "--porcelain"])
        if status.returncode != 0:
            log(f"skipped: git status failed: {output_detail(status)}")
            return
        if status.stdout.strip():
            log("skipped: working tree is not clean")
            return

        signers = allowed_signers_path()
        if not signers.is_file():
            log(f"skipped: no trusted signer file at {signers}")
            return

        current = current_tag(repo)
        if current is None:
            log("skipped: HEAD is not at a v* release tag")
            return

        before = head(repo)
        try:
            fetched = git(repo, ["fetch", "--quiet", "--tags", "origin"])
        except subprocess.TimeoutExpired:
            log("failed: git fetch timed out after 30 seconds")
            return
        if fetched.returncode != 0:
            log(f"failed: git fetch failed: {output_detail(fetched)}")
            return

        listed = git(repo, ["tag", "--list", "v*", "--sort=-version:refname"])
        if listed.returncode != 0:
            log(f"failed: could not list tags: {output_detail(listed)}")
            return

        for tag in listed.stdout.splitlines():
            if tag == current:
                log(f"updated: already up to date at {current}")
                return
            verified = verify_tag(repo, tag, signers)
            if verified.returncode != 0:
                log(f"skipped: tag {tag} is unsigned or unverifiable: {output_detail(verified)}")
                continue

            checked_out = git(repo, ["checkout", "--quiet", "--detach", f"refs/tags/{tag}"])
            if checked_out.returncode != 0:
                log(f"failed: could not check out {tag}: {output_detail(checked_out)}")
                return
            after = head(repo)
            log(f"updated: {current}..{tag} ({before or 'unknown'}..{after or 'unknown'})")
            return

        log(f"updated: no verified v* tag newer than {current}")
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

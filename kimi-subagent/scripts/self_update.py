#!/usr/bin/env python3
"""Update an auto-update installation to the newest verified release tag."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, NamedTuple, Optional, Tuple

MARKER = ".kimi-skill-auto-update"
CHECK_INTERVAL_SECONDS = 6 * 60 * 60
GIT_TIMEOUT_SECONDS = 30
SEMVER_PART = re.compile(r"^[0-9A-Za-z-]+$")


class Version(NamedTuple):
    major: int
    minor: int
    patch: int
    prerelease: Optional[Tuple[str, ...]]


class TagInfo(NamedTuple):
    name: str
    commit: str
    version: Version


def parse_version(tag: str) -> Optional[Version]:
    if not tag.startswith("v") or tag.count("+") > 1:
        return None
    core_and_pre, build_separator, build = tag[1:].partition("+")
    if (build_separator and not build) or (
        build and any(not SEMVER_PART.match(part) for part in build.split("."))
    ):
        return None
    core, separator, prerelease = core_and_pre.partition("-")
    parts = core.split(".")
    if len(parts) != 3 or any(
        not part.isdigit() or (len(part) > 1 and part.startswith("0")) for part in parts
    ):
        return None
    pre = None
    if separator:
        pre = tuple(prerelease.split("."))
        if any(
            not SEMVER_PART.match(part)
            or (part.isdigit() and len(part) > 1 and part.startswith("0"))
            for part in pre
        ):
            return None
    return Version(*(int(part) for part in parts), pre)


def compare_versions(left: Version, right: Version) -> int:
    left_core = left[:3]
    right_core = right[:3]
    if left_core != right_core:
        return 1 if left_core > right_core else -1
    if left.prerelease is None or right.prerelease is None:
        if left.prerelease == right.prerelease:
            return 0
        return 1 if left.prerelease is None else -1
    for left_part, right_part in zip(left.prerelease, right.prerelease):
        if left_part == right_part:
            continue
        if left_part.isdigit() and right_part.isdigit():
            return 1 if int(left_part) > int(right_part) else -1
        if left_part.isdigit() != right_part.isdigit():
            return -1 if left_part.isdigit() else 1
        return 1 if left_part > right_part else -1
    if len(left.prerelease) == len(right.prerelease):
        return 0
    return 1 if len(left.prerelease) > len(right.prerelease) else -1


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


def tag_info(repo: Path, tag: str) -> Tuple[Optional[TagInfo], Optional[str]]:
    result = git(repo, ["cat-file", "tag", f"refs/tags/{tag}"])
    if result.returncode != 0:
        return None, "is not an annotated tag"
    headers = {}
    for line in result.stdout.splitlines():
        if not line:
            break
        key, separator, value = line.partition(" ")
        if separator and key in {"object", "type", "tag"}:
            headers[key] = value
    if headers.get("tag") != tag:
        return None, f"has mismatched tag header {headers.get('tag') or '(missing)'}"
    if headers.get("type") != "commit" or not headers.get("object"):
        return None, "does not point directly to a commit"
    version = parse_version(tag)
    if version is None:
        return None, "is not a valid v-prefixed semantic version"
    return TagInfo(tag, headers["object"], version), None


def verify_tag(repo: Path, tag: str, signers: Path) -> subprocess.CompletedProcess:
    return git(
        repo,
        [
            "-c",
            f"gpg.ssh.allowedSignersFile={signers}",
            "verify-tag",
            f"refs/tags/{tag}",
        ],
    )


def tagged_version_matches(repo: Path, info: TagInfo) -> bool:
    path = f"{info.commit}:kimi-subagent/VERSION"
    exists = git(repo, ["cat-file", "-e", path])
    if exists.returncode != 0:
        return True
    contents = git(repo, ["show", path])
    return contents.returncode == 0 and contents.stdout.strip() == info.name[1:]


def current_tag(repo: Path, signers: Path) -> Optional[TagInfo]:
    result = git(repo, ["tag", "--points-at", "HEAD", "--list", "v*", "--sort=-version:refname"])
    tags = result.stdout.splitlines() if result.returncode == 0 else []
    current_head = head(repo)
    for tag in tags:
        info, error = tag_info(repo, tag)
        if error or info.commit != current_head:
            continue
        if verify_tag(repo, tag, signers).returncode == 0 and tagged_version_matches(repo, info):
            return info
    return None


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

        current = current_tag(repo, signers)
        if current is None:
            log("skipped: HEAD is not at a verified v* release tag")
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
            info, error = tag_info(repo, tag)
            if error:
                if error == "is not an annotated tag":
                    log(f"skipped: tag {tag} is unsigned or unverifiable: {error}")
                else:
                    log(f"skipped: tag {tag} {error}")
                continue
            verified = verify_tag(repo, tag, signers)
            if verified.returncode != 0:
                detail = output_detail(verified)
                if "no principal matched" in detail.lower():
                    log(
                        f"skipped: tag {tag} is signed by an untrusted key; "
                        "re-pin with install.sh --signer"
                    )
                else:
                    log(f"skipped: tag {tag} is unsigned or unverifiable: {detail}")
                continue
            if compare_versions(info.version, current.version) <= 0:
                continue
            if not tagged_version_matches(repo, info):
                log(f"skipped: tag {tag} does not match kimi-subagent/VERSION")
                continue

            checked_out = git(repo, ["checkout", "--quiet", "--detach", info.commit])
            if checked_out.returncode != 0:
                log(f"failed: could not check out {tag}: {output_detail(checked_out)}")
                return
            after = head(repo)
            log(f"updated: {current.name}..{tag} ({before or 'unknown'}..{after or 'unknown'})")
            return

        log(f"updated: no verified v* tag newer than {current.name}")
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
    parser.add_argument(
        "--force",
        action="store_true",
        help="check for a newer signed release now, ignoring the 6-hour interval, and print the result",
    )
    args = parser.parse_args(argv)

    if args.force:
        repo = repository_root()
        if not (repo / MARKER).is_file():
            print("not an auto-update install; nothing to do", file=sys.stderr)
            return 1
        write_stamp()
        update(repo)
        log_file = cache_dir() / "update.log"
        lines = log_file.read_text().splitlines() if log_file.exists() else []
        print(lines[-1] if lines else "no result logged")
        return 0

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

#!/usr/bin/env python3
"""Land a Kimi worktree's changes in the main checkout as uncommitted changes, then remove the worktree.

  kimi_land.py <worktree>            apply + clean up
  kimi_land.py <worktree> --check    only check that the patch applies; change nothing
  kimi_land.py <worktree> --keep     apply but keep the worktree
  kimi_land.py <worktree> --3way     apply with Git's three-way fallback
  kimi_land.py <worktree> --discard  throw the worktree away without applying

Junk (__pycache__, *.pyc, .pytest_cache, .mypy_cache, .ruff_cache) and dependency directories
(node_modules, .venv, venv) are left out of the patch.
Refuses to apply a run that did not finish cleanly (quota, error, timeout: its report may be missing and
its changes unreviewed) unless you pass --force. A live running process requires --force-running even with
--force. Always lists packaging/config changes and new untracked folders first, since those are where
unrequested workarounds hide (package.json, lockfiles, CI, vendor/).
Prints the main checkout's `git status --short` and `git diff --stat` afterwards.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
from pathlib import Path

JUNK = ["__pycache__", "*.pyc", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        "node_modules", ".venv", "venv"]
# Basenames and path patterns for packaging, dependency, build and CI configuration.
PACKAGING = [
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", ".npmrc",
    ".yarnrc*", ".nvmrc", "pyproject.toml", "setup.py", "setup.cfg", "requirements*.txt", "Pipfile*",
    "poetry.lock", "uv.lock", "Cargo.toml", "Cargo.lock", "go.mod", "go.sum", "Gemfile*", "composer.*",
    "pom.xml", "build.gradle*", "Makefile", "Dockerfile*", "docker-compose*", "*.config.js", "*.config.ts",
    "*.config.mjs", "*.config.cjs", "tsconfig*.json", "babel.config.*", ".babelrc*", "tox.ini",
    ".claude/*", ".kimi-code/*", ".husky/*", ".envrc", ".vscode/*", ".idea/*", ".gitattributes",
    ".gitmodules", ".github/*", ".gitlab-ci*", ".circleci/*", "Jenkinsfile", ".pre-commit-config.yaml",
    "*.gemspec",
]


def git(cwd, *args, check=True, input=None):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=input is None or isinstance(input, str),
                       input=input)
    if check and r.returncode != 0:
        sys.exit(f"kimi_land: git {' '.join(args)} failed:\n{r.stderr if isinstance(r.stderr, str) else r.stderr.decode()}")
    return r


def process_alive(identifier, *, group: bool = False) -> bool:
    if not isinstance(identifier, int) or isinstance(identifier, bool) or identifier <= 0:
        return False
    try:
        if group:
            os.killpg(identifier, 0)
        else:
            os.kill(identifier, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def run_status(wt: Path) -> dict:
    """The recorded state, including a missing status and whether a running process is alive."""
    gd = git(wt, "rev-parse", "--absolute-git-dir", check=False).stdout.strip()
    try:
        status = json.loads((Path(gd) / "kimi-run-status.json").read_text())
    except (OSError, json.JSONDecodeError) as exc:
        return {"status": "missing", "error": f"kimi-run-status.json is missing or invalid: {exc}"}
    if not isinstance(status, dict):
        return {"status": "missing", "error": "kimi-run-status.json does not contain an object"}
    if status.get("status") == "running":
        status["pid_alive"] = process_alive(status.get("pid"))
        status["pgid_alive"] = process_alive(status.get("pgid"), group=True)
        status["process_alive"] = status["pid_alive"] or status["pgid_alive"]
    return status


def is_packaging(path: str) -> bool:
    return any(fnmatch.fnmatch(path, pat) or fnmatch.fnmatch(path.rsplit("/", 1)[-1], pat) for pat in PACKAGING)


def packaging_report(patch: bytes, main_repo: Path) -> list[str]:
    """Lines describing packaging/config edits and brand-new top-level folders, read from the patch itself
    (new untracked files are only visible there: the worktree index is reset after the patch is built)."""
    files, cur = [], None  # (status, path)
    for line in patch.decode("utf-8", "replace").splitlines():
        if line.startswith("diff --git "):
            cur = [ "M", line.rsplit(" b/", 1)[-1] ]
            files.append(cur)
        elif cur and line.startswith("new file mode"):
            cur[0] = "A"
        elif cur and line.startswith("deleted file mode"):
            cur[0] = "D"
    lines, new_dirs = [], set()
    for status, path in files:
        if is_packaging(path):
            lines.append(f"  {status}  {path}")
        top = path.split("/", 1)[0]
        if status == "A" and "/" in path and not (main_repo / top).exists():
            new_dirs.add(top + "/")
    lines += [f"  A  {d} (new folder, not in the checkout)" for d in sorted(new_dirs)]
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("worktree")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--keep", action="store_true")
    g.add_argument("--discard", action="store_true")
    ap.add_argument("--3way", dest="three_way", action="store_true",
                    help="let git apply fall back to a three-way merge")
    ap.add_argument("--force", action="store_true",
                    help="apply despite an unfinished run or Git/dependency safety changes")
    ap.add_argument("--force-running", action="store_true",
                    help="apply or discard even while the recorded Kimi process is still alive")
    args = ap.parse_args()

    wt = Path(args.worktree).expanduser().resolve()
    rs = run_status(wt)
    live_running = rs.get("status") == "running" and rs.get("process_alive")
    if live_running and not args.force_running:
        print(f"WARNING: this Kimi run ended with status 'running': {rs.get('error') or 'no error text'}\n"
              "  Its final report may be missing, so its changes are unreviewed and any workarounds unreported.")
        sys.exit("kimi_land: refusing a running Kimi process whose recorded pid/pgid is still alive. "
                 "Wait for it to finish, or re-run with --force-running after reviewing the risk.")
    if rs.get("repo_root"):
        main_repo = Path(rs["repo_root"]).expanduser().resolve()
    else:
        worktrees = git(wt, "worktree", "list", "--porcelain").stdout.splitlines()
        first = next((line[len("worktree "):] for line in worktrees if line.startswith("worktree ")), None)
        if not first:
            sys.exit("kimi_land: could not determine the main checkout from git worktree list")
        main_repo = Path(first).resolve()
    if main_repo == wt:
        sys.exit("kimi_land: that path is the main checkout, not a worktree")

    if args.discard:
        git(main_repo, "worktree", "remove", "--force", str(wt))
        print(f"discarded {wt}")
        return 0

    unfinished = rs.get("status") != "ok" and not live_running
    if unfinished:
        print(f"WARNING: this Kimi run ended with status '{rs.get('status')}': {rs.get('error') or 'no error text'}\n"
              "  Its final report may be missing, so its changes are unreviewed and any workarounds unreported.")
    git_changes = rs.get("git_changes")
    if git_changes:
        print("GIT METADATA / HOOK changes detected during the Kimi run:")
        print(json.dumps(git_changes, indent=2, ensure_ascii=False))
    deps_changed = rs.get("deps_changed")
    if deps_changed:
        print("SHARED DEPENDENCY changes detected during the Kimi run:")
        print(json.dumps(deps_changed, indent=2, ensure_ascii=False))
    if unfinished and not (args.check or args.force):
        sys.exit("kimi_land: refusing to apply an unfinished or unverified run. Review the worktree "
                 "(git -C <worktree> diff), then re-run with --force, or --discard it.")
    if (git_changes or deps_changed) and not args.force:
        sys.exit("kimi_land: refusing to land because the run changed Git metadata/hooks or shared dependencies. "
                 "Review the changes above, then re-run with --force, or --discard it.")

    base_sha = rs.get("base_sha") or git(wt, "rev-parse", "HEAD").stdout.strip()
    excludes = [f":(exclude,glob)**/{p}" for p in JUNK]
    git(wt, "add", "-N", "--", ".", *excludes)
    try:
        patch = subprocess.run(["git", "-C", str(wt), "diff", base_sha, "--binary", "--", ".", *excludes],
                               capture_output=True).stdout
        touched = git(wt, "diff", "--no-renames", "--name-only", "-z", base_sha, "--", ".", *excludes).stdout
    finally:
        git(wt, "reset", "-q")
    if not patch.strip():
        print("no changes in the worktree")
        return 0

    touched_paths = [path for path in touched.split("\0") if path]
    if touched_paths:
        dirty = git(main_repo, "status", "--porcelain", "--untracked-files=no", "--", *touched_paths).stdout
        if dirty:
            sys.exit("kimi_land: refusing to overwrite uncommitted tracked changes in the main checkout "
                     f"to files touched by this patch:\n{dirty.rstrip()}")

    head_moved = git(main_repo, "rev-parse", "HEAD").stdout.strip() != base_sha
    pk = packaging_report(patch, main_repo)
    if pk:
        print("PACKAGING / CONFIG changes to review first (git diff these files):")
        print("\n".join(pk))

    if head_moved and not args.three_way:
        checked = subprocess.run(["git", "-C", str(main_repo), "apply", "--check"],
                                 input=patch, capture_output=True)
        if checked.returncode != 0:
            sys.exit("kimi_land: HEAD moved since base_sha and the patch fails `git apply --check`; "
                     "review the change and re-run with --3way, or update the worktree:\n"
                     f"{checked.stderr.decode()}")

    apply_args = ["apply"]
    if args.check:
        apply_args.append("--check")
    if args.three_way:
        apply_args.append("--3way")
    r = subprocess.run(["git", "-C", str(main_repo), *apply_args], input=patch, capture_output=True)
    if r.returncode != 0:
        suggestion = " Re-run with --3way after reviewing the conflict." if head_moved and not args.three_way else ""
        sys.exit(f"kimi_land: patch does not apply to the main checkout.{suggestion}\n{r.stderr.decode()}")
    if args.check:
        print("patch applies cleanly")
        return 0

    if not args.keep:
        git(main_repo, "worktree", "remove", "--force", str(wt))
    print(f"applied to {main_repo} (uncommitted){'' if args.keep else '; worktree removed'}")
    print(git(main_repo, "status", "--short").stdout.rstrip())
    print(git(main_repo, "diff", "--stat").stdout.rstrip())
    return 0


if __name__ == "__main__":
    sys.exit(main())

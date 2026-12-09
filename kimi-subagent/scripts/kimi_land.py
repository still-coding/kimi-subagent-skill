#!/usr/bin/env python3
"""Land a Kimi worktree's changes in the main checkout as uncommitted changes, then remove the worktree.

  kimi_land.py <worktree>            apply + clean up
  kimi_land.py <worktree> --check    only check that the patch applies; change nothing
  kimi_land.py <worktree> --keep     apply but keep the worktree
  kimi_land.py <worktree> --discard  throw the worktree away without applying

Junk (__pycache__, *.pyc, .pytest_cache, .mypy_cache, .ruff_cache) and dependency directories
(node_modules, .venv, venv) are left out of the patch.
Refuses to apply a run that did not finish cleanly (quota, error, timeout: its report may be missing and
its changes unreviewed) unless you pass --force. Always lists packaging/config changes and new untracked
folders first, since those are where unrequested workarounds hide (package.json, lockfiles, CI, vendor/).
Prints the main checkout's `git status --short` and `git diff --stat` afterwards.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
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
    ".github/*", ".gitlab-ci*", ".circleci/*", "Jenkinsfile", ".pre-commit-config.yaml", "*.gemspec",
]


def git(cwd, *args, check=True, input=None):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=input is None or isinstance(input, str),
                       input=input)
    if check and r.returncode != 0:
        sys.exit(f"kimi_land: git {' '.join(args)} failed:\n{r.stderr if isinstance(r.stderr, str) else r.stderr.decode()}")
    return r


def run_status(wt: Path) -> dict | None:
    """The status kimi_run.py recorded for this worktree, if any."""
    gd = git(wt, "rev-parse", "--absolute-git-dir", check=False).stdout.strip()
    try:
        return json.loads((Path(gd) / "kimi-run-status.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None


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
    ap.add_argument("--force", action="store_true", help="apply even though the Kimi run did not finish cleanly")
    args = ap.parse_args()

    wt = Path(args.worktree).expanduser().resolve()
    common = Path(git(wt, "rev-parse", "--git-common-dir").stdout.strip())
    if not common.is_absolute():
        common = (wt / common).resolve()
    main_repo = common.parent
    if main_repo == wt:
        sys.exit("kimi_land: that path is the main checkout, not a worktree")

    if args.discard:
        git(main_repo, "worktree", "remove", "--force", str(wt))
        print(f"discarded {wt}")
        return 0

    excludes = [f":(exclude,glob)**/{p}" for p in JUNK]
    git(wt, "add", "-N", "--", ".", *excludes)
    try:
        patch = subprocess.run(["git", "-C", str(wt), "diff", "HEAD", "--binary", "--", ".", *excludes],
                               capture_output=True).stdout
    finally:
        git(wt, "reset", "-q")
    if not patch.strip():
        print("no changes in the worktree")
        return 0

    rs = run_status(wt)
    unfinished = rs is not None and rs.get("status") != "ok"
    if unfinished:
        print(f"WARNING: this Kimi run ended with status '{rs.get('status')}': {rs.get('error') or 'no error text'}\n"
              "  Its final report may be missing, so its changes are unreviewed and any workarounds unreported.")
        if not (args.check or args.force):
            sys.exit("kimi_land: refusing to apply an unfinished run. Review the worktree "
                     "(git -C <worktree> diff), then re-run with --force, or --discard it.")
    pk = packaging_report(patch, main_repo)
    if pk:
        print("PACKAGING / CONFIG changes to review first (git diff these files):")
        print("\n".join(pk))

    apply_args = ["apply", "--check"] if args.check else ["apply"]
    r = subprocess.run(["git", "-C", str(main_repo), *apply_args], input=patch, capture_output=True)
    if r.returncode != 0:
        sys.exit("kimi_land: patch does not apply to the main checkout "
                 f"(it probably changed since the worktree was created):\n{r.stderr.decode()}")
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

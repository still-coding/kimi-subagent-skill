#!/usr/bin/env python3
"""Land a Kimi worktree's changes in the main checkout as uncommitted changes, then remove the worktree.

  kimi_land.py <worktree>            apply + clean up
  kimi_land.py <worktree> --check    only check that the patch applies; change nothing
  kimi_land.py <worktree> --keep     apply but keep the worktree
  kimi_land.py <worktree> --discard  throw the worktree away without applying

Junk (__pycache__, *.pyc, .pytest_cache, .mypy_cache, .ruff_cache) is left out of the patch.
Prints the main checkout's `git status --short` and `git diff --stat` afterwards.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

JUNK = ["__pycache__", "*.pyc", ".pytest_cache", ".mypy_cache", ".ruff_cache"]


def git(cwd, *args, check=True, input=None):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=input is None or isinstance(input, str),
                       input=input)
    if check and r.returncode != 0:
        sys.exit(f"kimi_land: git {' '.join(args)} failed:\n{r.stderr if isinstance(r.stderr, str) else r.stderr.decode()}")
    return r


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("worktree")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--keep", action="store_true")
    g.add_argument("--discard", action="store_true")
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

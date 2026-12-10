# Changelog

All notable changes to the kimi-subagent skill. Versions follow [Semantic Versioning](https://semver.org/):
a major version for changes that break installs, flags or the brief contract, a minor version for new
features, and a patch version for fixes. Each release is a signed `vX.Y.Z` tag whose
`kimi-subagent/VERSION` matches it; make one with `./release.sh X.Y.Z`.

## Unreleased

### Added
- `kimi-subagent/VERSION`, this changelog, `scripts/skill_version.py` (also `kimi_run.py --version`)
  and `release.sh`.

## 1.0.1 - 2026-12-10

### Fixed
- `install.sh --auto-update` fetches tags when the clone already exists, so re-running it can find new
  releases.

## 1.0.0 - 2026-12-10

First signed release. Highlights:
- `kimi_run.py`: read mode with an allowlisted read-only profile, and write mode in a git worktree
  with linked dependencies, write slots, interrupt handling, and git and dependency fingerprinting.
- `kimi_land.py`: applies a reviewed worktree. It refuses unfinished runs, unsafe changes and dirty
  checkouts.
- `kimi_quota.py`: checks Kimi's plan limits before delegating.
- Optional usage hook and status line, which offer Kimi when Claude usage is high.
- Auto-update that follows signed release tags only.
- Evals: an offer/no-offer suite for `claude plugin eval`, and live delegation cases with
  `run_live.py`, including a `--baseline` comparison.

# Changelog

All notable changes to the kimi-subagent skill. Versions follow [Semantic Versioning](https://semver.org/):
a major version for changes that break installs, flags or the brief contract, a minor version for new
features, and a patch version for fixes. Each release is a signed `vX.Y.Z` tag whose
`kimi-subagent/VERSION` matches it; make one with `./release.sh X.Y.Z`.

## Unreleased

## 1.0.3 - 2026-12-11

### Added
- `self_update.py --force` checks for a newer signed release right away, ignoring the 6-hour interval, and prints
  the result. The SessionStart hook's `--now` stays throttled.

## 1.0.2 - 2026-12-11

### Security
- Auto-update installation and updates now reject renamed or non-commit tag objects, enforce semantic-version
  rollback protection, verify the current tag at `HEAD`, and check tagged `kimi-subagent/VERSION` values.
- Update logs identify releases signed by untrusted keys and explain how to re-pin after signing-key rotation.
- Read mode has no web access by default (`kimi_run.py --web` opts in). Kimi runs with workspace trust off, and
  `kimi_run.py` refuses a repo with its own `.kimi-code/` config unless `--trust-project-config`.
- Linked dependency dirs are fingerprinted recursively; changes (or a partial scan) block landing without `--force`.
- `kimi_land.py` flags auto-executing paths (`.claude/`, `.husky/`, `.envrc`, `.vscode/`, `.github/`, ...), refuses
  to touch a run whose process is still alive (`--force-running`), and snapshots `config.worktree` and `core.hooksPath`.

### Fixed
- Eval `offer-feature-unprompted` is now `no-delegate-feature-without-hook`. It asserted an unprompted offer
  without the usage hook, which the README says doesn't happen; it now checks that Claude never delegates on its own.
- `release.sh` now reverts release edits when tests fail and removes its unverified tag and release commit when
  signer verification fails.
- Settings-hook setup writes through symlinks, removes only exactly matching hook commands, and reports malformed
  hook containers without changing `settings.json`.
- Quota exhaustion is detected from the error's name, code or message.
- `kimi_land.py` applies to the recorded repo root, so submodules and `--separate-git-dir` repos land correctly.
- Resumed in-place write sessions keep the write slot and git safety snapshot.
- SKILL.md: expired-token guidance matches `kimi_quota.py` (run once with `--token-refresh`).

### Added
- `kimi-subagent/VERSION`, this changelog, `scripts/skill_version.py` (also `kimi_run.py --version`)
  and `release.sh`.
- Live evals can install the real usage hook (`usage_hook: low|high|off`), report fresh input, cache and output
  tokens separately with cost as the main comparison, and three trigger cases check when the skill is used.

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

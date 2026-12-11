# kimi-subagent: use Kimi Code CLI as a subagent from Claude Code

A [Claude Code](https://claude.com/claude-code) skill that lets Claude delegate work to [Kimi Code CLI](https://github.com/MoonshotAI/kimi-code) (`kimi`, Moonshot AI's coding agent). Claude writes a self-contained brief, runs `kimi` headless, and gets back a compact result: Kimi's final answer, its session id for follow-ups, token usage, the tools it used, and the files it changed.

Typical uses:
- **Second opinions.** Ask for a code review, a security review or a design critique from a different model family.
- **Parallel or offloaded coding.** Kimi works on a feature, bug fix, tests or a refactor in an isolated git worktree while Claude does something else.
- **Bulk or mechanical work.** Keep repetitive edits out of Claude's context window.
- **Very large inputs.** `kimi-for-coding` has a 1M-token context window.

Just ask: *"have kimi fix the failing tests"*, *"get a second opinion from kimi on auth.py"*, *"let kimi write the migration while you do the API"*.

You don't have to name Kimi, but for unprompted offers you need the optional [usage hook](#usage-aware-delegation). With it, Claude offers in one line to delegate substantial, self-contained work, and recommends it once your Claude plan usage gets high. It delegates only if you agree. Without the hook, Claude does such work itself: in evals, the skill description alone never produced an offer.

## How it works

| Piece | What it does |
|---|---|
| `kimi-subagent/SKILL.md` | Tells Claude when to delegate, how to write a brief, which model and effort to pick, the safety rules, and how to review and merge Kimi's work |
| `kimi-subagent/scripts/kimi_land.py` | Applies a Kimi worktree as uncommitted changes, including commits made inside it (diffs against `base_sha`); leaves out junk and dependency links, checks run, git and dependency safety, and removes the worktree (`--check`, `--keep`, `--3way`, `--discard`) |
| `kimi-subagent/scripts/kimi_run.py` | Wrapper (stdlib Python) around `kimi -p --output-format stream-json`: picks the model and effort, isolates writes, parses the stream, finds token usage and errors in Kimi's session log, and prints a summary |
| `kimi-subagent/scripts/kimi_quota.py` | Checks Kimi's own 5-hour, weekly and monthly limits and their reset times (same endpoint as Kimi's `/usage`; experimental, so failures read as "unknown" and never block). Claude runs it before large delegations |
| `kimi-subagent/scripts/skill_version.py` | Prints the installed skill version (`kimi-subagent/VERSION`), how far the checkout is from its release tag, the install type and, with `--json`, the last auto-update result. `kimi_run.py --version` prints the version alone |
| `kimi-subagent/scripts/usage_statusline.py`, `usage_hook.py`, `setup_usage_hook.py` | Optional usage-aware delegation (see below) and hook registration |
| `kimi-subagent/scripts/self_update.py` | Throttled, non-blocking updates between verified signed release tags for auto-update installs |
| `kimi-subagent/agents/readonly.md` | Kimi agent profile without Write, Edit or Bash, used for read-only reviews |
| `kimi-subagent/references/workflow.md` | Merging a worktree, follow-ups, parallel runs, troubleshooting (read only when needed) |
| `kimi-subagent/references/kimi-cli.md` | Condensed Kimi Code CLI reference: flags, stream-json format, config, sessions |

The wrapper runs in one of two modes:
- **`--mode read`** (the default) runs Kimi in place with an allowlisted read-only profile. It can't modify files or run commands, but it can browse the web.
- **`--mode write`** creates a fresh detached **git worktree** under `~/.kimi-code/worktrees/` (or `$KIMI_CODE_HOME/worktrees/`). The worktree tracks changes; it is not a sandbox. Your checkout stays untouched until Claude, or you, review the diff and apply it. In a directory that isn't a git repo it refuses unless you pass `--in-place`.

Kimi's headless mode auto-approves every action, so write mode always uses a worktree unless you opt out. Git hooks and config, and linked dependencies, are fingerprinted before and after the run, and changes block landing without `--force`. The wrapper also hides your Claude skills from Kimi by default (`--skills-dir` set to an empty folder). Otherwise Kimi would try to follow them, including this one.

## Does it save Claude tokens?

Not for small tasks: delegation costs slightly more in these measurements because the brief, coordination and review add overhead. On two multi-file features in a ~300-line app, with quality equal in every case (all objective checks passed):

| Task | Claude alone | Claude + Kimi (first draft of the skill) | Claude + Kimi (current) |
|---|---|---|---|
| budgets feature | 43.3k | 54.4k | 43.8k |
| CSV import | 46.9k | 65.4k | 48.4k |

These are Claude tokens only; Kimi's usage goes to your Kimi plan. Every Claude Code session has a fixed base of about 35k tokens, and both current delegated runs cost slightly more than Claude alone. The first draft cost still more because Claude read the whole codebase, then read Kimi's entire diff and re-ran its tests. The skill now tells Claude to write the brief without reading the code, make Kimi bring evidence, and check only the tests and the risky hunks.

Savings are expected only on larger work where Claude alone would spend hundreds of thousands of tokens exploring, editing and re-running tests. Measure that trade-off on a representative workload with `python3 kimi-subagent/evals-live/run_live.py --baseline`, which compares delegated runs against Claude-alone baseline runs. Delegation also keeps large amounts of work out of Claude's context window, and review mode gives you a second model's opinion. The optional usage hook has its own small per-prompt overhead: its low-usage nudge is about 50 tokens on every prompt.

## Requirements

- Kimi Code CLI **2.9+**, logged in:
  ```bash
  curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash   # or: npm i -g @moonshot-ai/kimi-code
  kimi login
  ```
  This is the new TypeScript `kimi-code`. The archived Python `kimi-cli` 1.x has different flags and won't work.
- Python 3.9+ and git.
- Claude Code, or any agent that loads `SKILL.md` skills.

## Install

```bash
git clone https://github.com/still-coding/kimi-subagent-skill.git
cd kimi-subagent-skill
./install.sh            # symlinks the skill into ~/.claude/skills/kimi-subagent
```

Other options:
- `./install.sh --copy` copies the files instead of symlinking (symlinks let `git pull` update the skill).
- `./install.sh --project /path/to/repo` installs into `/path/to/repo/.claude/skills/`, for that project only.
- To install manually, copy or symlink the `kimi-subagent/` folder into `~/.claude/skills/`.

- `./install.sh --usage-hook` also sets up [usage-aware delegation](#usage-aware-delegation).

Restart Claude Code, or start a new session, and check that the skill shows up under `/skills`.

To uninstall: `rm ~/.claude/skills/kimi-subagent`.

## Auto-update

```bash
./install.sh --auto-update --signer <allowed_signers-file>  # pin trusted release signing keys
./install.sh --auto-update --signer '<allowed_signers-line>' # or pin one line directly
./install.sh --auto-update <URL> --signer <file>             # use a specific Git remote
./install.sh --remove-auto-update                            # remove only the SessionStart hook
```

Auto-update clones into `${XDG_DATA_HOME:-~/.local/share}/kimi-subagent-skill`, checks out the newest verified `v*` tag detached, links the skill there, and registers a `SessionStart` hook. It never tracks or installs `main`. If a different skill is already installed, the installer refuses unless you pass `--force`. Removing the hook leaves the clone and skill link in place.

**Trust model:** only annotated tags whose SSH signature passes `git verify-tag` with the pinned signer file are eligible. The tag object's `tag` header must equal its ref name and its target must be a commit, preventing an old signed tag object from being renamed to a newer ref. If the tagged tree contains `kimi-subagent/VERSION`, it must equal the tag version; old tags without that file remain eligible. The updater verifies the tag at `HEAD` the same way to establish the current release, then accepts only a strictly newer semantic version. `--signer` accepts either a file or one line in SSH `allowed_signers` format and stores it at `${XDG_CONFIG_HOME:-~/.config}/kimi-subagent/allowed_signers`, outside the clone so an update cannot replace it. Without `--signer`, the repository's `ALLOWED_SIGNERS` is trusted on first use, printed for confirmation, and pinned there; later runs reuse the pinned file. If neither source contains a key, installation fails rather than trusting an unsigned checkout. Unsigned tags, tags signed by another key, and unverifiable tags are skipped. Installation also fails if no verified `v*` tag exists.

To rotate signing keys, re-run `./install.sh --auto-update --signer <new>` with the new signer file or line; this replaces the pinned keys and selects a verified release. If the newest update tag is signed by an unknown key, the update log says `signed by an untrusted key; re-pin with install.sh --signer`.

At session start, the hook exits immediately when disabled, when no auto-update marker is present, or when the last check was under **6 hours** ago. Otherwise it starts a detached update: it fetches tags and selects the newest verified `v*` tag newer than the current one. Only a clean clone is checked out, at the verified tag's commit; dirty checkouts are left alone. Updates take effect at the next session start. Development checkouts have no marker and are never fetched.

Each update attempt logs to `~/.cache/kimi-subagent/update.log`, including the old and new tag range or any skipped tag. Set `KIMI_SKILL_AUTO_UPDATE=off` to opt out. Checks run at most every 6 hours; to check right away, run `python3 ~/.claude/skills/kimi-subagent/scripts/self_update.py --force`, which prints the result.

## Versions and releases

```bash
python3 ~/.claude/skills/kimi-subagent/scripts/skill_version.py         # kimi-subagent 1.0.2 (auto-update) <path>
python3 ~/.claude/skills/kimi-subagent/scripts/skill_version.py --json  # plus git state and the last update
```

The version lives in `kimi-subagent/VERSION` and follows [Semantic Versioning](https://semver.org/). Changes are listed in [CHANGELOG.md](CHANGELOG.md). In a git checkout, the one-line output also shows `git describe` when it differs from the release, e.g. `v1.0.1-3-gabc1234-dirty` for three commits past the release plus local edits.

To release, add your changes under `## Unreleased` in the changelog, commit, then run:

```bash
./release.sh 1.0.2          # bumps VERSION, dates the changelog, runs tests, commits and creates signed tag v1.0.2
./release.sh 1.0.2 --push   # also pushes main and the tag
```

It refuses to run on a dirty tree, outside `main`, with an empty `Unreleased` section, or for a version that isn't newer than the latest tag. The tag must verify against `ALLOWED_SIGNERS`. A test checks that any release tag at HEAD matches `VERSION`.

## Usage-aware delegation

Optional. With it, Claude suggests Kimi more readily as you get close to your Claude plan limits.

```bash
./install.sh --usage-hook          # add it (backs up ~/.claude/settings.json first)
./install.sh --remove-usage-hook   # remove it
```

Claude Code gives plan usage (5-hour and 7-day `used_percentage`) only to the status line command, not to hooks. So this installs two pieces:
- **A status line** (`usage_statusline.py`) that shows `5h 42% · 7d 18%`, adds `→kimi` when a threshold is crossed, and saves the numbers to `~/.cache/kimi-subagent/usage.json`. If you already have a status line, it is kept, runs with the same input, and is shown first.
- **A `UserPromptSubmit` hook** (`usage_hook.py`) that reads that file. Above the thresholds it adds one sentence to your prompt: usage is high, so offer Kimi for substantial work and recommend it. Below them (or with no usage data) it adds a shorter nudge, about 50 tokens per prompt: offer Kimi only for substantial self-contained work, not for questions or small fixes. Claude still asks before delegating.

Settings (as environment variables, e.g. in the `env` block of `settings.json`):
- `KIMI_USAGE_5H` sets the 5-hour threshold in percent (default 70).
- `KIMI_USAGE_7D` sets the 7-day threshold (default 85).
- `KIMI_OFFER_NUDGE=off` drops the low-usage nudge, so the hook stays silent below the thresholds.
- `KIMI_USAGE_HOOK=off` turns the hook off.

The numbers only exist for Claude.ai subscriptions (Pro, Max, Team, Enterprise), not API keys. They also update only while a session's status line runs, and data more than 6 hours old, or from a window that has already reset, is ignored.

## Using the wrapper directly

```bash
K=~/.claude/skills/kimi-subagent/scripts/kimi_run.py

python3 $K --mode read  --cwd ~/code/app -p "Review src/auth.py for security issues. Cite path:line."
python3 $K --mode write --cwd ~/code/app -m k3.1-pro -e high -f brief.md
python3 $K --session session_<id> -p "Also cover the empty-cart case."   # follow-up, same context and worktree
python3 $K --help

L=~/.claude/skills/kimi-subagent/scripts/kimi_land.py
python3 $L <worktree> --check    # does Kimi's change still apply cleanly?
python3 $L <worktree>            # apply it uncommitted and remove the worktree
```

`kimi_quota.py` does not refresh an expired login token by default: it returns `status: unknown` with reason `token expired`. Pass `--token-refresh` or set `KIMI_QUOTA_TOKEN_REFRESH=1` to opt in. Refresh uses Kimi Code's public OAuth client id and saves the rotated credentials atomically. The older `--no-token-refresh` flag and `KIMI_QUOTA_NO_TOKEN_REFRESH` environment variable remain accepted no-ops.

Example output:

```
status: ok (exit 0) in 23.0s
session: session_61d8…  model: kimi-code/k3  effort: low  mode: write
tokens: in=1809 cached=78598 out=508
tools: Bashx3, Writex2, Readx1
worktree: ~/.kimi-code/worktrees/wd_app_…/kimi-20261207-221846
changes:
   M calc.py
  ?? test_calc.py
logs: ~/.cache/kimi-subagent/runs/20261207-221846-282059  (transcript.jsonl, final.md, result.json)
--- final answer ---
Fixed add() …
```

### Models and effort

Pass `-m <alias>` (the `kimi-code/` prefix is optional) and `-e low|high|max`. Effort is applied through `KIMI_MODEL_THINKING_EFFORT`. The defaults are `k3.1-pro` at `high`; override them with the `KIMI_RUN_MODEL` and `KIMI_RUN_EFFORT` environment variables. The available aliases depend on your Kimi plan; look under `[models.…]` in `~/.kimi-code/config.toml`. Some plans can't use the `*-highspeed` models, and the wrapper reports the provider's error when a model is refused.

### Dependencies and parallel writes

For a new write worktree, `--deps link` (the default) symlinks each existing, gitignored `node_modules`, `.venv` or `venv` found at `--cwd` or the repository root. They remain shared with the checkout, so Kimi is told to treat them as read-only. The runner fingerprints them before and after the run; changes appear in `deps_changed`, and landing then needs `--force` after review. `--deps none` disables linking. The result's `deps_linked` lists the linked relative paths.

`KIMI_RUN_MAX_WRITES` limits concurrent writes across wrapper processes (default 2), including resumed write sessions. A process without a slot polls every 2 seconds and prints one waiting line; waiting counts against `--timeout`, and a wait timeout never starts Kimi. Read runs are not limited. Slots are `flock` files under the log root and release automatically when a process exits.

## Evals

Test cases in the `claude plugin eval` format live in two folders.

`kimi-subagent/evals/` is the default suite. It checks when Claude offers Kimi, and it never runs Kimi:
- `offer-*` and `no-offer-*`: whether Claude offers Kimi unprompted when it should, and stays quiet when it shouldn't. The `*-nudge` variants include the usage hook's low-usage nudge.

```bash
cd kimi-subagent && claude plugin eval . --allow-tools Write,Edit,Bash --scaffold
```

`kimi-subagent/evals-live/` holds cases where Claude actually delegates to Kimi:
- `delegate-bugfix-worktree`: a bug fix in a worktree, with the diff shown before anything lands
- `readonly-security-review`: a second-opinion review where Kimi is technically unable to write
- `followup-same-session`: two turns in one Kimi session
- `budgets-feature` and `csv-import`: multi-file features on a small app, used to compare Claude's token cost when delegating against doing the work itself

**They can't pass under `claude plugin eval` as of Claude Code 2.1.337.** Its sandbox blocks all network, including Kimi's API, and runs with a fresh home directory, so `kimi` has no login. On Linux, Bash in the sandbox also can't write anything unless `TMPDIR` points outside `/tmp`. They're kept for a harness that allows network access:

```bash
cd kimi-subagent && TMPDIR=~/.cache/claude-evals claude plugin eval . --eval-dir evals-live --allow-tools Write,Edit,Bash --scaffold
```

All cases make real, billed calls to Claude, and the live ones to Kimi as well.

### Running the live cases directly

`kimi-subagent/evals-live/run_live.py` is a stdlib-only runner for cases that cannot work in the plugin-eval sandbox. It runs headless `claude -p` as the current user with real network and Kimi login, then uses Claude judges that can inspect and run the final work dir:

```bash
python3 kimi-subagent/evals-live/run_live.py --dry-run                 # scaffold and print commands only
python3 kimi-subagent/evals-live/run_live.py                          # all five cases, one run each
python3 kimi-subagent/evals-live/run_live.py 'delegate-*' --runs 3 --keep
python3 kimi-subagent/evals-live/run_live.py budgets-feature --baseline --runs 3   # compare with Claude alone
python3 kimi-subagent/evals-live/run_live.py --no-judge-tools  # evidence-only judging
```

Before each delegated run the runner checks Kimi's quota (`kimi_quota.py --max-5h 85 --max-7d 95`) and stops if a limit is nearly used, since the skill would then rightly refuse to delegate and every Kimi grader would fail; `--ignore-quota` skips the check.

`--baseline` also runs every selected case without the skill, with `do the task yourself; Kimi is unavailable` appended to the system prompt. It skips the Kimi-specific graders for that arm and prints mean Claude cost (the comparison to trust) and tokens for delegated vs baseline side by side, splitting fresh input, cache reads, cache writes and output; baseline artifacts go in `baseline-run-N` next to `run-N`.

**Live runs make real, billed Claude and Kimi calls and are unsandboxed. The allowed tools are auto-approved in temporary work dirs as the current user.** Judges can use `Read`, `Glob`, `Grep`, and `Bash` unsandboxed, but only in a throwaway copy of the final work dir, with the harness's `.claude` link excluded. `--no-judge-tools` restores evidence-only judging. By default the runner disables the usage nudge with `KIMI_USAGE_HOOK=off`. A live case can set `usage_hook: low`, `high` or `off` in its front matter; for `low` and `high` the runner installs the repo's real `usage_hook.py` in the work dir's project settings with an isolated usage cache (`high` simulates 84% of the 5-hour limit), so the real hook output is tested rather than a pasted copy. Each case loads the repo skill through the work dir's `.claude/skills/kimi-subagent` symlink and project-only settings, so the repo copy takes precedence over an installed user copy. Results record the resolved symlink and whether its path appears in the trace.

The bugfix and feature cases are committed to a new git repo before Claude starts, allowing isolated Kimi worktrees. `followup-same-session` remains non-git as its prompt requires; the runner keeps separate git metadata outside that work dir solely to capture its diff. If a prompt contains a `<user-prompt-submit-hook>` block, its text is removed from the user prompt and passed with `--append-system-prompt`; this approximates one-shot hook injection rather than running a hook on every submitted user turn. By default work dirs are removed; `--keep` preserves them. Traces, compact transcripts, status/diffs, file listings, judge responses, and per-run `results.json` files go under `kimi-subagent/evals-live/results/<timestamp>/` (or `--output-dir`). The command exits 0 only when every grader passes, 1 for failures, and 2 for usage errors; a successful dry run exits 0 without grading.

## License

MIT

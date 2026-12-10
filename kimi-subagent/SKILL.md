---
name: kimi-subagent
description: Delegate tasks to Kimi Code CLI (the local `kimi` executable, Moonshot AI's coding agent) and run it headless as a subagent, for coding, bug fixes, refactors, tests, code review, codebase exploration and research. Use this whenever the user mentions kimi, Kimi Code, K3 or Moonshot, or says "ask kimi", "have kimi do it", "delegate to kimi", "let kimi handle", or "get a second opinion from kimi". Also use it when the user wants a second model's independent review, wants work offloaded to Kimi or another model (not Claude's own subagents), or wants to save Claude tokens on bulk work, even if they don't name kimi. Also consult it when a hook reports that Claude plan usage is high or suggests offering Kimi.
---

# Kimi as a subagent

`kimi -p` runs Kimi Code CLI (v2.9+), a full coding agent with its own Read, Edit, Bash and web tools, headless on a single task. Kimi **starts cold**, with none of your context, so the brief decides the result. The point is that Kimi spends its tokens on the work while you spend yours on a short brief and a focused check.

```bash
S=~/.claude/skills/kimi-subagent/scripts   # adjust if installed elsewhere
python3 "$S/kimi_run.py" --mode read  --cwd <repo> -f brief.md                       # review/explore; Kimi cannot modify anything
python3 "$S/kimi_run.py" --mode write --cwd <repo> -m k3.1-pro -e high -f brief.md   # changes go into a fresh git worktree for review
python3 "$S/kimi_run.py" --session <session_id> -p "Also handle X."                  # follow-up: same context, same worktree
```

The script prints a compact summary: status, error, session id, tokens, tool counts, worktree, changed files, and Kimi's final answer. Logs and write locks go to `${XDG_CACHE_HOME:-~/.cache}/kimi-subagent/runs/…` in private (0700) directories. Most runs finish within a few minutes. **Run the script in the foreground** with the Bash `timeout` set to `600000`, so the summary is simply the command's output. A run expected to take more than 10 minutes must use `run_in_background: true`; wait for its completion notification and do not start a second run while it is active. Never write `sleep`, `until` or `pgrep` loops, or `pkill`. They waste tokens, and `pgrep -f`/`pkill -f` patterns match their own shell. The script's default `--timeout` is 1800 s.

## Spend Claude tokens wisely

Delegating only saves tokens if you don't redo Kimi's work. In testing, a version of this workflow that read the whole codebase first, then read the full diff and re-ran Kimi's smoke tests, cost *more* Claude tokens than doing the task directly. So:
- **Brief from what you already know.** Don't read the codebase to write the brief. Kimi explores it itself, so point it at likely files, or just at the repo. Only look at something yourself if you need it to state the goal correctly.
- **Don't preload.** This file is enough for a normal run. Open `--help`, `references/` or `config.toml` only when something fails.
- **Make Kimi bring evidence.** Ask for the exact test command and its result, the smoke-test commands with their actual output, and its design decisions. Then you verify by checking that evidence, not by repeating the work.
- **Verify cheaply.** Run the test suite once yourself and look at the reported diffstat, or `git diff --stat <base_sha>`. Read only the risky hunks, such as core logic, data formats and security, and not every test or README line. If the user wants to review the change, give them the worktree path or the diff command instead of pasting the whole diff through your own context.
- **For an independent check, let Kimi pay for it.** A second `--mode read` run can review the worktree diff against the brief.

## Writing the brief

Write for a capable contractor who can't ask you anything:
1. **Goal**, and why it matters.
2. **Where to look**: likely paths, commands, and facts you've already established. Point to files rather than pasting them in, and let Kimi explore the rest.
3. **Constraints**: what not to touch, conventions, no new dependencies, and "do not commit" (so you can review first). Always include this standing constraint, word for word: *"Do not change package manifests and lockfiles (`package.json`, `pyproject.toml`, `requirements*.txt`, `Cargo.toml`, `go.mod`…), dependency sources, build/CI configs, and do not add untracked folders, unless the task names them. If installing, building or testing fails, stop and report the blocker with the exact error. Do not work around it."* In past runs Kimi edited packaging files to get around a missing `node_modules`, and none of it was reported. The script prepends a line saying which dependencies are shared with the checkout and monitored for changes, or that none are installed.
4. **Done means**: the tests or commands that must pass. Kimi runs them itself.
5. **Report format**: files changed with a reason for each, the exact verification commands with their output (tests and smoke checks), design decisions, and the assumptions made. Reviews should cite `path:line`.
6. "You're headless: don't ask questions, make reasonable assumptions and list them."

Save the brief at a unique path, e.g. `B=$(mktemp --suffix=.md)`, and never at a shared name like `/tmp/brief.md`, because parallel sessions overwrite each other's briefs.

## When to offer Kimi unprompted

If the user didn't mention Kimi, **offer first; don't delegate on your own.** One line is enough, e.g. *"This is a self-contained feature, so Kimi could build it in a worktree while I review. Delegate it?"* Delegate only if they agree, then follow this file.

Offer when the work is big enough to be worth a brief and can be checked by tests or a diff:
- multi-file features, refactors, migrations, new test suites, bulk or mechanical edits;
- broad exploration or review of a large codebase, a second opinion, or inputs too large for your context.

Don't offer for questions, small fixes (under ~50 lines, one or two files), work that needs back-and-forth with the user, or when the user has said they want you to do it. Offer at most once per task; if they decline, don't ask again for that task.

**Claude usage is high** when a hook adds a note like *"Claude plan usage is high (5-hour limit 81% used…)"*, which comes from the optional usage hook (`install.sh --usage-hook`). Then offer more readily, for medium-sized work as well, and say why: *"Your 5-hour Claude limit is at 81%. Kimi could do this so you don't run out. Delegate?"* Still wait for a yes.

## Check Kimi's limits first

Kimi's plan has its own 5-hour, weekly and monthly limits, and a task that hits one fails partway. Before a **large** delegation (a feature, refactor, broad review), run `python3 "$S/kimi_quota.py" --max-5h 90 --max-7d 95` (cached for 60 s; skip it for small tasks).
- Exit 0 with `status: ok`: go ahead.
- Exit 3: a limit is nearly used. Tell the user which one and when it resets (`resets_in`), then do the work yourself or wait, as they prefer. Don't delegate anyway.
- `status: unknown` with reason `token expired`: run the check once with `--token-refresh`; this renews the login the same way Kimi does. For any other `unknown` (no login, a rejected refresh, endpoint unavailable), the check is experimental, so say nothing and delegate without retrying.

If `kimi_run.py` returns `status: quota_exhausted`, the limit was hit mid-run. Don't retry. Run `python3 "$S/kimi_quota.py" --refresh` for the reset time, then offer to continue yourself or resume with `--session <id>` after the reset. Any partial work is in the worktree.

## Model and effort

Pass `-m <alias>`, from `[models."kimi-code/…"]` in `~/.kimi-code/config.toml`, and `-e low|high|max`.

| Task | Model | Effort |
|---|---|---|
| Lookups, summaries, mechanical edits | `k3` | low |
| Review, exploration, second opinion | `k3.1-pro` | high |
| Features, fixes, tests, refactors (default) | `k3.1-pro` | high |
| Hard bugs, architecture, security | `k3.1-pro` / `kimi-for-coding` | max |
| Inputs over 250k tokens | `kimi-for-coding` (1M context) | high |

Access depends on the user's plan. The `*-highspeed` models are often refused (`provider.auth_error`). If a model is refused, fall back to `k3.1-pro` → `k3` → `kimi-for-coding` and say so. A model or effort the user names takes precedence.

## Safety

`kimi -p` **auto-approves every edit and command**, so isolation comes from the script. A worktree is change tracking, **not a sandbox**: commands can still affect the main checkout, shared Git metadata, credentials, and anything else the user can access.
- `--mode read` (the default) has no shell, no write tools, no subagents and no web access. Pass `--web` to use a second read-only profile with FetchURL/WebSearch and the read-only explore subagent. Put any local command output a no-web run needs into the brief.
- By default the runner sets `KIMI_CODE_TRUST_WORKSPACE=0` and refuses to start if `.kimi-code/` exists in the working directory or repository root, because project config, hooks and MCP can execute commands. After reviewing and trusting them, `--trust-project-config` explicitly opts in. The CLI exposes no separate MCP-config flag; see `references/kimi-cli.md` for the exact guarantee and its limits.
- `--mode write` runs in a fresh git worktree that starts at HEAD. **Uncommitted and untracked changes in the checkout are not in it**: ask whether you may commit them first, or describe them in the brief. Already-installed gitignored dependency dirs are shared with your checkout by symlink; changes are detected and block landing. The runner recursively fingerprints shared dependencies (up to 20 seconds per directory; a partial fingerprint warns and blocks landing), and snapshots Git hooks, local and worktree Git config, and any custom `core.hooksPath` before and after the run. Landing any detected change requires `--force` after review. Outside a git repo the script refuses. Ask the user, then `git init` and make a first commit, or use `--in-place`, which needs explicit consent.
- Claude skills, including this one, are hidden from Kimi by default (`--kimi-skills` turns them back on).

## After Kimi finishes

1. Check `status` and `error`. Errors usually explain themselves: auth, quota (`quota_exhausted`, see above), or a model the plan doesn't include.
2. For writes, run the tests in the worktree, check `git diff --stat <base_sha>`, and read only the hunks that matter (see above). Always also check the packaging and config files (`git diff <base_sha> -- package.json`, lockfiles, `.npmrc`, `*.config.*`, CI files) and `git status --short` for untracked folders, even when you skip the rest; `kimi_land.py` lists them too. If dependencies matter, use the linked dirs and build the way CI does without modifying the shared packages.
3. If Kimi's result needs any change, resume with `--session <id>` and name the problem. Don't edit the worktree yourself (no Edit, Write or `sed`), even for a one-line fix. The work is meant to be Kimi's, and Kimi's report then stays accurate. Edit by hand only if the user asks you to, or if Kimi fails twice on the same point, and then say so.
4. When the user wants the change applied, and only after any review they asked for, run `python3 "$S/kimi_land.py" <worktree>`. It diffs against the run's `base_sha` (so commits inside the worktree are included), applies the change uncommitted, leaves out junk such as `__pycache__`, lists any packaging or config changes first, and removes the worktree. It refuses a missing, dead-running, interrupted or otherwise unfinished status unless you pass `--force`, and also refuses detected Git metadata/hook or shared dependency changes without `--force`; review those changes and tell the user what's missing. A `running` status whose recorded pid or process group is alive refuses even `--force` (and `--discard`) unless you explicitly pass `--force-running`. It refuses to overwrite uncommitted tracked changes to touched files in the main checkout. `--check` tests whether the patch applies cleanly, `--3way` enables Git's three-way fallback after HEAD moves, and `--discard` drops the worktree without applying it.
5. Report what Kimi did, what you verified, and the session id (`kimi -r <id>` opens it).

If the user asks which version of this skill is installed, run `python3 $S/skill_version.py`.

Read `references/workflow.md` for merging a worktree, parallel runs and troubleshooting, and `references/kimi-cli.md` for raw CLI flags, the stream-json format, config and sessions.

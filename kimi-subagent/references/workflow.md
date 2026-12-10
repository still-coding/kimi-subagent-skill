# Workflow details

## Bringing in a worktree's changes
A Kimi worktree lives at `~/.kimi-code/worktrees/wd_<repo>_<hash>/<name>`, as a detached HEAD in the same repository.
- Use `scripts/kimi_land.py <worktree>` for the normal case. It diffs against the run's `base_sha`, so commits inside the worktree are included, applies the change uncommitted to the recorded `repo_root` (or the first `git worktree list --porcelain` entry for older runs), leaves out caches and `node_modules`/`.venv`/`venv` dependency links, removes the worktree, and prints the status and diff stat. It also takes `--check`, `--keep`, `--3way` and `--discard`. A missing or unfinished run status and detected git or dependency changes require `--force` after review; uncommitted tracked changes to touched files in the main checkout always block landing. A live recorded pid/pgid blocks every operation, including `--force` and `--discard`, unless `--force-running` is explicit.
- If HEAD moved after the worktree was created and the patch no longer applies, review it and re-run with `--3way`, or resume the Kimi session and ask it to update the worktree onto the current state of the repo.
- To land it as a commit instead, ask Kimi to commit in the worktree (with `--session`), then run `git -C <repo> cherry-pick <sha>` followed by `kimi_land.py <worktree> --discard`.
- If the user asked to review first, wait for their go-ahead before landing anything.

## Follow-ups
- Run `kimi_run.py --session <id> -p "..."` from any directory. The script switches to the session's recorded cwd, because kimi refuses to resume from a different directory.
- A resumed session keeps its agent profile and its worktree, so `--agent-file`, `--worktree` and `--web` are ignored. The runner derives write safeguards from the stored run status/session metadata; repeating `--mode write` is unnecessary (but still enables safeguards for legacy in-place write sessions without metadata).
- Exit code 4 (`session_locked`) means another process holds the session. Wait for it to finish, or start a new session.

## Parallel runs
- Launch several runs as separate background Bash calls.
- Give each run its own `--worktree NAME` when you want predictable paths; automatic names include the process id and do not collide.
- At most `KIMI_RUN_MAX_WRITES` writes run at once (default 2), across processes. Others wait, with the wait counted against `--timeout`; read runs are unlimited. Resumed worktree and recorded in-place write sessions count too.
- Keep their scopes from overlapping, then merge them one at a time.
- Each run uses the user's Kimi quota, so don't start more runs than the task needs.

## Large briefs
- `-f brief.md` reads the brief from a file.
- Briefs over about 100 KB are saved to the log dir, and Kimi is told to read them from there. Linux limits a single argument to 128 KiB.
- `--add-dir DIR` gives Kimi access to files outside `--cwd`.

## Troubleshooting
- **`kimi: not found`**: install with `curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash`, then run `kimi login`.
- **`provider.auth_error`**: the user needs to run `kimi login`, or their plan doesn't include that model. Check the aliases with `grep -A3 '^\[models' ~/.kimi-code/config.toml`.
- **Retries in the summary**: these are rate limits or 5xx errors, and Kimi retries on its own. If runs keep timing out, make the brief smaller or raise `--timeout`.
- **Wrong or empty answer**: the brief was usually too vague. Resume the session and clarify.
- **Kimi tries to use Claude-only skills or tools**: make sure `--kimi-skills` isn't set.
- **Inspecting a run**: `transcript.jsonl` holds every tool call and result, and `kimi vis <session_id>` opens a trace viewer in the browser.

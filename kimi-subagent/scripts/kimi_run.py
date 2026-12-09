#!/usr/bin/env python3
"""Run Kimi Code CLI (`kimi`) headless as a subagent and return a compact summary.

Wraps `kimi -p ... --output-format stream-json`, saves the raw transcript, and
prints what a calling agent needs: status, final answer, session id (for
follow-ups), model/effort, token usage, tool calls, worktree + changed files.

Stdlib only. Run `kimi_run.py --help` for options.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
READONLY_AGENT = SKILL_DIR / "agents" / "readonly.md"
MAX_INLINE_PROMPT = 100_000  # bytes; Linux caps a single argv string at 128 KiB
DEFAULT_MODEL = "k3.1-pro"
DEFAULT_EFFORT = "high"
DEPENDENCY_DIRS = ("node_modules", ".venv", "venv")


def kimi_home() -> Path:
    return Path(os.environ.get("KIMI_CODE_HOME", Path.home() / ".kimi-code"))


def default_log_root() -> Path:
    base = os.environ.get("KIMI_RUN_LOG_DIR") or os.environ.get("TMPDIR") or "/tmp"
    return Path(base) / "kimi-runs"


def is_git_repo(path: Path) -> bool:
    r = subprocess.run(["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
                       capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() == "true"


def git(path: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True)
    return r.stdout.strip()


def create_worktree(cwd: Path, name: str, base: str | None) -> tuple[Path, Path]:
    repo_root = Path(git(cwd, "rev-parse", "--show-toplevel")).resolve()
    if Path(name).name != name or name in ("", ".", ".."):
        sys.exit("kimi_run: --worktree must be a simple name, not a path")
    digest = hashlib.sha256(str(repo_root).encode()).hexdigest()[:12]
    worktree = kimi_home() / "worktrees" / f"wd_{repo_root.name}_{digest}" / name
    worktree.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(
        ["git", "-C", str(repo_root), "worktree", "add", "--detach", str(worktree), base or "HEAD"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        sys.exit(f"kimi_run: git worktree add failed:\n{r.stderr.strip()}")
    return worktree, worktree / cwd.relative_to(repo_root)


def link_dependencies(cwd: Path, worktree: Path, deps: str) -> list[str]:
    if deps == "none":
        return []
    repo_root = Path(git(cwd, "rev-parse", "--show-toplevel")).resolve()
    candidates = []
    for directory in (cwd, repo_root):
        for name in DEPENDENCY_DIRS:
            source = directory / name
            if source not in candidates:
                candidates.append(source)
    linked = []
    for source in candidates:
        if not source.is_dir():
            continue
        relative = source.relative_to(repo_root)
        ignored = subprocess.run(
            ["git", "-C", str(repo_root), "check-ignore", "-q", "--", relative.as_posix()],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if ignored.returncode != 0:
            continue
        target = worktree / relative
        if target.exists() or target.is_symlink():
            continue
        target.symlink_to(source, target_is_directory=True)
        linked.append(relative.as_posix())
    return linked


def dependency_note(linked: list[str]) -> str:
    if not linked:
        return "Dependencies are not installed in this worktree."
    paths = ", ".join(linked)
    if len(linked) == 1:
        return (f"Dependencies: {paths} is symlinked from the main checkout and shared with it. "
                "Use it, but do not install, update or delete packages in it.")
    return (f"Dependencies: {paths} are symlinked from the main checkout and shared with it. "
            "Use them, but do not install, update or delete packages in them.")


def write_limit() -> int:
    raw = os.environ.get("KIMI_RUN_MAX_WRITES", "2")
    try:
        limit = int(raw)
    except ValueError:
        sys.exit(f"kimi_run: KIMI_RUN_MAX_WRITES must be a positive integer, not {raw!r}")
    if limit < 1:
        sys.exit(f"kimi_run: KIMI_RUN_MAX_WRITES must be a positive integer, not {raw!r}")
    return limit


def acquire_write_slot(limit: int, deadline: float):
    lock_dir = default_log_root() / "write-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    announced = False
    while True:
        for index in range(limit):
            slot = open(lock_dir / f"slot-{index}.lock", "a")
            try:
                fcntl.flock(slot.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                slot.close()
            else:
                return slot
        if not announced:
            print(f"kimi_run: all {limit} write slots are busy; waiting for one (timeout applies)",
                  file=sys.stderr, flush=True)
            announced = True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(2.0, remaining))


def find_session_dir(session_id: str) -> Path | None:
    for p in (kimi_home() / "sessions").glob(f"*/{session_id}"):
        if p.is_dir():
            return p
    return None


def guess_session_dir(cwd: str, since_ms: int) -> Path | None:
    best = None
    for state in (kimi_home() / "sessions").glob("*/session_*/state.json"):
        try:
            st = json.loads(state.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        created = st.get("createdAt", 0)
        if created >= since_ms and st.get("cwd") == cwd:
            if best is None or created > best[0]:
                best = (created, state.parent)
    return best[1] if best else None


def read_session_wire(session_dir: Path, since_ms: int) -> dict:
    """Sum token usage and pick up the turn error, for events after since_ms."""
    usage = Counter()
    error = None
    reason = None
    for wire in session_dir.glob("agents/*/wire.jsonl"):
        is_main = wire.parent.name == "main"
        try:
            lines = wire.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("time", 0) < since_ms:
                continue  # earlier turns of a resumed session
            t = ev.get("type")
            if t == "usage.record":
                for k, v in (ev.get("usage") or {}).items():
                    if isinstance(v, (int, float)):
                        usage[k] += v
            elif t == "turn.ended" and is_main:
                reason = ev.get("reason")
                if ev.get("error"):
                    error = ev["error"]
    return {"usage": dict(usage), "turn_reason": reason, "turn_error": error}


def build_prompt(args, log_dir: Path) -> tuple[str, list[str]]:
    if args.prompt_file:
        text = Path(args.prompt_file).read_text()
    elif args.prompt == "-":
        text = sys.stdin.read()
    else:
        text = args.prompt
    if not text or not text.strip():
        sys.exit("kimi_run: empty prompt")
    extra_dirs: list[str] = []
    if len(text.encode()) > MAX_INLINE_PROMPT:
        brief = log_dir / "brief.md"
        brief.write_text(text)
        extra_dirs.append(str(log_dir))
        text = (f"Your full task brief is in the file {brief} ({len(text)} chars). "
                "Read all of it first, then do exactly what it says.")
    return text, extra_dirs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--prompt", "-p", help="Task brief text ('-' reads stdin)")
    src.add_argument("--prompt-file", "-f", help="Read the task brief from this file")
    ap.add_argument("--mode", choices=["read", "write"], default="read",
                    help="read: in place, read-only agent (no Write/Edit/Bash). "
                         "write: full tools, isolated git worktree (default: read)")
    ap.add_argument("--in-place", action="store_true",
                    help="write mode without a worktree: edit the cwd directly (needs user consent)")
    ap.add_argument("--worktree", metavar="NAME", help="worktree name for write mode (default: auto)")
    ap.add_argument("--worktree-base", metavar="REF", help="git ref the worktree starts from (default: HEAD)")
    ap.add_argument("--deps", choices=["link", "none"], default="link",
                    help="link gitignored node_modules/.venv/venv directories into the worktree (default: link)")
    ap.add_argument("--model", "-m", default=os.environ.get("KIMI_RUN_MODEL", DEFAULT_MODEL),
                    help=f"model alias; bare names get 'kimi-code/' prefixed (default: {DEFAULT_MODEL})")
    ap.add_argument("--effort", "-e", choices=["low", "high", "max"],
                    default=os.environ.get("KIMI_RUN_EFFORT", DEFAULT_EFFORT),
                    help=f"thinking effort (default: {DEFAULT_EFFORT})")
    ap.add_argument("--cwd", "-C", default=".", help="directory kimi works in (default: current)")
    ap.add_argument("--session", "-S", help="resume this session id for a follow-up turn")
    ap.add_argument("--add-dir", action="append", default=[], help="extra workspace dir (repeatable)")
    ap.add_argument("--agent-file", help="custom kimi agent profile (overrides the read-mode default)")
    ap.add_argument("--kimi-skills", action="store_true",
                    help="let kimi auto-load user/project skills (off by default: Claude's skills confuse it)")
    ap.add_argument("--timeout", type=int, default=1800,
                    help="seconds allowed for write-slot wait plus kimi execution (default 1800)")
    ap.add_argument("--log-dir", help="where to save transcript + result.json (default: $TMPDIR/kimi-runs/<ts>)")
    ap.add_argument("--max-answer-chars", type=int, default=6000,
                    help="truncate the printed final answer (full text is always saved)")
    ap.add_argument("--json", action="store_true", help="print result.json instead of the text summary")
    args = ap.parse_args()

    kimi = shutil.which("kimi")
    if not kimi:
        sys.exit("kimi_run: `kimi` not found on PATH. Install Kimi Code CLI and run `kimi login`.")

    cwd = Path(args.cwd).expanduser().resolve()
    if not cwd.is_dir():
        sys.exit(f"kimi_run: --cwd {cwd} is not a directory")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    log_dir = Path(args.log_dir) if args.log_dir else default_log_root() / f"{stamp}-{os.getpid()}"
    log_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    deadline = t0 + args.timeout

    model = args.model if "/" in args.model else f"kimi-code/{args.model}"
    prompt, extra_dirs = build_prompt(args, log_dir)

    cmd = [kimi, "-p", prompt, "--output-format", "stream-json", "-m", model]
    notes: list[str] = []

    if not args.kimi_skills:
        empty = log_dir / "no-skills"
        empty.mkdir(exist_ok=True)
        cmd += ["--skills-dir", str(empty)]

    use_worktree = False
    worktree = None
    worktree_name = None
    deps_linked: list[str] = []
    if args.session:
        cmd += ["-S", args.session]  # resumed sessions keep their own cwd / worktree and agent
        # kimi refuses to resume from an unrelated directory, so run from the session's recorded cwd.
        s0 = find_session_dir(args.session)
        if s0 is None:
            sys.exit(f"kimi_run: session {args.session} not found under {kimi_home() / 'sessions'}")
        try:
            scwd = json.loads((s0 / "state.json").read_text()).get("cwd")
        except (OSError, json.JSONDecodeError):
            scwd = None
        if scwd and Path(scwd).is_dir():
            cwd = Path(scwd).resolve()
        if args.agent_file or args.worktree or args.worktree_base:
            notes.append("--agent-file/--worktree/--worktree-base ignored when resuming a session")
    else:
        agent_file = args.agent_file or (str(READONLY_AGENT) if args.mode == "read" else None)
        if agent_file:
            cmd += ["--agent-file", agent_file]
        if args.mode == "write" and not args.in_place:
            if not is_git_repo(cwd):
                sys.exit(f"kimi_run: {cwd} is not a git repo, so write mode cannot isolate kimi in a "
                         "worktree. Ask the user, then re-run with --in-place (or `git init` + commit first).")
            use_worktree = True
            worktree_name = args.worktree or f"kimi-{stamp}-{os.getpid()}"
            if git(cwd, "status", "--porcelain", "--untracked-files=no"):
                notes.append("main checkout has uncommitted changes to tracked files; the worktree starts "
                             f"from {args.worktree_base or 'HEAD'} and does NOT include them")

    for d in [*args.add_dir, *extra_dirs]:
        cmd += ["--add-dir", d]

    env = dict(os.environ, KIMI_MODEL_THINKING_EFFORT=args.effort)
    transcript = log_dir / "transcript.jsonl"
    stderr_path = log_dir / "stderr.txt"

    limited_write = args.mode == "write" or bool(args.session and "/worktrees/" in str(cwd))
    slot = None
    limit = None
    waiting_timed_out = False
    if limited_write:
        limit = write_limit()
        slot = acquire_write_slot(limit, deadline)
        waiting_timed_out = slot is None

    proc = None
    timed_out = False
    started_ms = int(time.time() * 1000)
    run_cwd = cwd
    try:
        if not waiting_timed_out:
            if use_worktree:
                wt, run_cwd = create_worktree(cwd, worktree_name, args.worktree_base)
                worktree = str(wt)
                deps_linked = link_dependencies(cwd, wt, args.deps)
                cmd[2] = dependency_note(deps_linked) + "\n" + prompt
            (log_dir / "command.txt").write_text(
                " ".join(json.dumps(c) if " " in c else c for c in cmd) + "\n")
            started_ms = int(time.time() * 1000)
            with open(transcript, "w") as out, open(stderr_path, "w") as err:
                proc = subprocess.Popen(cmd, cwd=run_cwd, env=env, stdout=out, stderr=err,
                                        stdin=subprocess.DEVNULL, start_new_session=True)
                try:
                    proc.wait(timeout=max(0.001, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    os.killpg(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
        else:
            transcript.touch()
            stderr_path.touch()
    finally:
        if slot is not None:
            slot.close()
    duration = round(time.monotonic() - t0, 1)

    # ---- parse stream-json transcript
    final_answer = None
    session_id = args.session
    tools = Counter()
    retries = []
    tool_errors = 0
    for line in transcript.read_text(errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        role = ev.get("role")
        if role == "assistant":
            for tc in ev.get("tool_calls") or []:
                tools[(tc.get("function") or {}).get("name", "?")] += 1
            if ev.get("content") and not ev.get("tool_calls"):
                final_answer = ev["content"]
            elif ev.get("content") and final_answer is None:
                final_answer = ev["content"]
        elif role == "tool":
            c = str(ev.get("content", ""))
            if c.startswith(("Error", "error:")) or "denied" in c[:200].lower():
                tool_errors += 1
        elif ev.get("type") == "session.resume_hint":
            session_id = ev.get("session_id") or session_id
        elif ev.get("type") == "turn.step.retrying":
            retries.append({k: ev.get(k) for k in ("error_name", "error_message", "status_code")})

    stderr_text = stderr_path.read_text(errors="replace")

    wire = {}
    sdir = find_session_dir(session_id) if session_id else None
    if sdir is None:
        # Failed runs print no resume hint; find the session this run created by cwd + time.
        sdir = guess_session_dir(str(run_cwd), started_ms - 2000)
        if sdir is not None:
            session_id = session_id or sdir.name
    if sdir:
        wire = read_session_wire(sdir, started_ms - 1000)

    if args.session and worktree is None and "/worktrees/" in str(cwd):
        worktree = str(cwd)  # resumed a session that lives in a kimi worktree

    changes = None
    target = Path(worktree) if worktree else (cwd if args.mode == "write" or args.session else None)
    if target and target.is_dir() and is_git_repo(target):
        changes = {
            # limit to the directory kimi worked in (it may be a subfolder of a bigger repo)
            # Linked dependency dirs show up as untracked symlinks; they aren't Kimi's changes.
            "status": git(target, "status", "--short", "--untracked-files=all", "--", ".",
                          *[f":(top,exclude){d}" for d in deps_linked]),
            "diffstat": git(target, "diff", "--stat", "HEAD", "--", "."),
        }

    exit_code = proc.returncode if proc is not None else None
    if timed_out or waiting_timed_out:
        status = "timeout"
    elif exit_code == 0:
        status = "ok"
    elif exit_code == 4:
        status = "session_locked"
    else:
        status = "error"

    error_msg = None
    if waiting_timed_out:
        error_msg = (f"timed out after {args.timeout}s waiting for one of {limit} write slots "
                     "(KIMI_RUN_MAX_WRITES); kimi was not started")
    elif wire.get("turn_error"):
        e = wire["turn_error"]
        error_msg = f"{e.get('code', '')}: {e.get('message', '')}".strip(": ")
        if "QuotaExhausted" in str(e.get("name", "")):
            status = "quota_exhausted"  # plan limit hit: retrying now cannot work
            error_msg += " (check reset time: python3 scripts/kimi_quota.py --refresh)"
    elif status != "ok":
        tail = [l for l in stderr_text.splitlines() if l.strip()][-3:]
        error_msg = " | ".join(tail) or f"exit code {exit_code}"

    if final_answer is not None:
        (log_dir / "final.md").write_text(final_answer)

    result = {
        "status": status,
        "exit_code": exit_code,
        "error": error_msg,
        "session_id": session_id,
        "model": model,
        "effort": args.effort,
        "mode": "resume" if args.session else ("write-in-place" if args.in_place and args.mode == "write" else args.mode),
        "cwd": str(cwd),
        "worktree": worktree,
        "deps_linked": deps_linked,
        "duration_s": duration,
        "usage": wire.get("usage"),
        "tool_calls": dict(tools),
        "tool_errors": tool_errors,
        "retries": retries,
        "changes": changes,
        "notes": notes,
        "final_answer": final_answer,
        "log_dir": str(log_dir),
    }
    (log_dir / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    if worktree:
        # Lets kimi_land.py refuse a run that died (quota, error, timeout). Lives in the worktree's private
        # git dir, so it is never part of the diff. A resumed run overwrites it.
        try:
            gd = Path(git(Path(worktree), "rev-parse", "--absolute-git-dir").strip())
            (gd / "kimi-run-status.json").write_text(json.dumps(
                {"status": status, "error": error_msg, "session_id": session_id}))
        except Exception:
            pass

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if status == "ok" else 1

    p = print
    p(f"status: {status} (exit {exit_code if exit_code is not None else 'not started'}) in {duration}s")
    if error_msg:
        p(f"error: {error_msg}")
    p(f"session: {session_id}  model: {model}  effort: {args.effort}  mode: {result['mode']}")
    u = result["usage"] or {}
    if u:
        p("tokens: in={} cached={} out={}".format(u.get("inputOther", 0), u.get("inputCacheRead", 0), u.get("output", 0)))
    if tools:
        p("tools: " + ", ".join(f"{k}x{v}" for k, v in tools.most_common()) + (f"  (errors: {tool_errors})" if tool_errors else ""))
    if retries:
        p(f"retries: {len(retries)} (last: {retries[-1].get('error_message')})")
    if worktree:
        p(f"worktree: {worktree}")
        p(f"  land it:  python3 {Path(__file__).with_name('kimi_land.py')} {worktree}   (--discard to drop)")
    if changes is not None:
        p("changes:\n  " + (changes["status"].replace("\n", "\n  ") if changes["status"] else "(none)"))
    for n in notes:
        p(f"note: {n}")
    p(f"logs: {log_dir}  (transcript.jsonl, final.md, result.json)")
    p("--- final answer ---")
    if final_answer is None:
        p("(no final answer)")
    elif len(final_answer) > args.max_answer_chars:
        p(final_answer[: args.max_answer_chars])
        p(f"... [truncated, {len(final_answer)} chars total; full text in {log_dir / 'final.md'}]")
    else:
        p(final_answer)
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())

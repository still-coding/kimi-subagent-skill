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
READONLY_WEB_AGENT = SKILL_DIR / "agents" / "readonly-web.md"
MAX_INLINE_PROMPT = 100_000  # bytes; Linux caps a single argv string at 128 KiB
DEFAULT_MODEL = "k3.1-pro"
DEFAULT_EFFORT = "high"
DEPENDENCY_DIRS = ("node_modules", ".venv", "venv")
DEPENDENCY_FINGERPRINT_LIMIT = 20


def kimi_home() -> Path:
    return Path(os.environ.get("KIMI_CODE_HOME", Path.home() / ".kimi-code"))


def default_log_root() -> Path:
    override = os.environ.get("KIMI_RUN_LOG_DIR")
    if override:
        return Path(override) / "kimi-runs"
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache / "kimi-subagent" / "runs"


def private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)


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


def common_git_dir(path: Path) -> Path:
    common = Path(git(path, "rev-parse", "--git-common-dir"))
    return common.resolve() if common.is_absolute() else (path / common).resolve()


def private_git_dir(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--absolute-git-dir"))


def write_run_status(worktree: Path, **fields) -> None:
    path = private_git_dir(worktree) / "kimi-run-status.json"
    try:
        current = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        current = {}
    current.update(fields)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(current, indent=2, ensure_ascii=False))
    temporary.replace(path)


def hooks_snapshot(hook_dir: Path) -> list[dict]:
    hooks = []
    try:
        entries = sorted(hook_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        entries = []
    for entry in entries:
        try:
            st = entry.lstat()
            if entry.is_symlink():
                content = os.readlink(entry).encode()
            elif entry.is_file():
                content = entry.read_bytes()
            else:
                content = None
            hooks.append({
                "name": entry.name,
                "size": st.st_size,
                "mtime": st.st_mtime_ns,
                "sha256": hashlib.sha256(content).hexdigest() if content is not None else None,
            })
        except OSError as exc:
            hooks.append({"name": entry.name, "error": str(exc)})
    return hooks


def git_safety_snapshot(common: Path, cwd: Path) -> dict:
    config = subprocess.run(
        ["git", "-C", str(cwd), "config", "--local", "--list"],
        capture_output=True, text=True,
    )
    config_worktree = subprocess.run(
        ["git", "-C", str(cwd), "config", "--worktree", "--list"],
        capture_output=True, text=True,
    )
    configured_path = subprocess.run(
        ["git", "-C", str(cwd), "config", "--get", "core.hooksPath"],
        capture_output=True, text=True,
    )
    core_hooks = None
    core_hooks_path = None
    if configured_path.returncode == 0:
        resolved = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-path", "hooks"],
            capture_output=True, text=True,
        )
        core_hooks_path = resolved.stdout.strip()
        core_hooks = hooks_snapshot(Path(core_hooks_path)) if core_hooks_path else []
    return {
        "hooks": hooks_snapshot(common / "hooks"),
        "config": config.stdout,
        "config_returncode": config.returncode,
        "config_stderr": config.stderr,
        "config_worktree": config_worktree.stdout,
        "config_worktree_returncode": config_worktree.returncode,
        "config_worktree_stderr": config_worktree.stderr,
        "core_hooks_path": core_hooks_path,
        "core_hooks": core_hooks,
    }


def snapshot_change(before: dict, after: dict) -> dict | None:
    return None if before == after else {"before": before, "after": after}


def dependency_fingerprint(path: Path, time_limit: float = DEPENDENCY_FINGERPRINT_LIMIT) -> dict:
    deadline = time.monotonic() + time_limit
    digest = hashlib.sha256()
    stack = [Path()]

    def add(record) -> None:
        digest.update(json.dumps(record, ensure_ascii=False).encode())
        digest.update(b"\0")

    while stack:
        if time.monotonic() >= deadline:
            print(f"kimi_run: warning: fingerprinting {path} exceeded {time_limit:g}s; "
                  "recording deps_fingerprint as partial", file=sys.stderr, flush=True)
            return {"deps_fingerprint": "partial"}
        relative = stack.pop()
        try:
            with os.scandir(path / relative) as scan:
                entries = sorted(scan, key=lambda entry: entry.name)
        except OSError as exc:
            add([relative.as_posix(), "error", str(exc)])
            continue
        for entry in entries:
            if time.monotonic() >= deadline:
                print(f"kimi_run: warning: fingerprinting {path} exceeded {time_limit:g}s; "
                      "recording deps_fingerprint as partial", file=sys.stderr, flush=True)
                return {"deps_fingerprint": "partial"}
            entry_relative = relative / entry.name
            try:
                st = entry.stat(follow_symlinks=False)
                add([entry_relative.as_posix(), st.st_size, st.st_mtime_ns])
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry_relative)
            except OSError as exc:
                add([entry_relative.as_posix(), "error", str(exc)])
    return {"deps_fingerprint": digest.hexdigest()}


def dependency_change(before: dict, after: dict) -> dict:
    changes = {}
    for name in before.keys() | after.keys():
        old = before.get(name)
        new = after.get(name)
        partial = any(isinstance(value, dict) and value.get("deps_fingerprint") == "partial"
                      for value in (old, new))
        if old != new or partial:
            changes[name] = {"before": old, "after": new}
    return changes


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
        return (f"Dependencies: {paths} is symlinked from the main checkout and shared with your checkout; "
                "changes are detected and block landing. Use it, but do not install, update or delete packages in it.")
    return (f"Dependencies: {paths} are symlinked from the main checkout and shared with your checkout; "
            "changes are detected and block landing. Use them, but do not install, update or delete packages in them.")


def is_quota_error(error: dict) -> bool:
    values = {key: str(error.get(key, "")).lower() for key in ("name", "code", "message")}
    if any("quotaexhausted" in value or "quota" in value for value in values.values()):
        return True
    status = error.get("status_code", error.get("status", error.get("code")))
    try:
        rate_limited = int(status) == 429
    except (TypeError, ValueError):
        rate_limited = False
    wording = values["message"]
    return rate_limited and any(text in wording for text in
                                ("usage limit", "plan limit", "insufficient credits"))


def write_session_mode(session_dir: Path, mode: str) -> None:
    path = session_dir / "state.json"
    try:
        state = json.loads(path.read_text())
        state["kimi_run_mode"] = mode
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=2, ensure_ascii=False))
        temporary.replace(path)
    except (OSError, json.JSONDecodeError, TypeError):
        pass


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
    private_dir(default_log_root())
    lock_dir = default_log_root() / "write-locks"
    private_dir(lock_dir)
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


def session_dirs_for_cwd(cwd: str) -> set[Path]:
    sessions = set()
    for state in (kimi_home() / "sessions").glob("*/session_*/state.json"):
        try:
            st = json.loads(state.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if st.get("cwd") == cwd:
            sessions.add(state.parent.resolve())
    return sessions


def guess_session_dir(cwd: str, existing: set[Path]) -> Path | None:
    created = session_dirs_for_cwd(cwd) - existing
    if len(created) > 1:
        names = ", ".join(sorted(path.name for path in created))
        raise RuntimeError(f"ambiguous new Kimi sessions for {cwd}: {names}")
    return next(iter(created)) if created else None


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
    ap.add_argument("--version", action="version",
                    version="kimi-subagent " + ((Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()
                                                if (Path(__file__).resolve().parents[1] / "VERSION").is_file() else "unknown"))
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
    ap.add_argument("--web", action="store_true",
                    help="allow FetchURL/WebSearch in read mode using the readonly-web profile")
    ap.add_argument("--trust-project-config", action="store_true",
                    help="allow project .kimi-code config, hooks and MCP (unsafe for untrusted repos)")
    ap.add_argument("--kimi-skills", action="store_true",
                    help="let kimi auto-load user/project skills (off by default: Claude's skills confuse it)")
    ap.add_argument("--timeout", type=int, default=1800,
                    help="seconds allowed for write-slot wait plus kimi execution (default 1800)")
    ap.add_argument("--log-dir", help="where to save transcript + result.json (default: $XDG_CACHE_HOME/kimi-subagent/runs/<ts>)")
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
    if args.log_dir:
        log_dir = Path(args.log_dir)
    else:
        private_dir(default_log_root())
        log_dir = default_log_root() / f"{stamp}-{os.getpid()}"
    private_dir(log_dir)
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

    if args.web and args.mode != "read":
        ap.error("--web is only available in read mode")

    use_worktree = False
    worktree = None
    worktree_name = None
    base_sha = None
    deps_linked: list[str] = []
    old_status = {}
    session_state = {}
    if args.session:
        cmd += ["-S", args.session]  # resumed sessions keep their own cwd / worktree and agent
        # kimi refuses to resume from an unrelated directory, so run from the session's recorded cwd.
        s0 = find_session_dir(args.session)
        if s0 is None:
            sys.exit(f"kimi_run: session {args.session} not found under {kimi_home() / 'sessions'}")
        try:
            session_state = json.loads((s0 / "state.json").read_text())
        except (OSError, json.JSONDecodeError):
            session_state = {}
        if not isinstance(session_state, dict):
            session_state = {}
        scwd = session_state.get("cwd")
        if scwd and Path(scwd).is_dir():
            cwd = Path(scwd).resolve()
        if is_git_repo(cwd):
            try:
                old_status = json.loads((private_git_dir(cwd) / "kimi-run-status.json").read_text())
            except (OSError, json.JSONDecodeError):
                old_status = {}
        if not isinstance(old_status, dict):
            old_status = {}
        if args.agent_file or args.worktree or args.worktree_base or args.web:
            notes.append("--agent-file/--worktree/--worktree-base/--web ignored when resuming a session")
    else:
        agent_file = args.agent_file or (str(READONLY_WEB_AGENT if args.web else READONLY_AGENT)
                                         if args.mode == "read" else None)
        if agent_file:
            cmd += ["--agent-file", agent_file]
        if args.mode == "write" and not args.in_place:
            if not is_git_repo(cwd):
                sys.exit(f"kimi_run: {cwd} is not a git repo, so write mode cannot isolate kimi in a "
                         "worktree. Ask the user, then re-run with --in-place (or `git init` and make a first commit).")
            use_worktree = True
            worktree_name = args.worktree or f"kimi-{stamp}-{os.getpid()}"
            if git(cwd, "status", "--porcelain", "--untracked-files=all"):
                notes.append("main checkout has uncommitted or untracked changes; the worktree starts "
                             f"from {args.worktree_base or 'HEAD'} and does NOT include them")

    project_dirs = [cwd / ".kimi-code"]
    if is_git_repo(cwd):
        repo_config = Path(git(cwd, "rev-parse", "--show-toplevel")).resolve() / ".kimi-code"
        if repo_config not in project_dirs:
            project_dirs.append(repo_config)
    present_project_dirs = [path for path in project_dirs if path.is_dir()]
    if present_project_dirs and not args.trust_project_config:
        paths = ", ".join(str(path) for path in present_project_dirs)
        sys.exit(f"kimi_run: refusing project Kimi config: {paths}. Project config, hooks or MCP may execute "
                 "commands. Review them, then re-run with --trust-project-config if you trust this repository.")

    env = dict(os.environ, KIMI_MODEL_THINKING_EFFORT=args.effort)
    env["KIMI_CODE_TRUST_WORKSPACE"] = "1" if args.trust_project_config else "0"

    main_repo_root = None
    if args.session:
        if old_status.get("repo_root"):
            main_repo_root = Path(old_status["repo_root"])
    elif is_git_repo(cwd):
        main_repo_root = Path(git(cwd, "rev-parse", "--show-toplevel")).resolve()

    if not args.session:
        run_mode = "write-in-place" if args.mode == "write" and args.in_place else args.mode
    elif "/worktrees/" in str(cwd) or old_status.get("mode") == "write":
        run_mode = "write"
    elif (session_state.get("kimi_run_mode") == "write-in-place" or
          (old_status.get("mode") == "write-in-place" and old_status.get("session_id") == args.session) or
          args.mode == "write"):
        run_mode = "write-in-place"
    else:
        run_mode = "read"
    limited_write = run_mode in ("write", "write-in-place")
    if args.session and run_mode == "write" and is_git_repo(cwd):
        worktree = git(cwd, "rev-parse", "--show-toplevel")

    for d in [*args.add_dir, *extra_dirs]:
        cmd += ["--add-dir", d]

    transcript = log_dir / "transcript.jsonl"
    stderr_path = log_dir / "stderr.txt"

    slot = None
    limit = None
    waiting_timed_out = False
    if limited_write:
        limit = write_limit()
        slot = acquire_write_slot(limit, deadline)
        waiting_timed_out = slot is None

    proc = None
    timed_out = False
    interrupted_by = None
    started_ms = int(time.time() * 1000)
    run_cwd = cwd
    safety_target = None
    status_target = None
    deps_root = main_repo_root
    git_before = None
    deps_before = {}
    git_changes = None
    deps_changed = {}
    existing_sessions = set()
    previous_handlers = {}

    def handle_interrupt(signum, _frame):
        nonlocal interrupted_by
        interrupted_by = signum
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    try:
        if not waiting_timed_out:
            if use_worktree:
                wt, run_cwd = create_worktree(cwd, worktree_name, args.worktree_base)
                worktree = str(wt)
                deps_linked = link_dependencies(cwd, wt, args.deps)
                cmd[2] = dependency_note(deps_linked) + "\n" + prompt
            if worktree:
                wt = Path(worktree)
                if not args.session:
                    try:
                        old_status = json.loads((private_git_dir(wt) / "kimi-run-status.json").read_text())
                    except (OSError, json.JSONDecodeError):
                        old_status = {}
                    if not isinstance(old_status, dict):
                        old_status = {}
                base_sha = old_status.get("base_sha") or git(wt, "rev-parse", "HEAD")
                status_fields = dict(status="running", pid=os.getpid(), pgid=os.getpgid(0),
                                     base_sha=base_sha, git_changes=None, deps_changed={},
                                     mode=run_mode, session_id=args.session)
                if main_repo_root is not None:
                    status_fields["repo_root"] = str(main_repo_root)
                write_run_status(wt, **status_fields)
                safety_target = wt
                status_target = wt
            elif run_mode == "write-in-place" and is_git_repo(cwd):
                safety_target = cwd
                status_target = cwd
                base_sha = (old_status.get("base_sha") if args.session else None) or git(cwd, "rev-parse", "HEAD")
                if main_repo_root is None:
                    main_repo_root = Path(git(cwd, "rev-parse", "--show-toplevel")).resolve()
                write_run_status(cwd, status="running", pid=os.getpid(), pgid=os.getpgid(0),
                                 base_sha=base_sha, git_changes=None, deps_changed={}, mode=run_mode,
                                 session_id=args.session, repo_root=str(main_repo_root))
            if safety_target is not None:
                git_before = git_safety_snapshot(common_git_dir(safety_target), safety_target)
            if deps_linked:
                deps_before = {name: dependency_fingerprint(deps_root / name) for name in deps_linked}
            (log_dir / "command.txt").write_text(
                " ".join(json.dumps(c) if " " in c else c for c in cmd) + "\n")
            existing_sessions = session_dirs_for_cwd(str(run_cwd))
            started_ms = int(time.time() * 1000)
            for sig in (signal.SIGTERM, signal.SIGINT):
                previous_handlers[sig] = signal.signal(sig, handle_interrupt)
            with open(transcript, "w") as out, open(stderr_path, "w") as err:
                proc = subprocess.Popen(cmd, cwd=run_cwd, env=env, stdout=out, stderr=err,
                                        stdin=subprocess.DEVNULL, start_new_session=True)
                if status_target is not None:
                    write_run_status(status_target, pid=proc.pid, pgid=proc.pid)
                if interrupted_by is not None:
                    os.killpg(proc.pid, signal.SIGTERM)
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
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)
        if slot is not None:
            slot.close()
    duration = round(time.monotonic() - t0, 1)
    if safety_target is not None and git_before is not None:
        git_after = git_safety_snapshot(common_git_dir(safety_target), safety_target)
        git_changes = snapshot_change(git_before, git_after)
    if deps_before:
        deps_after = {name: dependency_fingerprint(deps_root / name) for name in deps_linked}
        deps_changed = dependency_change(deps_before, deps_after)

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
    session_error = None
    sdir = find_session_dir(session_id) if session_id else None
    if sdir is None and proc is not None:
        try:
            sdir = guess_session_dir(str(run_cwd), existing_sessions)
        except RuntimeError as exc:
            session_error = str(exc)
        if sdir is not None:
            session_id = session_id or sdir.name
    if sdir:
        wire = read_session_wire(sdir, started_ms - 1000)
        if run_mode == "write-in-place":
            write_session_mode(sdir, run_mode)

    changes = None
    target = Path(worktree) if worktree else (cwd if args.mode == "write" or args.session else None)
    if target and target.is_dir() and is_git_repo(target):
        changes = {
            # limit to the directory kimi worked in (it may be a subfolder of a bigger repo)
            # Linked dependency dirs show up as untracked symlinks; they aren't Kimi's changes.
            "status": git(target, "status", "--short", "--untracked-files=all", "--", ".",
                          *[f":(top,exclude){d}" for d in deps_linked]),
            "diffstat": git(target, "diff", "--stat", base_sha or "HEAD", "--", "."),
        }

    exit_code = proc.returncode if proc is not None else None
    if interrupted_by is not None:
        status = "interrupted"
    elif timed_out or waiting_timed_out:
        status = "timeout"
    elif session_error:
        status = "error"
    elif exit_code == 0:
        status = "ok"
    elif exit_code == 4:
        status = "session_locked"
    else:
        status = "error"

    error_msg = None
    if interrupted_by is not None:
        error_msg = f"interrupted by {signal.Signals(interrupted_by).name}"
    elif waiting_timed_out:
        error_msg = (f"timed out after {args.timeout}s waiting for one of {limit} write slots "
                     "(KIMI_RUN_MAX_WRITES); kimi was not started")
    elif session_error:
        error_msg = session_error
    elif wire.get("turn_error"):
        e = wire["turn_error"]
        error_msg = f"{e.get('code', '')}: {e.get('message', '')}".strip(": ")
        if is_quota_error(e):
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
        "base_sha": base_sha,
        "deps_linked": deps_linked,
        "git_changes": git_changes,
        "deps_changed": deps_changed,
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
    if status_target is not None:
        # Lives in the private git dir, so it is never part of the diff. A resumed run overwrites it.
        try:
            write_run_status(status_target, status=status, error=error_msg, session_id=session_id,
                             base_sha=base_sha, git_changes=git_changes, deps_changed=deps_changed,
                             mode=run_mode)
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
    if git_changes:
        p("git metadata changes:\n" + json.dumps(git_changes, indent=2, ensure_ascii=False))
    if deps_changed:
        p("shared dependency changes:\n" + json.dumps(deps_changed, indent=2, ensure_ascii=False))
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

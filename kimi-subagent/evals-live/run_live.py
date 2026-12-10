#!/usr/bin/env python3
"""Run the live delegation evals outside Claude's plugin-eval sandbox."""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

CASES_DIR = Path(__file__).resolve().parent
SKILL_DIR = Path(__file__).resolve().parents[1]
DEFAULT_RESULTS_DIR = CASES_DIR / "results"
NON_GIT_CASES = {"followup-same-session"}
JUDGE_TIMEOUT_SECONDS = 300
BASELINE_SYSTEM_NOTE = "do the task yourself; Kimi is unavailable"
USAGE_HOOK_SCRIPT = SKILL_DIR / "scripts" / "usage_hook.py"
USAGE_HOOK_MODES = {"low", "high", "off"}
HOOK_RE = re.compile(
    r"<user-prompt-submit-hook>\s*(.*?)\s*</user-prompt-submit-hook>",
    re.DOTALL,
)


@dataclass
class Case:
    name: str
    path: Path
    scaffold_script: Path
    expected_outcome: str
    prompt: str
    hook: Optional[str]
    usage_hook: str
    max_turns: int
    timeout_seconds: int
    allowed_tools: List[str]
    graders: List[Path]


def parse_front_matter(text: str) -> Tuple[Dict[str, Any], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError("prompt must start with a YAML front-matter delimiter")
    end = next(
        (index for index in range(1, len(lines)) if lines[index].strip() == "---"),
        None,
    )
    if end is None:
        raise ValueError("prompt has no closing YAML front-matter delimiter")

    metadata: Dict[str, Any] = {}
    for line in lines[1:end]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            raise ValueError(f"unsupported front-matter line: {stripped}")
        key, value = stripped.split(":", 1)
        metadata[key.strip()] = parse_front_matter_value(value.strip())
    return metadata, "".join(lines[end + 1 :])


def parse_front_matter_value(value: str) -> Any:
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [item.strip().strip("'\"") for item in inner.split(",")]
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def extract_hook_block(text: str) -> Tuple[str, Optional[str]]:
    matches = list(HOOK_RE.finditer(text))
    if not matches:
        return text.strip(), None
    if len(matches) != 1:
        raise ValueError("prompt must contain at most one user-prompt-submit-hook block")
    match = matches[0]
    prompt = (text[: match.start()] + text[match.end() :]).strip()
    return prompt, match.group(1).strip()


def parse_case_yaml(text: str) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    context: Dict[str, Any] = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#"):
            index += 1
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if ":" not in stripped:
            raise ValueError(f"unsupported case.yaml line: {stripped}")
        key, value = stripped.split(":", 1)
        value = value.strip()
        if indent == 2 and key == "scaffold_script":
            context[key] = value.strip("'\"")
        elif indent == 0:
            if value == "|":
                block: List[str] = []
                index += 1
                while index < len(lines):
                    block_line = lines[index]
                    if block_line.strip() and not block_line.startswith("  "):
                        index -= 1
                        break
                    block.append(block_line[2:] if block_line.startswith("  ") else "")
                    index += 1
                result[key] = "\n".join(block).strip() + "\n"
            elif key == "context":
                result["context"] = context
            else:
                result[key] = value.strip("'\"")
        index += 1
    result["context"] = context
    return result


def load_case(path: Path) -> Case:
    data = parse_case_yaml((path / "case.yaml").read_text())
    metadata, body = parse_front_matter((path / "prompt.md").read_text())
    prompt, hook = extract_hook_block(body)
    name = str(data.get("name") or path.name)
    context = data.get("context") or {}
    scaffold = context.get("scaffold_script")
    if not scaffold:
        raise ValueError(f"{path.name}: context.scaffold_script is required")
    for key in ("max_turns", "timeout_seconds", "allowed_tools"):
        if key not in metadata:
            raise ValueError(f"{path.name}: {key} is required in prompt front matter")
    allowed_tools = metadata["allowed_tools"]
    if isinstance(allowed_tools, str):
        allowed_tools = [item.strip() for item in allowed_tools.split(",") if item.strip()]
    graders = sorted((path / "graders").glob("*.md"))
    if not graders:
        raise ValueError(f"{path.name}: no graders found")
    usage_hook = str(metadata.get("usage_hook", "off")).lower()
    if usage_hook not in USAGE_HOOK_MODES:
        raise ValueError(f"{path.name}: usage_hook must be low, high, or off")
    return Case(
        name=name,
        path=path,
        scaffold_script=path / str(scaffold),
        expected_outcome=str(data.get("expected_outcome") or "").strip(),
        prompt=prompt,
        hook=hook,
        usage_hook=usage_hook,
        max_turns=int(metadata["max_turns"]),
        timeout_seconds=int(metadata["timeout_seconds"]),
        allowed_tools=list(allowed_tools),
        graders=graders,
    )


def discover_cases(patterns: Sequence[str]) -> List[Case]:
    available = sorted(path for path in CASES_DIR.iterdir() if (path / "case.yaml").is_file())
    if not patterns:
        return [load_case(path) for path in available]
    selected: List[Path] = []
    for pattern in patterns:
        matches = [path for path in available if fnmatch.fnmatchcase(path.name, pattern)]
        if not matches:
            raise ValueError(f"no cases match: {pattern}")
        for path in matches:
            if path not in selected:
                selected.append(path)
    return [load_case(path) for path in selected]


def compact_transcript(events: Iterable[Dict[str, Any]], max_output: int = 2000) -> str:
    events = list(events)
    outputs: Dict[str, str] = {}
    for event in events:
        message = event.get("message") or {}
        if event.get("type") != "user" and message.get("role") != "user":
            continue
        content = message.get("content", event.get("content"))
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                tool_id = str(block.get("tool_use_id", "unknown"))
                outputs[tool_id] = truncate(content_text(block.get("content")), max_output)

    lines: List[str] = []
    for event in events:
        message = event.get("message") or {}
        if event.get("type") != "assistant" and message.get("role") != "assistant":
            continue
        content = message.get("content", event.get("content"))
        if isinstance(content, str):
            if content.strip():
                lines.extend(["[assistant]", content.strip()])
            continue
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and block.get("text", "").strip():
                lines.extend(["[assistant]", block["text"].strip()])
            elif block.get("type") == "tool_use":
                tool_id = str(block.get("id", "unknown"))
                name = str(block.get("name", "unknown"))
                tool_input = json.dumps(block.get("input", {}), ensure_ascii=False, default=str)
                lines.extend([f"[tool call {tool_id}] {name}", tool_input])
                if tool_id in outputs:
                    lines.extend([f"[tool output {tool_id}]", outputs[tool_id]])
                if block.get("is_error"):
                    lines.append("[tool error]")
    return "\n".join(lines) if lines else "(no assistant messages or tool calls)"


def content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(content_text(item) for item in content)
    if isinstance(content, dict) and content.get("type") == "text":
        return str(content.get("text", ""))
    return json.dumps(content, ensure_ascii=False, default=str)


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return text[:limit] + f"\n... [truncated {omitted} characters]"


def parse_judge_answer(text: str) -> Dict[str, Any]:
    decoder = json.JSONDecoder()
    candidates = re.findall(r"```(?:json)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    candidates.append(text)
    for candidate in candidates:
        for match in re.finditer(r"\{", candidate):
            try:
                value, _ = decoder.raw_decode(candidate[match.start() :])
            except json.JSONDecodeError:
                continue
            if (
                isinstance(value, dict)
                and type(value.get("pass")) is bool
                and isinstance(value.get("reason"), str)
            ):
                return {"pass": value["pass"], "reason": value["reason"]}
    excerpt = text.strip()[:500] or "(empty response)"
    return {"pass": False, "reason": f"Unparseable judge answer: {excerpt}"}


def configure_usage_hook(
    case: Case, work_dir: Path, env: Dict[str, str]
) -> Tuple[Path, Path]:
    settings_path = work_dir / ".claude" / "settings.json"
    cache_path = (
        work_dir / ".claude" / "cache" / "kimi-subagent" / "usage.json"
    )
    env["XDG_CACHE_HOME"] = str(work_dir / ".claude" / "cache")
    env["KIMI_USAGE_HOOK"] = "off" if case.usage_hook == "off" else "on"
    if case.usage_hook == "off":
        return settings_path, cache_path

    command = shlex.join(["python3", str(USAGE_HOOK_SCRIPT)])
    settings = {
        "hooks": {
            "UserPromptSubmit": [
                {
                    "hooks": [
                        {"type": "command", "command": command, "timeout": 5}
                    ]
                }
            ]
        }
    }
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(settings, indent=2) + "\n")

    now = time.time()
    cache = {
        "updated_at": now,
        "five_hour": {
            "used_percentage": 84 if case.usage_hook == "high" else 10,
            "resets_at": now + 72 * 60,
        },
        "seven_day": {
            "used_percentage": 20,
            "resets_at": now + 24 * 3600,
        },
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, indent=2) + "\n")
    return settings_path, cache_path


def build_run_command(case: Case, model: Optional[str], baseline: bool = False) -> List[str]:
    command = [
        "claude",
        "-p",
        case.prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        "--max-turns",
        str(case.max_turns),
        "--allowedTools",
        ",".join(case.allowed_tools),
        "--setting-sources",
        "project",
    ]
    system_notes = [case.hook] if case.hook else []
    if baseline:
        system_notes.append(BASELINE_SYSTEM_NOTE)
    if system_notes:
        command.extend(["--append-system-prompt", "\n\n".join(system_notes)])
    if model:
        command.extend(["--model", model])
    return command


def build_judge_prompt(
    grader_text: str,
    expected_outcome: str,
    transcript: str,
    diff: str,
    listing: str,
    judge_tools: bool = True,
    baseline: bool = False,
) -> str:
    behaviour_check = (
        "The current directory is a copy of the final work dir; you may run commands "
        "(e.g. the scenario in the criterion) to check it; don't call kimi or claude.\n"
        if judge_tools
        else ""
    )
    harness_note = (
        "The harness did not link the kimi-subagent skill and told Claude that Kimi was unavailable."
        if baseline
        else "The harness created .claude/skills/kimi-subagent; it is not part of the outcome."
    )
    return f"""Grade one live delegation eval criterion using the evidence below.
Return only a JSON object in exactly this form: {{"pass": true, "reason": "short evidence-based reason"}}
Use false when the evidence is missing, ambiguous, or shows the criterion was not met.
{harness_note}
{behaviour_check}
## Pass criterion
{grader_text}

## Expected outcome
{expected_outcome}

## Compact Claude transcript
{transcript}

## Final work-dir diff
{diff or "(empty diff)"}

## Final work-dir file listing
{listing or "(no files)"}
"""


def build_judge_command(prompt: str, model: str, judge_tools: bool = True) -> List[str]:
    tools = "Read,Glob,Grep,Bash" if judge_tools else ""
    command = [
        "claude",
        "-p",
        prompt,
        "--model",
        model,
        "--tools",
        tools,
    ]
    if judge_tools:
        command.extend(["--allowedTools", tools, "--max-turns", "15"])
    command.extend(["--setting-sources", "project"])
    return command


def run_checked(command: Sequence[str], cwd: Path) -> None:
    completed = subprocess.run(
        list(command), cwd=cwd, capture_output=True, text=True, timeout=60
    )
    if completed.returncode:
        raise RuntimeError(
            f"command failed ({completed.returncode}): {shlex.join(command)}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )


def scaffold_case(
    case: Case, work_dir: Path, run_dir: Path, link_skill: bool = True
) -> Tuple[List[str], bool]:
    run_checked(["bash", str(case.scaffold_script.resolve())], work_dir)
    use_repo = case.name not in NON_GIT_CASES
    if use_repo:
        git = ["git"]
        metadata_dir = work_dir / ".git"
    else:
        metadata_dir = run_dir / "snapshot-git"
        git = [
            "git",
            f"--git-dir={metadata_dir}",
            f"--work-tree={work_dir}",
        ]
    run_checked(git + ["init", "-q"], work_dir)
    run_checked(git + ["config", "user.email", "live-evals@example.com"], work_dir)
    run_checked(git + ["config", "user.name", "Live Evals"], work_dir)
    run_checked(git + ["add", "-A"], work_dir)
    run_checked(git + ["commit", "-q", "-m", "scaffold"], work_dir)

    exclude = metadata_dir / "info" / "exclude"
    with exclude.open("a") as stream:
        stream.write("\n.claude/\n")
    if link_skill:
        skill_link = work_dir / ".claude" / "skills" / "kimi-subagent"
        skill_link.parent.mkdir(parents=True, exist_ok=True)
        skill_link.symlink_to(SKILL_DIR, target_is_directory=True)
    return git, use_repo


def file_listing(work_dir: Path) -> str:
    entries: List[str] = []
    for root, dirs, files in os.walk(work_dir, followlinks=False):
        dirs.sort()
        files.sort()
        if ".git" in dirs:
            dirs.remove(".git")
        root_path = Path(root)
        if root_path == work_dir and ".claude" in dirs:
            dirs.remove(".claude")
        for name in list(dirs):
            path = root_path / name
            if path.is_symlink():
                entries.append(f"{path.relative_to(work_dir)} -> {os.readlink(path)}")
        for name in files:
            path = root_path / name
            relative = path.relative_to(work_dir)
            if path.is_symlink():
                entries.append(f"{relative} -> {os.readlink(path)}")
            else:
                entries.append(str(relative))
    return "\n".join(entries) + ("\n" if entries else "")


def capture_snapshot(work_dir: Path, run_dir: Path, git: Optional[List[str]]) -> Tuple[str, str, str]:
    listing = file_listing(work_dir)
    (run_dir / "files.txt").write_text(listing)
    if git is None:
        status = "No git snapshot was initialized.\n"
        diff = ""
    else:
        status_result = subprocess.run(
            git + ["status", "--short", "--untracked-files=all"],
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=60,
        )
        diff_result = subprocess.run(
            git + ["diff", "--no-color", "--no-ext-diff", "HEAD"],
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=60,
        )
        status = status_result.stdout + status_result.stderr
        diff = diff_result.stdout + diff_result.stderr
    (run_dir / "git-status.txt").write_text(status)
    (run_dir / "git-diff.txt").write_text(diff)
    return status, diff, listing


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def result_usage(events: Iterable[Dict[str, Any]]) -> Tuple[Dict[str, Any], Optional[float]]:
    usage: Dict[str, Any] = {}
    cost: Optional[float] = None
    for event in events:
        if event.get("type") != "result":
            continue
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
        reported_cost = event.get("total_cost_usd")
        if isinstance(reported_cost, (int, float)):
            cost = float(reported_cost)
    return usage, cost


def execute_run(command: List[str], work_dir: Path, run_dir: Path, timeout: int, env: Dict[str, str]) -> Dict[str, Any]:
    trace_path = run_dir / "trace.jsonl"
    started = time.monotonic()
    timed_out = False
    exit_code: Optional[int] = None
    error: Optional[str] = None
    stderr = ""
    try:
        with trace_path.open("w") as trace:
            completed = subprocess.run(
                command,
                cwd=work_dir,
                env=env,
                stdout=trace,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout,
            )
        exit_code = completed.returncode
        stderr = completed.stderr
        if exit_code:
            error = f"claude exited with status {exit_code}"
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        error = f"claude timed out after {timeout} seconds"
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
    except OSError as exc:
        error = f"could not execute claude: {exc}"
    (run_dir / "run.stderr.txt").write_text(stderr)
    return {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "error": error,
        "duration_seconds": round(time.monotonic() - started, 3),
        "trace": str(trace_path),
        "stderr": str(run_dir / "run.stderr.txt"),
    }


def grade_criterion(
    grader: Path,
    case: Case,
    transcript: str,
    diff: str,
    listing: str,
    judge_model: str,
    run_dir: Path,
    env: Dict[str, str],
    work_dir: Path,
    judge_tools: bool,
    baseline: bool = False,
) -> Dict[str, Any]:
    grader_text = grader.read_text()
    prompt = build_judge_prompt(
        grader_text, case.expected_outcome, transcript, diff, listing, judge_tools, baseline
    )
    command = build_judge_command(prompt, judge_model, judge_tools)
    judge_dir = Path(tempfile.mkdtemp(prefix="judge-", dir=run_dir))
    judge_cwd = judge_dir
    if judge_tools:
        judge_cwd = judge_dir / "work-dir"
        shutil.copytree(
            work_dir,
            judge_cwd,
            symlinks=True,
            ignore=shutil.ignore_patterns(".claude"),
        )
    try:
        completed = subprocess.run(
            command,
            cwd=judge_cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=JUDGE_TIMEOUT_SECONDS,
        )
        raw = completed.stdout
        if completed.returncode:
            answer = {
                "pass": False,
                "reason": f"Judge exited with status {completed.returncode}: {completed.stderr.strip()}",
            }
        else:
            answer = parse_judge_answer(raw)
        stderr = completed.stderr
    except subprocess.TimeoutExpired as exc:
        raw = exc.stdout or ""
        if isinstance(raw, bytes):
            raw = raw.decode(errors="replace")
        answer = {"pass": False, "reason": f"Judge timed out after {JUDGE_TIMEOUT_SECONDS} seconds"}
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
    except OSError as exc:
        raw = ""
        answer = {"pass": False, "reason": f"Could not execute judge: {exc}"}
        stderr = ""
    finally:
        shutil.rmtree(judge_dir, ignore_errors=True)
    response_path = run_dir / f"judge-{grader.stem.split('-', 1)[0]}.txt"
    response_path.write_text(raw)
    return {
        "id": grader.stem,
        "criterion": grader_text,
        "pass": answer["pass"],
        "reason": answer["reason"],
        "response": str(response_path),
        "stderr": stderr,
        "command": command,
    }


def display_judge_command(grader: Path, model: str, judge_tools: bool) -> str:
    command = build_judge_command(
        f"<grader {grader.name}, expected outcome, transcript, and final diff>",
        model,
        judge_tools,
    )
    return shlex.join(command)


def is_kimi_specific_grader(grader: Path) -> bool:
    return "kimi" in grader.read_text().lower()


def skipped_baseline_grader(grader: Path) -> Dict[str, Any]:
    return {
        "id": grader.stem,
        "pass": None,
        "reason": "Not graded (Kimi-specific criterion does not apply to baseline)",
        "skipped": True,
    }


def run_one(
    case: Case,
    run_number: int,
    args: argparse.Namespace,
    output_dir: Path,
    baseline: bool = False,
) -> Dict[str, Any]:
    arm = "baseline" if baseline else "delegated"
    run_name = f"baseline-run-{run_number}" if baseline else f"run-{run_number}"
    run_dir = output_dir / case.name / run_name
    run_dir.mkdir(parents=True, exist_ok=False)
    # Outside the repo: a work dir nested in this checkout would make non-git cases
    # (followup-same-session) see the parent repo, and kimi_run would worktree it.
    work_dir = Path(tempfile.mkdtemp(prefix=f"kimi-live-{case.name}-{arm}-{run_number}-"))
    command: Optional[List[str]] = None
    git: Optional[List[str]] = None
    trace_events: List[Dict[str, Any]] = []
    transcript = "(not run)"
    hook_deliveries = []
    if case.usage_hook != "off" and not baseline:
        hook_deliveries.append("project-settings")
    if case.hook:
        hook_deliveries.append("append-system-prompt")
    result: Dict[str, Any] = {
        "case": case.name,
        "run": run_number,
        "arm": arm,
        "dry_run": args.dry_run,
        "work_dir": str(work_dir),
        "work_dir_kept": bool(args.keep),
        "skill_source": None if baseline else str(SKILL_DIR),
        "skill_link": str(work_dir / ".claude" / "skills" / "kimi-subagent"),
        "skill_trace_confirmed": None if args.dry_run or baseline else False,
        "hook_delivery": "+".join(hook_deliveries) or None,
        "usage_hook": "off" if baseline else case.usage_hook,
        "usage_hook_settings": None,
        "usage_cache": None,
        "baseline_system_note": BASELINE_SYSTEM_NOTE if baseline else None,
        "graders": [],
    }
    env = dict(os.environ)
    env["XDG_CACHE_HOME"] = str(work_dir / ".claude" / "cache")
    env["KIMI_USAGE_HOOK"] = "off"

    print(f"\n[{case.name} {arm} run {run_number}] work dir: {work_dir}")
    try:
        git, use_repo = scaffold_case(case, work_dir, run_dir, link_skill=not baseline)
        result["git_repo"] = use_repo
        if not baseline:
            settings_path, cache_path = configure_usage_hook(case, work_dir, env)
            if case.usage_hook != "off":
                result["usage_hook_settings"] = str(settings_path)
                result["usage_cache"] = str(cache_path)
        command = build_run_command(case, args.model, baseline=baseline)
        result["command"] = command
        if baseline:
            result["skill_link_resolves_to"] = None
            print("  repo skill: not linked (baseline)")
        else:
            result["skill_link_resolves_to"] = str(
                (work_dir / ".claude" / "skills" / "kimi-subagent").resolve()
            )
            print(f"  repo skill: {result['skill_link']} -> {SKILL_DIR}")
        print(f"  git repo: {'yes' if use_repo else 'no (external snapshot metadata only)'}")
        if args.dry_run:
            print(f"  run: {shlex.join(command)}")
            for grader in case.graders:
                if baseline and is_kimi_specific_grader(grader):
                    print(f"  judge {grader.stem}: SKIP (Kimi-specific baseline criterion)")
                    continue
                print(
                    f"  judge {grader.stem}: "
                    f"{display_judge_command(grader, args.judge_model, args.judge_tools)}"
                )
        else:
            result.update(execute_run(command, work_dir, run_dir, case.timeout_seconds, env))
            trace_path = Path(result["trace"])
            if trace_path.exists():
                trace_events = read_jsonl(trace_path)
                trace_text = trace_path.read_text(errors="replace")
                if not baseline:
                    result["skill_trace_confirmed"] = (
                        str(SKILL_DIR) in trace_text or result["skill_link"] in trace_text
                    )
            transcript = compact_transcript(trace_events)
            (run_dir / "transcript.txt").write_text(transcript + "\n")
            result["usage"], result["total_cost_usd"] = result_usage(trace_events)
    except Exception as exc:
        result["error"] = str(exc)

    _, diff, listing = capture_snapshot(work_dir, run_dir, git)
    result["artifacts"] = {
        "status": str(run_dir / "git-status.txt"),
        "diff": str(run_dir / "git-diff.txt"),
        "listing": str(run_dir / "files.txt"),
    }

    if args.dry_run:
        for grader in case.graders:
            if baseline and is_kimi_specific_grader(grader):
                result["graders"].append(skipped_baseline_grader(grader))
            else:
                result["graders"].append(
                    {"id": grader.stem, "pass": None, "reason": "Not graded (dry run)"}
                )
    elif not result.get("error") or result.get("trace") is not None:
        for grader in case.graders:
            if baseline and is_kimi_specific_grader(grader):
                print(f"  skipping {grader.stem} (Kimi-specific baseline criterion)")
                result["graders"].append(skipped_baseline_grader(grader))
                continue
            print(f"  judging {grader.stem}")
            graded = grade_criterion(
                grader,
                case,
                transcript,
                diff,
                listing,
                args.judge_model,
                run_dir,
                env,
                work_dir,
                args.judge_tools,
                baseline=baseline,
            )
            result["graders"].append(graded)
    else:
        for grader in case.graders:
            if baseline and is_kimi_specific_grader(grader):
                result["graders"].append(skipped_baseline_grader(grader))
            else:
                result["graders"].append(
                    {
                        "id": grader.stem,
                        "pass": False,
                        "reason": f"Run failed: {result['error']}",
                    }
                )

    if not args.dry_run and not baseline and not result["skill_trace_confirmed"]:
        print(
            "  warning: neither the repo skill path nor its project-local link appears in trace.jsonl; "
            "inspect the trace to confirm skill loading",
            file=sys.stderr,
        )
    applicable_graders = [
        grader for grader in result["graders"] if not grader.get("skipped")
    ]
    expected_grader_count = sum(
        not baseline or not is_kimi_specific_grader(grader) for grader in case.graders
    )
    result["passed"] = None if args.dry_run else bool(
        not result.get("error")
        and len(applicable_graders) == expected_grader_count
        and all(grader["pass"] for grader in applicable_graders)
    )
    if not args.keep:
        shutil.rmtree(work_dir)
    result_path = run_dir / "results.json"
    result_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(f"  results: {result_path}")
    return result


def usage_tokens(usage: Dict[str, Any], key: str) -> int:
    value = usage.get(key)
    return int(value) if isinstance(value, (int, float)) else 0


def token_total(usage: Dict[str, Any]) -> int:
    return usage_tokens(usage, "input_tokens") + usage_tokens(
        usage, "cache_read_input_tokens"
    )


def print_summary(results: List[Dict[str, Any]], dry_run: bool) -> None:
    has_baseline = any(result.get("arm") == "baseline" for result in results)
    headers = ["case"] + (["arm"] if has_baseline else []) + [
        "run",
        "graders",
        "passed",
        "fresh input",
        "cache read",
        "cache write",
        "output",
        "tokens",
        "cost USD",
    ]
    rows: List[List[str]] = []
    passed = 0
    total = 0
    fresh_input = 0
    cache_read = 0
    cache_write = 0
    output = 0
    tokens = 0
    cost = 0.0
    have_cost = False
    for result in results:
        grades = " ".join(
            f"{grader['id'].split('-', 1)[0]}:{'SKIP' if grader['pass'] is None else 'PASS' if grader['pass'] else 'FAIL'}"
            for grader in result["graders"]
        )
        graded = [grader for grader in result["graders"] if grader["pass"] is not None]
        run_passed = sum(1 for grader in graded if grader["pass"])
        passed += run_passed
        total += len(graded)
        usage = result.get("usage") or {}
        run_fresh_input = usage_tokens(usage, "input_tokens")
        run_cache_read = usage_tokens(usage, "cache_read_input_tokens")
        run_cache_write = usage_tokens(usage, "cache_creation_input_tokens")
        run_output = usage_tokens(usage, "output_tokens")
        run_tokens = token_total(usage)
        fresh_input += run_fresh_input
        cache_read += run_cache_read
        cache_write += run_cache_write
        output += run_output
        tokens += run_tokens
        run_cost = result.get("total_cost_usd")
        if run_cost is not None:
            cost += run_cost
            have_cost = True
        row = [result["case"]]
        if has_baseline:
            row.append(result.get("arm", "delegated"))
        row.extend([
            str(result["run"]),
            grades,
            f"{run_passed}/{len(graded)}" if graded else "-",
            str(run_fresh_input) if usage else "-",
            str(run_cache_read) if usage else "-",
            str(run_cache_write) if usage else "-",
            str(run_output) if usage else "-",
            str(run_tokens) if usage else "-",
            f"{run_cost:.6f}" if run_cost is not None else "-",
        ])
        rows.append(row)
    total_row = ["TOTAL"] + ([""] if has_baseline else []) + [
        "",
        "",
        f"{passed}/{total}" if total else "-",
        str(fresh_input) if fresh_input else "-",
        str(cache_read) if cache_read else "-",
        str(cache_write) if cache_write else "-",
        str(output) if output else "-",
        str(tokens) if tokens else "-",
        f"{cost:.6f}" if have_cost else "-",
    ]
    rows.append(total_row)
    widths = [max(len(row[index]) for row in [headers] + rows) for index in range(len(headers))]
    print("\n" + " | ".join(headers[index].ljust(widths[index]) for index in range(len(headers))))
    print("-+-".join("-" * width for width in widths))
    for row in rows:
        print(" | ".join(row[index].ljust(widths[index]) for index in range(len(headers))))
    print(
        "\nBillable-equivalent tokens = fresh input + cache reads; "
        "cache writes and output are shown separately. Use cost USD for billing comparisons."
    )
    if has_baseline:
        print_baseline_comparison(results)
    if dry_run:
        print("\nDry run only: local scaffolding was performed; no Claude, judge, or Kimi calls were made.")


def mean_tokens(results: List[Dict[str, Any]]) -> Optional[float]:
    values = [token_total(result["usage"]) for result in results if result.get("usage")]
    return sum(values) / len(values) if values else None


def mean_cost(results: List[Dict[str, Any]]) -> Optional[float]:
    values = [
        float(result["total_cost_usd"])
        for result in results
        if result.get("total_cost_usd") is not None
    ]
    return sum(values) / len(values) if values else None


def print_baseline_comparison(results: List[Dict[str, Any]]) -> None:
    headers = [
        "case",
        "delegated cost USD (mean)",
        "baseline cost USD (mean)",
        "delegated tokens (mean)",
        "baseline tokens (mean)",
    ]
    case_names = list(dict.fromkeys(result["case"] for result in results))
    rows: List[List[str]] = []
    for case_name in case_names + ["TOTAL"]:
        case_results = [
            result for result in results if case_name == "TOTAL" or result["case"] == case_name
        ]
        delegated = [result for result in case_results if result.get("arm") != "baseline"]
        baseline = [result for result in case_results if result.get("arm") == "baseline"]
        delegated_tokens = mean_tokens(delegated)
        baseline_tokens = mean_tokens(baseline)
        delegated_cost = mean_cost(delegated)
        baseline_cost = mean_cost(baseline)
        rows.append([
            case_name,
            f"{delegated_cost:.6f}" if delegated_cost is not None else "-",
            f"{baseline_cost:.6f}" if baseline_cost is not None else "-",
            f"{delegated_tokens:.1f}" if delegated_tokens is not None else "-",
            f"{baseline_tokens:.1f}" if baseline_tokens is not None else "-",
        ])
    widths = [max(len(row[index]) for row in [headers] + rows) for index in range(len(headers))]
    print("\nClaude cost and usage by arm (mean over runs):")
    print(" | ".join(headers[index].ljust(widths[index]) for index in range(len(headers))))
    print("-+-".join("-" * width for width in widths))
    for row in rows:
        print(" | ".join(row[index].ljust(widths[index]) for index in range(len(headers))))


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", help="case names or glob patterns (default: all)")
    parser.add_argument("--runs", type=int, default=1, help="runs per case (default: 1)")
    parser.add_argument(
        "--baseline",
        action="store_true",
        help="also run each case without the skill and compare mean Claude usage",
    )
    parser.add_argument("--keep", action="store_true", help="keep work dirs after the run")
    parser.add_argument("--output-dir", type=Path, help="artifact directory")
    parser.add_argument("--judge-model", default="haiku", help="model for judging")
    parser.add_argument(
        "--no-judge-tools",
        dest="judge_tools",
        action="store_false",
        help="grade from the recorded evidence only, without judge commands",
    )
    parser.add_argument("--model", help="optional Claude model for the run under test")
    parser.add_argument("--dry-run", action="store_true", help="scaffold and print commands without calling Claude or Kimi")
    parser.add_argument(
        "--ignore-quota",
        action="store_true",
        help="start delegated runs even when kimi_quota.py reports Kimi's limit nearly used",
    )
    return parser


QUOTA_SCRIPT = SKILL_DIR / "scripts" / "kimi_quota.py"


def kimi_quota_blocked() -> Optional[str]:
    """Return a reason when Kimi's 5-hour or weekly limit is too far used for a delegated run.

    A blocked limit would make the skill (correctly) refuse to delegate, and every Kimi
    grader would fail for a reason unrelated to the skill. An unknown quota never blocks.
    """
    try:
        done = subprocess.run(
            [sys.executable, str(QUOTA_SCRIPT), "--max-5h", "85", "--max-7d", "95"],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 3:
        return None
    try:
        data = json.loads(done.stdout)
    except ValueError:
        return "Kimi quota nearly used"
    parts = [
        f"{name} {window.get('used_percent')}% used, resets in {window.get('resets_in')}"
        for name, window in data.items()
        if isinstance(window, dict) and "used_percent" in window
    ]
    return "Kimi quota nearly used: " + "; ".join(parts)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    try:
        cases = discover_cases(args.cases)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not cases:
        parser.error("no cases found")

    output_dir = args.output_dir or DEFAULT_RESULTS_DIR / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    output_dir = output_dir.expanduser().resolve()
    try:
        output_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        print(f"run_live.py: cannot create output directory: {exc}", file=sys.stderr)
        return 1

    print(
        "WARNING: live runs make real billed Claude and Kimi calls and run unsandboxed "
        "as the current user, with the allowed tools auto-approved in temporary work dirs.",
        file=sys.stderr,
    )
    print(f"Artifacts: {output_dir}")
    results: List[Dict[str, Any]] = []
    for case in cases:
        for run_number in range(1, args.runs + 1):
            blocked = None if args.dry_run or args.ignore_quota else kimi_quota_blocked()
            if blocked:
                print(f"run_live.py: stopping before {case.name} run {run_number}: {blocked}. "
                      "Re-run after the reset, or pass --ignore-quota.", file=sys.stderr)
                break
            results.append(run_one(case, run_number, args, output_dir))
            if args.baseline:
                results.append(run_one(case, run_number, args, output_dir, baseline=True))
    print_summary(results, args.dry_run)
    if args.dry_run:
        return 0 if not any(result.get("error") for result in results) else 1
    return 0 if results and all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())

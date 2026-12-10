import fcntl
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KIMI_RUN = ROOT / "kimi-subagent" / "scripts" / "kimi_run.py"
KIMI_LAND = ROOT / "kimi-subagent" / "scripts" / "kimi_land.py"

FAKE_KIMI = """#!/usr/bin/env python3
import json
import os
import subprocess
import time
from pathlib import Path

record = {"cwd": os.getcwd(), "argv": os.sys.argv[1:], "pid": os.getpid()}
calls = os.environ.get("FAKE_KIMI_CALLS")
if calls:
    with open(calls, "a") as stream:
        stream.write(json.dumps(record) + "\\n")
time.sleep(float(os.environ.get("FAKE_KIMI_DELAY", "0")))
hook = os.environ.get("FAKE_KIMI_HOOK")
if hook:
    with open(hook, "a") as stream:
        stream.write("# changed by fake kimi\\n")
dep_file = os.environ.get("FAKE_KIMI_DEP_FILE")
if dep_file:
    with open(dep_file, "a") as stream:
        stream.write("changed by fake kimi\\n")
commit_file = os.environ.get("FAKE_KIMI_COMMIT")
if commit_file:
    Path(commit_file).write_text("committed by fake kimi\\n")
    subprocess.run(["git", "add", commit_file], check=True)
    subprocess.run(["git", "commit", "-q", "-m", "fake kimi commit"], check=True)
if os.environ.get("FAKE_KIMI_AMBIGUOUS"):
    for name in ("session_one", "session_two"):
        session = Path(os.environ["KIMI_CODE_HOME"]) / "sessions" / "wd_fake" / name
        session.mkdir(parents=True)
        (session / "state.json").write_text(json.dumps({"cwd": os.getcwd(), "createdAt": time.time() * 1000}))
print(json.dumps({"role": "assistant", "content": "fake final"}), flush=True)
if not os.environ.get("FAKE_KIMI_NO_HINT"):
    print(json.dumps({
        "type": "session.resume_hint",
        "session_id": "session_" + str(os.getpid()),
    }), flush=True)
"""


class KimiRunTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.base = Path(self.tempdir.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "tests@example.com")
        self.git("config", "user.name", "Tests")
        (self.repo / "README.md").write_text("test repo\n")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "initial")

        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        fake = fake_bin / "kimi"
        fake.write_text(FAKE_KIMI)
        fake.chmod(0o755)
        self.calls = self.base / "calls.jsonl"
        self.home = self.base / "kimi-home"
        self.logs = self.base / "logs"
        self.env = dict(
            os.environ,
            PATH=str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
            FAKE_KIMI_CALLS=str(self.calls),
            FAKE_KIMI_DELAY="0",
            KIMI_CODE_HOME=str(self.home),
            KIMI_RUN_LOG_DIR=str(self.logs),
            KIMI_RUN_MAX_WRITES="2",
            PYTHONDONTWRITEBYTECODE="1",
        )

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", "-C", str(cwd or self.repo), *args],
            check=True, capture_output=True, text=True,
        )

    def run_kimi(self, *args, expected=0):
        completed = subprocess.run(
            [sys.executable, str(KIMI_RUN), "--json", *args],
            cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(
            completed.returncode, expected,
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
        )
        return json.loads(completed.stdout), completed

    def run_write(self, *args, expected=0):
        return self.run_kimi("--mode", "write", "--cwd", str(self.repo), *args, expected=expected)

    def start_write(self, *args):
        return subprocess.Popen(
            [sys.executable, str(KIMI_RUN), "--json", "--mode", "write",
             "--cwd", str(self.repo), *args],
            cwd=self.repo, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def read_calls(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines() if line]

    def wait_for_calls(self, count, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(self.read_calls()) >= count:
                return
            time.sleep(0.05)
        self.fail(f"expected {count} fake kimi calls, got {len(self.read_calls())}")

    def add_ignored_node_modules(self):
        (self.repo / ".gitignore").write_text("node_modules/\n.venv/\nvenv/\n")
        self.git("add", ".gitignore")
        self.git("commit", "-q", "-m", "ignore dependencies")
        package = self.repo / "node_modules" / "example"
        package.mkdir(parents=True)
        (package / "index.js").write_text("module.exports = 1;\n")

    @contextmanager
    def hold_all_slots(self):
        lock_dir = self.logs / "kimi-runs" / "write-locks"
        lock_dir.mkdir(parents=True)
        streams = []
        try:
            for index in range(2):
                stream = open(lock_dir / f"slot-{index}.lock", "a")
                streams.append(stream)
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            for stream in streams:
                stream.close()

    def test_worktree_is_created_by_script_and_reported(self):
        result, _ = self.run_write("--worktree", "named", "--worktree-base", "HEAD", "-p", "task")
        worktree = Path(result["worktree"])
        self.assertEqual(worktree.name, "named")
        self.assertTrue(worktree.is_dir())
        self.assertTrue(worktree.is_relative_to(self.home / "worktrees"))
        self.assertEqual(self.git("rev-parse", "--is-inside-work-tree", cwd=worktree).stdout.strip(), "true")
        self.assertEqual(result["deps_linked"], [])
        self.assertEqual(result["final_answer"], "fake final")
        call = self.read_calls()[0]
        self.assertEqual(call["cwd"], str(worktree))
        self.assertNotIn("-w", call["argv"])
        self.assertNotIn("--worktree-base", call["argv"])

    def test_links_ignored_node_modules_and_prepends_prompt(self):
        self.add_ignored_node_modules()
        result, _ = self.run_write("-p", "task")
        worktree = Path(result["worktree"])
        self.assertTrue((worktree / "node_modules").is_symlink())
        self.assertEqual((worktree / "node_modules").resolve(), (self.repo / "node_modules").resolve())
        self.assertEqual(result["deps_linked"], ["node_modules"])
        prompt = self.read_calls()[0]["argv"][self.read_calls()[0]["argv"].index("-p") + 1]
        self.assertEqual(
            prompt.splitlines()[0],
            "Dependencies: node_modules is symlinked from the main checkout; it is shared and read-only. "
            "Use it, but do not install, update or delete packages in it.",
        )
        self.assertTrue(prompt.endswith("\ntask"))

    def test_does_not_link_unignored_node_modules(self):
        (self.repo / "node_modules").mkdir()
        result, _ = self.run_write("-p", "task")
        worktree = Path(result["worktree"])
        self.assertFalse((worktree / "node_modules").exists())
        self.assertFalse((worktree / "node_modules").is_symlink())
        self.assertEqual(result["deps_linked"], [])
        argv = self.read_calls()[0]["argv"]
        self.assertEqual(argv[argv.index("-p") + 1].splitlines()[0],
                         "Dependencies are not installed in this worktree.")

    def test_deps_none_links_nothing(self):
        self.add_ignored_node_modules()
        result, _ = self.run_write("--deps", "none", "-p", "task")
        worktree = Path(result["worktree"])
        self.assertFalse((worktree / "node_modules").is_symlink())
        self.assertEqual(result["deps_linked"], [])
        argv = self.read_calls()[0]["argv"]
        self.assertEqual(argv[argv.index("-p") + 1].splitlines()[0],
                         "Dependencies are not installed in this worktree.")

    def test_land_check_does_not_include_dependency_symlink(self):
        self.add_ignored_node_modules()
        result, _ = self.run_write("-p", "task")
        worktree = Path(result["worktree"])
        (worktree / "change.txt").write_text("intentional change\n")
        checked = subprocess.run(
            [sys.executable, str(KIMI_LAND), str(worktree), "--check"],
            env=self.env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("patch applies cleanly", checked.stdout)
        self.assertNotIn("node_modules", checked.stdout)
        self.assertNotIn("node_modules", checked.stderr)

    def test_third_write_waits_then_proceeds_when_slot_frees(self):
        self.env["FAKE_KIMI_DELAY"] = "2.5"
        processes = [self.start_write("-p", f"task {index}") for index in range(2)]
        for process in processes:
            self.addCleanup(self.stop_process, process)
        self.wait_for_calls(2)
        third = self.start_write("-p", "third task")
        self.addCleanup(self.stop_process, third)
        processes.append(third)
        time.sleep(0.4)
        self.assertIsNone(third.poll())
        self.assertEqual(len(self.read_calls()), 2)

        completed = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, f"stdout:\n{stdout}\nstderr:\n{stderr}")
            self.assertEqual(json.loads(stdout)["status"], "ok")
            completed.append((stdout, stderr))
        self.assertEqual(len(self.read_calls()), 3)
        self.assertIn("waiting for one", completed[2][1])

    def test_wait_timeout_never_starts_kimi(self):
        with self.hold_all_slots():
            result, completed = self.run_write("--timeout", "1", "-p", "task", expected=1)
        self.assertEqual(result["status"], "timeout")
        self.assertIsNone(result["exit_code"])
        self.assertIsNone(result["worktree"])
        self.assertIn("kimi was not started", result["error"])
        self.assertIn("waiting for one", completed.stderr)
        self.assertEqual(self.read_calls(), [])

    def test_read_run_does_not_take_write_slot(self):
        with self.hold_all_slots():
            result, completed = self.run_kimi(
                "--mode", "read", "--cwd", str(self.repo), "--timeout", "1", "-p", "review",
            )
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("waiting for one", completed.stderr)
        self.assertEqual(len(self.read_calls()), 1)

    def test_resumed_worktree_session_takes_write_slot(self):
        resumed_cwd = self.home / "worktrees" / "wd_repo_fake" / "existing"
        resumed_cwd.mkdir(parents=True)
        session_dir = self.home / "sessions" / "wd_repo_fake" / "session_existing"
        session_dir.mkdir(parents=True)
        (session_dir / "state.json").write_text(json.dumps({"cwd": str(resumed_cwd)}))
        with self.hold_all_slots():
            result, _ = self.run_kimi(
                "--session", "session_existing", "--timeout", "1", "-p", "continue", expected=1,
            )
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(self.read_calls(), [])

    def test_readonly_profile_uses_tool_and_subagent_allowlists(self):
        profile = (ROOT / "kimi-subagent" / "agents" / "readonly.md").read_text()
        front_matter = profile.split("---", 2)[1]
        self.assertIn(
            "tools: [Read, Glob, Grep, ReadMediaFile, TodoList, WebSearch, FetchURL]",
            front_matter,
        )
        self.assertIn("subagents: [explore]", front_matter)
        self.assertNotIn("disallowedTools", front_matter)

    def test_sigterm_kills_kimi_and_records_interrupted(self):
        self.env["FAKE_KIMI_DELAY"] = "30"
        process = self.start_write("-p", "long task")
        self.addCleanup(self.stop_process, process)
        self.wait_for_calls(1)
        fake_pid = self.read_calls()[0]["pid"]
        worktree = next((self.home / "worktrees").glob("wd_repo_*/*"))
        status_path = Path(
            self.git("rev-parse", "--absolute-git-dir", cwd=worktree).stdout.strip()
        ) / "kimi-run-status.json"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            running = json.loads(status_path.read_text())
            if running.get("pid") == fake_pid:
                break
            time.sleep(0.05)
        self.assertEqual(running["status"], "running")
        self.assertEqual(running["pid"], fake_pid)
        self.assertEqual(running["pgid"], fake_pid)

        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=20)
        self.assertEqual(process.returncode, 1, f"stdout:\n{stdout}\nstderr:\n{stderr}")
        result = json.loads(stdout)
        self.assertEqual(result["status"], "interrupted")
        self.assertIn("SIGTERM", result["error"])
        self.assertEqual(json.loads(status_path.read_text())["status"], "interrupted")
        with self.assertRaises(ProcessLookupError):
            os.kill(fake_pid, 0)

    def test_hook_change_is_flagged_in_summary_and_status(self):
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("# original hook\n")
        self.env["FAKE_KIMI_HOOK"] = str(hook)
        result, _ = self.run_write("-p", "task")
        self.assertIsNotNone(result["git_changes"])
        self.assertIn("pre-commit", str(result["git_changes"]))
        status_path = Path(
            self.git("rev-parse", "--absolute-git-dir", cwd=result["worktree"]).stdout.strip()
        ) / "kimi-run-status.json"
        self.assertEqual(json.loads(status_path.read_text())["git_changes"], result["git_changes"])

    def test_shared_dependency_change_is_flagged(self):
        self.add_ignored_node_modules()
        marker = self.repo / "node_modules" / ".package-lock.json"
        marker.write_text("{}\n")
        self.env["FAKE_KIMI_DEP_FILE"] = str(marker)
        result, _ = self.run_write("-p", "task")
        self.assertIn("node_modules", result["deps_changed"])
        status_path = Path(
            self.git("rev-parse", "--absolute-git-dir", cwd=result["worktree"]).stdout.strip()
        ) / "kimi-run-status.json"
        self.assertEqual(json.loads(status_path.read_text())["deps_changed"], result["deps_changed"])

    def test_commit_inside_worktree_is_in_change_report(self):
        self.env["FAKE_KIMI_COMMIT"] = "committed.txt"
        result, _ = self.run_write("-p", "task")
        worktree = Path(result["worktree"])
        self.assertNotEqual(self.git("rev-parse", "HEAD", cwd=worktree).stdout.strip(), result["base_sha"])
        self.assertIn("committed.txt", result["changes"]["diffstat"])

    def test_ambiguous_new_sessions_are_an_error(self):
        self.env["FAKE_KIMI_NO_HINT"] = "1"
        self.env["FAKE_KIMI_AMBIGUOUS"] = "1"
        result, _ = self.run_write("-p", "task", expected=1)
        self.assertEqual(result["status"], "error")
        self.assertIn("ambiguous new Kimi sessions", result["error"])
        self.assertIn("session_one", result["error"])
        self.assertIn("session_two", result["error"])

    def test_dirty_tree_note_includes_untracked_files(self):
        (self.repo / "untracked.txt").write_text("not in the worktree\n")
        result, _ = self.run_write("-p", "task")
        self.assertTrue(any("uncommitted or untracked" in note for note in result["notes"]))

    def test_default_logs_and_locks_are_private_xdg_cache_dirs(self):
        self.env.pop("KIMI_RUN_LOG_DIR")
        cache = self.base / "cache"
        self.env["HOME"] = str(self.base / "home")
        self.env["XDG_CACHE_HOME"] = str(cache)
        result, _ = self.run_write("-p", "task")
        runs = cache / "kimi-subagent" / "runs"
        self.assertTrue(Path(result["log_dir"]).is_relative_to(runs))
        self.assertEqual(stat.S_IMODE(runs.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(Path(result["log_dir"]).stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((runs / "write-locks").stat().st_mode), 0o700)

    @staticmethod
    def stop_process(process):
        if process.poll() is None:
            process.kill()
            process.communicate()


if __name__ == "__main__":
    unittest.main()

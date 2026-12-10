import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KIMI_LAND = ROOT / "kimi-subagent" / "scripts" / "kimi_land.py"


class KimiLandTests(unittest.TestCase):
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
        self.base_sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.worktree = self.base / "worktree"
        self.git("worktree", "add", "--detach", "-q", str(self.worktree), "HEAD")
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", "-C", str(cwd or self.repo), *args],
            check=True, capture_output=True, text=True,
        )

    def write_status(self, **fields):
        status = {"status": "ok", "base_sha": self.base_sha, **fields}
        git_dir = Path(self.git("rev-parse", "--absolute-git-dir", cwd=self.worktree).stdout.strip())
        (git_dir / "kimi-run-status.json").write_text(json.dumps(status))

    def run_land(self, *args):
        return subprocess.run(
            [sys.executable, str(KIMI_LAND), str(self.worktree), *args],
            env=self.env, capture_output=True, text=True, timeout=20,
        )

    def test_missing_status_refuses_to_land(self):
        (self.worktree / "change.txt").write_text("change\n")
        completed = self.run_land()
        self.assertEqual(completed.returncode, 1, completed.stdout)
        self.assertIn("status 'missing'", completed.stdout)
        self.assertIn("refusing", completed.stderr)
        self.assertFalse((self.repo / "change.txt").exists())

    def test_interrupted_and_live_running_statuses_are_unfinished(self):
        (self.worktree / "change.txt").write_text("change\n")
        for status in ({"status": "interrupted"}, {"status": "running", "pid": os.getpid()}):
            with self.subTest(status=status["status"]):
                self.write_status(**status)
                completed = self.run_land()
                self.assertEqual(completed.returncode, 1, completed.stdout)
                self.assertIn(f"status '{status['status']}'", completed.stdout)
                self.assertIn("refusing", completed.stderr)
                self.assertFalse((self.repo / "change.txt").exists())

    def test_git_and_dependency_changes_are_printed_and_require_force(self):
        (self.worktree / "change.txt").write_text("change\n")
        self.write_status(
            git_changes={"before": {"hooks": []}, "after": {"hooks": ["pre-commit"]}},
            deps_changed={"node_modules": {"before": {}, "after": {"top_level": ["package"]}}},
        )
        refused = self.run_land()
        self.assertEqual(refused.returncode, 1)
        self.assertIn("GIT METADATA / HOOK", refused.stdout)
        self.assertIn("pre-commit", refused.stdout)
        self.assertIn("SHARED DEPENDENCY", refused.stdout)
        self.assertIn("node_modules", refused.stdout)
        self.assertFalse((self.repo / "change.txt").exists())

        forced = self.run_land("--force", "--keep")
        self.assertEqual(forced.returncode, 0, f"stdout:\n{forced.stdout}\nstderr:\n{forced.stderr}")
        self.assertEqual((self.repo / "change.txt").read_text(), "change\n")

    def test_commit_inside_worktree_is_in_landed_patch(self):
        (self.worktree / "committed.txt").write_text("committed change\n")
        self.git("add", "committed.txt", cwd=self.worktree)
        self.git("commit", "-q", "-m", "Kimi commit", cwd=self.worktree)
        self.assertNotEqual(self.git("rev-parse", "HEAD", cwd=self.worktree).stdout.strip(), self.base_sha)
        self.write_status()

        completed = self.run_land("--keep")
        self.assertEqual(completed.returncode, 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}")
        self.assertEqual((self.repo / "committed.txt").read_text(), "committed change\n")
        self.assertTrue(self.worktree.is_dir())

    def test_dirty_main_checkout_with_touched_file_refuses(self):
        (self.repo / "README.md").write_text("main checkout edit\n")
        (self.worktree / "README.md").write_text("Kimi edit\n")
        self.write_status()

        completed = self.run_land()
        self.assertEqual(completed.returncode, 1)
        self.assertIn("uncommitted tracked changes", completed.stderr)
        self.assertIn("README.md", completed.stderr)
        self.assertEqual((self.repo / "README.md").read_text(), "main checkout edit\n")

    def test_three_way_option_lands_after_unrelated_head_move(self):
        (self.worktree / "change.txt").write_text("change\n")
        self.write_status()
        (self.repo / "other.txt").write_text("other\n")
        self.git("add", "other.txt")
        self.git("commit", "-q", "-m", "main moved")

        completed = self.run_land("--3way", "--keep")
        self.assertEqual(completed.returncode, 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}")
        self.assertEqual((self.repo / "change.txt").read_text(), "change\n")

    def test_moved_head_with_failing_check_suggests_three_way(self):
        (self.worktree / "README.md").write_text("Kimi edit\n")
        self.write_status()
        (self.repo / "README.md").write_text("main checkout commit\n")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "main moved")

        completed = self.run_land()
        self.assertEqual(completed.returncode, 1)
        self.assertIn("HEAD moved since base_sha", completed.stderr)
        self.assertIn("--3way", completed.stderr)
        self.assertEqual((self.repo / "README.md").read_text(), "main checkout commit\n")


if __name__ == "__main__":
    unittest.main()

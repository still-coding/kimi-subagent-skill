import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELF_UPDATE = ROOT / "kimi-subagent" / "scripts" / "self_update.py"


class SelfUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.base = Path(self.tempdir.name)
        self.home = self.base / "home"
        self.xdg = self.base / "xdg"
        self.home.mkdir()
        self.seed = self.base / "seed"
        self.upstream = self.base / "upstream.git"
        self.clone = self.base / "clone"
        self.seed.mkdir()
        self.git(self.seed, "init", "-q")
        self.git(self.seed, "config", "user.email", "tests@example.com")
        self.git(self.seed, "config", "user.name", "Tests")
        script = self.seed / "kimi-subagent" / "scripts" / "self_update.py"
        script.parent.mkdir(parents=True)
        shutil.copy2(SELF_UPDATE, script)
        (self.seed / "version.txt").write_text("initial\n")
        self.git(self.seed, "add", ".")
        self.git(self.seed, "commit", "-q", "-m", "initial")
        subprocess.run(
            ["git", "clone", "-q", "--bare", str(self.seed), str(self.upstream)],
            check=True,
            capture_output=True,
            text=True,
        )
        self.git(self.seed, "remote", "add", "origin", str(self.upstream))
        subprocess.run(
            ["git", "clone", "-q", str(self.upstream), str(self.clone)],
            check=True,
            capture_output=True,
            text=True,
        )
        self.git(self.clone, "config", "user.email", "tests@example.com")
        self.git(self.clone, "config", "user.name", "Tests")
        (self.clone / ".kimi-skill-auto-update").touch()
        exclude = self.clone / ".git" / "info" / "exclude"
        with exclude.open("a") as stream:
            stream.write("\n.kimi-skill-auto-update\n")
        self.env = dict(
            os.environ,
            HOME=str(self.home),
            XDG_DATA_HOME=str(self.xdg),
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.env.pop("KIMI_SKILL_AUTO_UPDATE", None)
        self.upstream_change = 0

    @staticmethod
    def git(cwd, *args):
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    def commit_upstream(self):
        self.upstream_change += 1
        path = self.seed / f"upstream-{self.upstream_change}.txt"
        path.write_text(f"change {self.upstream_change}\n")
        self.git(self.seed, "add", path.name)
        self.git(self.seed, "commit", "-q", "-m", f"upstream {self.upstream_change}")
        self.git(self.seed, "push", "-q", "origin", "HEAD")
        return self.clone / path.name

    def run_update(self):
        completed = subprocess.run(
            [
                sys.executable,
                str(self.clone / "kimi-subagent" / "scripts" / "self_update.py"),
                "--now",
            ],
            cwd=self.base,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
        )
        self.assertEqual(completed.stdout, "")
        self.assertEqual(completed.stderr, "")

    def log_text(self):
        path = self.home / ".cache" / "kimi-subagent" / "update.log"
        return path.read_text() if path.exists() else ""

    def test_new_upstream_commit_fast_forwards(self):
        expected = self.commit_upstream()
        self.run_update()
        self.assertTrue(expected.is_file())
        self.assertIn("fast-forwarded", self.log_text())

    def test_dirty_tree_is_skipped(self):
        expected = self.commit_upstream()
        (self.clone / "version.txt").write_text("dirty\n")
        self.run_update()
        self.assertFalse(expected.exists())
        self.assertEqual((self.clone / "version.txt").read_text(), "dirty\n")
        self.assertIn("working tree is not clean", self.log_text())

    def test_missing_marker_is_skipped(self):
        expected = self.commit_upstream()
        (self.clone / ".kimi-skill-auto-update").unlink()
        self.run_update()
        self.assertFalse(expected.exists())
        self.assertEqual(self.log_text(), "")

    def test_recent_check_is_skipped(self):
        expected = self.commit_upstream()
        stamp = self.home / ".cache" / "kimi-subagent" / "last-update-check"
        stamp.parent.mkdir(parents=True)
        stamp.touch()
        self.run_update()
        self.assertFalse(expected.exists())
        self.assertEqual(self.log_text(), "")

    def test_diverged_history_is_left_alone_and_logged(self):
        expected = self.commit_upstream()
        (self.clone / "local.txt").write_text("local\n")
        self.git(self.clone, "add", "local.txt")
        self.git(self.clone, "commit", "-q", "-m", "local divergence")
        before = self.git(self.clone, "rev-parse", "HEAD").stdout.strip()
        self.run_update()
        after = self.git(self.clone, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(after, before)
        self.assertFalse(expected.exists())
        self.assertIn("diverged", self.log_text())
        self.assertIn("left unchanged", self.log_text())


if __name__ == "__main__":
    unittest.main()

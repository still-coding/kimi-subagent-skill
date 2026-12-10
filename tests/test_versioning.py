import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "kimi-subagent"


def run(cmd, cwd, check=True):
    done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=120)
    if check and done.returncode != 0:
        raise AssertionError(f"{cmd} failed: {done.stdout}{done.stderr}")
    return done


class VersionFileTests(unittest.TestCase):
    def test_version_is_semver_and_in_changelog(self):
        version = (SKILL / "VERSION").read_text().strip()
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        self.assertRegex((ROOT / "CHANGELOG.md").read_text(), rf"(?m)^## {re.escape(version)} - \d{{4}}-\d{{2}}-\d{{2}}$")

    def test_release_tag_at_head_matches_version(self):
        tags = run(["git", "tag", "--points-at", "HEAD", "--list", "v*"], ROOT, check=False).stdout.split()
        version = (SKILL / "VERSION").read_text().strip()
        for tag in tags:
            self.assertEqual(tag, f"v{version}", "a release tag must match kimi-subagent/VERSION")

    def test_skill_version_reports_version(self):
        version = (SKILL / "VERSION").read_text().strip()
        out = run([sys.executable, str(SKILL / "scripts" / "skill_version.py"), "--json"], ROOT).stdout
        data = json.loads(out)
        self.assertEqual(data["version"], version)
        self.assertEqual(Path(data["path"]), SKILL)
        line = run([sys.executable, str(SKILL / "scripts" / "skill_version.py")], ROOT).stdout
        self.assertTrue(line.startswith(f"kimi-subagent {version}"))

    def test_kimi_run_version_flag(self):
        version = (SKILL / "VERSION").read_text().strip()
        out = run([sys.executable, str(SKILL / "scripts" / "kimi_run.py"), "--version"], ROOT).stdout
        self.assertEqual(out.strip(), f"kimi-subagent {version}")


@unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
class ReleaseScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        (self.repo / "kimi-subagent").mkdir(parents=True)
        (self.repo / "tests").mkdir()
        shutil.copy2(ROOT / "release.sh", self.repo / "release.sh")
        (self.repo / "kimi-subagent" / "VERSION").write_text("1.0.0\n")
        (self.repo / "tests" / "test_ok.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n")
        (self.repo / "CHANGELOG.md").write_text(
            "# Changelog\n\n## Unreleased\n\n- something new\n\n## 1.0.0 - 2026-01-01\n\n- first\n")
        key = base / "key"
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(key)], base)
        (self.repo / "ALLOWED_SIGNERS").write_text("t@example.com " + key.with_suffix(".pub").read_text())
        run(["git", "init", "-q", "-b", "main"], self.repo)
        for k, v in (("user.email", "t@example.com"), ("user.name", "t"), ("gpg.format", "ssh"),
                     ("user.signingkey", str(key))):
            run(["git", "config", k, v], self.repo)
        run(["git", "add", "-A"], self.repo)
        run(["git", "commit", "-q", "-m", "init"], self.repo)
        run(["git", "tag", "-s", "v1.0.0", "-m", "v1.0.0"], self.repo)

    def tearDown(self):
        self.tmp.cleanup()

    def release(self, *args):
        return run(["./release.sh", *args], self.repo, check=False)

    def test_release_bumps_dates_commits_and_signs(self):
        done = self.release("1.1.0")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.repo / "kimi-subagent" / "VERSION").read_text(), "1.1.0\n")
        log = (self.repo / "CHANGELOG.md").read_text()
        self.assertRegex(log, r"## Unreleased\n\n## 1\.1\.0 - \d{4}-\d{2}-\d{2}\n\n- something new")
        run(["git", "-c", "gpg.ssh.allowedSignersFile=ALLOWED_SIGNERS", "verify-tag", "v1.1.0"], self.repo)
        self.assertEqual(run(["git", "log", "-1", "--format=%s"], self.repo).stdout.strip(), "Release v1.1.0")

    def test_failing_tests_revert_version_changelog_and_commit(self):
        (self.repo / "tests" / "test_ok.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.fail('release test failure')\n"
        )
        run(["git", "commit", "-qam", "make tests fail"], self.repo)
        original_head = run(["git", "rev-parse", "HEAD"], self.repo).stdout.strip()
        original_log = (self.repo / "CHANGELOG.md").read_text()
        done = self.release("1.1.0")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("tests failed; release reverted", done.stderr)
        self.assertEqual((self.repo / "kimi-subagent" / "VERSION").read_text(), "1.0.0\n")
        self.assertEqual((self.repo / "CHANGELOG.md").read_text(), original_log)
        self.assertEqual(run(["git", "rev-parse", "HEAD"], self.repo).stdout.strip(), original_head)
        self.assertEqual(run(["git", "status", "--porcelain"], self.repo).stdout, "")
        self.assertFalse(run(["git", "tag", "--list", "v1.1.0"], self.repo).stdout.strip())

    def test_untrusted_signer_removes_tag_and_release_commit(self):
        other_key = self.repo.parent / "other-key"
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(other_key)], self.repo)
        run(["git", "config", "user.signingkey", str(other_key)], self.repo)
        original_head = run(["git", "rev-parse", "HEAD"], self.repo).stdout.strip()
        original_log = (self.repo / "CHANGELOG.md").read_text()
        done = self.release("1.1.0")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("release reverted", done.stderr)
        self.assertEqual(run(["git", "rev-parse", "HEAD"], self.repo).stdout.strip(), original_head)
        self.assertFalse(run(["git", "tag", "--list", "v1.1.0"], self.repo).stdout.strip())
        self.assertEqual((self.repo / "kimi-subagent" / "VERSION").read_text(), "1.0.0\n")
        self.assertEqual((self.repo / "CHANGELOG.md").read_text(), original_log)
        self.assertEqual(run(["git", "status", "--porcelain"], self.repo).stdout, "")

    def test_refuses_version_not_newer(self):
        done = self.release("0.9.0")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not newer", done.stderr)
        self.assertEqual((self.repo / "kimi-subagent" / "VERSION").read_text(), "1.0.0\n")

    def test_refuses_empty_unreleased(self):
        (self.repo / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n\n## 1.0.0 - 2026-01-01\n")
        run(["git", "commit", "-qam", "empty"], self.repo)
        done = self.release("1.0.1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("non-empty", done.stderr)
        self.assertFalse(run(["git", "tag", "--list", "v1.0.1"], self.repo).stdout.strip())

    def test_refuses_dirty_tree(self):
        (self.repo / "kimi-subagent" / "VERSION").write_text("9.9.9\n")
        done = self.release("1.0.1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("uncommitted", done.stderr)


if __name__ == "__main__":
    unittest.main()

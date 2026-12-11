import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SELF_UPDATE = ROOT / "kimi-subagent" / "scripts" / "self_update.py"
SETUP_HOOK = ROOT / "kimi-subagent" / "scripts" / "setup_usage_hook.py"

SPEC = importlib.util.spec_from_file_location("setup_usage_hook", SETUP_HOOK)
setup_usage_hook = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup_usage_hook)


class SelfUpdateTests(unittest.TestCase):
    def setUp(self):
        if not shutil.which("ssh-keygen"):
            self.skipTest("ssh-keygen is required")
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
        self.key = self.base / "release-key"
        self.other_key = self.base / "other-key"
        self.make_key(self.key)
        self.make_key(self.other_key)

        self.git(self.seed, "init", "-q")
        self.git(self.seed, "config", "user.email", "tests@example.com")
        self.git(self.seed, "config", "user.name", "Tests")
        self.git(self.seed, "config", "gpg.format", "ssh")
        self.git(self.seed, "config", "user.signingkey", str(self.key))
        script = self.seed / "kimi-subagent" / "scripts" / "self_update.py"
        script.parent.mkdir(parents=True)
        shutil.copy2(SELF_UPDATE, script)
        shutil.copy2(SETUP_HOOK, script.with_name("setup_usage_hook.py"))
        (self.seed / "kimi-subagent" / "VERSION").write_text("1.0.0\n")
        (self.seed / "version.txt").write_text("initial\n")
        self.git(self.seed, "add", ".")
        self.git(self.seed, "commit", "-q", "-m", "initial")
        self.git(self.seed, "tag", "-s", "v1.0.0", "-m", "v1.0.0")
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
        self.git(self.clone, "checkout", "-q", "--detach", "v1.0.0")
        (self.clone / ".kimi-skill-auto-update").touch()
        exclude = self.clone / ".git" / "info" / "exclude"
        with exclude.open("a") as stream:
            stream.write("\n.kimi-skill-auto-update\n")

        self.env = dict(
            os.environ,
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.xdg),
            XDG_DATA_HOME=str(self.base / "data"),
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.env.pop("KIMI_SKILL_AUTO_UPDATE", None)
        signers = self.xdg / "kimi-subagent" / "allowed_signers"
        signers.parent.mkdir(parents=True)
        signers.write_text(self.allowed_line(self.key))
        self.upstream_change = 0

    @staticmethod
    def make_key(path):
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
            check=True,
            capture_output=True,
            text=True,
        )

    @staticmethod
    def allowed_line(key):
        return f"tests@example.com {key.with_suffix('.pub').read_text().strip()}\n"

    @staticmethod
    def git(cwd, *args):
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    def commit_upstream(self, signed=True, other_key=False, version_file=None):
        self.upstream_change += 1
        tag = f"v1.0.{self.upstream_change}"
        path = self.seed / f"upstream-{self.upstream_change}.txt"
        path.write_text(f"change {self.upstream_change}\n")
        (self.seed / "kimi-subagent" / "VERSION").write_text(f"{version_file or tag[1:]}\n")
        self.git(self.seed, "add", path.name, "kimi-subagent/VERSION")
        self.git(self.seed, "commit", "-q", "-m", f"upstream {self.upstream_change}")
        self.git(self.seed, "push", "-q", "origin", "HEAD")
        if other_key:
            self.git(self.seed, "config", "user.signingkey", str(self.other_key))
        try:
            if signed:
                self.git(self.seed, "tag", "-s", tag, "-m", tag)
            else:
                self.git(self.seed, "tag", tag)
        finally:
            if other_key:
                self.git(self.seed, "config", "user.signingkey", str(self.key))
        self.git(self.seed, "push", "-q", "origin", tag)
        return self.clone / path.name, tag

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

    def assert_current_tag(self, expected):
        actual = self.git(
            self.clone, "describe", "--tags", "--exact-match", "HEAD"
        ).stdout.strip()
        self.assertEqual(actual, expected)

    def test_signed_newer_tag_updates_detached_checkout(self):
        expected, tag = self.commit_upstream()
        self.run_update()
        self.assertTrue(expected.is_file())
        self.assert_current_tag(tag)
        self.assertIn("v1.0.0..v1.0.1", self.log_text())

    def test_renamed_old_tag_is_rejected_and_logged(self):
        old_tag_object = self.git(self.upstream, "rev-parse", "refs/tags/v1.0.0").stdout.strip()
        self.git(self.upstream, "update-ref", "refs/tags/v99.0.0", old_tag_object)
        before = self.git(self.clone, "rev-parse", "HEAD").stdout.strip()
        self.run_update()
        after = self.git(self.clone, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(after, before)
        self.assertIn("tag v99.0.0 has mismatched tag header v1.0.0", self.log_text())

    def test_lower_signed_version_is_ignored(self):
        path = self.seed / "lower.txt"
        path.write_text("lower\n")
        (self.seed / "kimi-subagent" / "VERSION").write_text("0.9.9\n")
        self.git(self.seed, "add", "lower.txt", "kimi-subagent/VERSION")
        self.git(self.seed, "commit", "-q", "-m", "lower release")
        self.git(self.seed, "tag", "-s", "v0.9.9", "-m", "v0.9.9")
        self.git(self.seed, "push", "-q", "origin", "HEAD", "v0.9.9")
        self.run_update()
        self.assertFalse((self.clone / "lower.txt").exists())
        self.assert_current_tag("v1.0.0")
        self.assertIn("no verified v* tag newer than v1.0.0", self.log_text())

    def test_version_file_mismatch_is_rejected(self):
        expected, tag = self.commit_upstream(version_file="9.9.9")
        self.run_update()
        self.assertFalse(expected.exists())
        self.assert_current_tag("v1.0.0")
        self.assertIn(f"tag {tag} does not match kimi-subagent/VERSION", self.log_text())

    def test_unsigned_tag_is_skipped(self):
        expected, tag = self.commit_upstream(signed=False)
        self.run_update()
        self.assertFalse(expected.exists())
        self.assert_current_tag("v1.0.0")
        self.assertIn(tag, self.log_text())
        self.assertIn("unsigned or unverifiable", self.log_text())

    def test_tag_signed_by_another_key_is_skipped(self):
        expected, tag = self.commit_upstream(other_key=True)
        self.run_update()
        self.assertFalse(expected.exists())
        self.assert_current_tag("v1.0.0")
        self.assertIn(tag, self.log_text())
        self.assertIn(
            "signed by an untrusted key; re-pin with install.sh --signer",
            self.log_text(),
        )

    def test_dirty_tree_is_skipped(self):
        expected, _ = self.commit_upstream()
        (self.clone / "version.txt").write_text("dirty\n")
        self.run_update()
        self.assertFalse(expected.exists())
        self.assertEqual((self.clone / "version.txt").read_text(), "dirty\n")
        self.assertIn("working tree is not clean", self.log_text())

    def test_missing_marker_is_skipped(self):
        expected, _ = self.commit_upstream()
        (self.clone / ".kimi-skill-auto-update").unlink()
        self.run_update()
        self.assertFalse(expected.exists())
        self.assertEqual(self.log_text(), "")

    def test_recent_check_is_skipped(self):
        expected, _ = self.commit_upstream()
        stamp = self.home / ".cache" / "kimi-subagent" / "last-update-check"
        stamp.parent.mkdir(parents=True)
        stamp.touch()
        self.run_update()
        self.assertFalse(expected.exists())
        self.assertEqual(self.log_text(), "")

    def test_force_ignores_recent_check_and_prints_result(self):
        expected, tag = self.commit_upstream()
        stamp = self.home / ".cache" / "kimi-subagent" / "last-update-check"
        stamp.parent.mkdir(parents=True)
        stamp.touch()
        completed = subprocess.run(
            [sys.executable, str(self.clone / "kimi-subagent" / "scripts" / "self_update.py"), "--force"],
            cwd=self.base,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(expected.is_file())
        self.assert_current_tag(tag)
        self.assertIn("v1.0.0..v1.0.1", completed.stdout)

    def install_env(self, name):
        env = dict(self.env)
        env["XDG_CONFIG_HOME"] = str(self.base / f"{name}-config")
        env["XDG_DATA_HOME"] = str(self.base / f"{name}-data")
        fake_bin = self.base / f"{name}-bin"
        fake_bin.mkdir()
        fake_kimi = fake_bin / "kimi"
        fake_kimi.write_text("#!/bin/sh\nprintf '2.9.0\\n'\n")
        fake_kimi.chmod(0o755)
        env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
        return env

    def run_install(self, arguments, env):
        return subprocess.run(
            [str(ROOT / "install.sh"), *arguments],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_install_checks_out_verified_tag_and_pins_signer(self):
        env = self.install_env("signed-install")
        signer = self.base / "installer-signers"
        signer.write_text(self.allowed_line(self.key))
        completed = self.run_install(
            ["--auto-update", str(self.upstream), "--signer", str(signer)], env
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        clone = Path(env["XDG_DATA_HOME"]) / "kimi-subagent-skill"
        current = self.git(
            clone, "describe", "--tags", "--exact-match", "HEAD"
        ).stdout.strip()
        self.assertEqual(current, "v1.0.0")
        pinned = Path(env["XDG_CONFIG_HOME"]) / "kimi-subagent" / "allowed_signers"
        self.assertEqual(pinned.read_text(), self.allowed_line(self.key))
        skill = self.home / ".claude" / "skills" / "kimi-subagent"
        self.assertEqual(skill.resolve(), clone / "kimi-subagent")

    def test_install_rejects_renamed_old_tag(self):
        old_tag_object = self.git(self.upstream, "rev-parse", "refs/tags/v1.0.0").stdout.strip()
        self.git(self.upstream, "update-ref", "refs/tags/v99.0.0", old_tag_object)
        expected_head = self.git(self.upstream, "rev-parse", "v1.0.0^{commit}").stdout.strip()
        env = self.install_env("renamed-tag-install")
        signer = self.base / "renamed-tag-signers"
        signer.write_text(self.allowed_line(self.key))
        completed = self.run_install(
            ["--auto-update", str(self.upstream), "--signer", str(signer)], env
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("mismatched tag header 'v1.0.0'", completed.stderr)
        clone = Path(env["XDG_DATA_HOME"]) / "kimi-subagent-skill"
        actual_head = self.git(clone, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(actual_head, expected_head)

    def test_install_rejects_version_file_mismatch(self):
        expected, tag = self.commit_upstream(version_file="9.9.9")
        env = self.install_env("version-mismatch-install")
        signer = self.base / "version-mismatch-signers"
        signer.write_text(self.allowed_line(self.key))
        completed = self.run_install(
            ["--auto-update", str(self.upstream), "--signer", str(signer)], env
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(f"skipping tag {tag}: kimi-subagent/VERSION does not match", completed.stderr)
        clone = Path(env["XDG_DATA_HOME"]) / "kimi-subagent-skill"
        self.assertFalse((clone / expected.name).exists())
        self.assertEqual((clone / "kimi-subagent" / "VERSION").read_text(), "1.0.0\n")

    def test_install_without_trusted_signer_fails_clearly(self):
        env = self.install_env("no-signer")
        # Run the installer from a checkout whose ALLOWED_SIGNERS is still the comment-only
        # template, independent of the real repo's (now filled) file.
        checkout = self.base / "template-checkout"
        checkout.mkdir()
        shutil.copy2(ROOT / "install.sh", checkout / "install.sh")
        (checkout / "kimi-subagent").symlink_to(ROOT / "kimi-subagent", target_is_directory=True)
        (checkout / "ALLOWED_SIGNERS").write_text("# template: no signer yet\n")
        completed = subprocess.run(
            [str(checkout / "install.sh"), "--auto-update", str(self.upstream)],
            env=env, capture_output=True, text=True, timeout=20,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("no trusted signer: pass --signer or fill ALLOWED_SIGNERS", completed.stderr)
        self.assertFalse((Path(env["XDG_DATA_HOME"]) / "kimi-subagent-skill").exists())

    def test_install_without_verified_tag_fails_clearly(self):
        self.git(self.upstream, "tag", "-d", "v1.0.0")
        env = self.install_env("no-tags")
        signer = self.base / "no-tags-signers"
        signer.write_text(self.allowed_line(self.key))
        completed = self.run_install(
            ["--auto-update", str(self.upstream), "--signer", str(signer)], env
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("no verified v* tag found", completed.stderr)
        self.assertFalse((self.home / ".claude" / "skills" / "kimi-subagent").exists())


class InstallCopyTests(unittest.TestCase):
    def test_copy_excludes_default_and_live_evals(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            home = base / "home"
            project = base / "project"
            fake_bin = base / "bin"
            home.mkdir()
            project.mkdir()
            fake_bin.mkdir()
            fake_kimi = fake_bin / "kimi"
            fake_kimi.write_text("#!/bin/sh\nprintf '2.9.0\\n'\n")
            fake_kimi.chmod(0o755)
            env = dict(
                os.environ,
                HOME=str(home),
                PATH=str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
                PYTHONDONTWRITEBYTECODE="1",
            )
            completed = subprocess.run(
                [str(ROOT / "install.sh"), "--copy", "--project", str(project)],
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            installed = project / ".claude" / "skills" / "kimi-subagent"
            self.assertTrue((installed / "SKILL.md").is_file())
            self.assertFalse((installed / "evals").exists())
            self.assertFalse((installed / "evals-live").exists())


class SetupUsageHookWriteTests(unittest.TestCase):
    def test_write_is_atomic_and_idempotent_and_keeps_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / "settings.json"
            original = '{"existing": true}\n'
            settings.write_text(original)
            data = {"existing": False, "unicode": "✓"}
            expected = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
            real_replace = os.replace
            replacements = []

            def checking_replace(source, destination):
                self.assertEqual(Path(source).read_text(), expected)
                self.assertEqual(Path(destination), settings)
                replacements.append((source, destination))
                real_replace(source, destination)

            with mock.patch.object(setup_usage_hook.os, "fsync", wraps=os.fsync) as fsync:
                with mock.patch.object(setup_usage_hook.os, "replace", side_effect=checking_replace):
                    with redirect_stdout(io.StringIO()):
                        self.assertTrue(setup_usage_hook.write(settings, data))
            fsync.assert_called_once()
            self.assertEqual(len(replacements), 1)
            self.assertEqual(settings.read_text(), expected)
            backups = list(settings.parent.glob("settings.json.bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(), original)
            self.assertEqual(list(settings.parent.glob(".settings.json.*")), [])

            with redirect_stdout(io.StringIO()):
                self.assertFalse(setup_usage_hook.write(settings, data))
            self.assertEqual(settings.read_text(), expected)
            self.assertEqual(list(settings.parent.glob("settings.json.bak-*")), backups)


if __name__ == "__main__":
    unittest.main()

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "kimi-subagent" / "scripts" / "setup_usage_hook.py"


class SetupUsageHookTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.home = Path(self.tempdir.name) / "home"
        self.home.mkdir()
        self.settings = self.home / ".claude" / "settings.json"
        self.settings.parent.mkdir()
        self.scripts = self.home / "skill" / "scripts"
        self.env = dict(
            os.environ,
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.home / "xdg-config"),
            XDG_CACHE_HOME=str(self.home / "xdg-cache"),
            PYTHONDONTWRITEBYTECODE="1",
        )

    def run_hook(self, action, scripts=False):
        command = [sys.executable, str(SCRIPT), action, "--settings", str(self.settings)]
        if scripts:
            command.extend(["--scripts", str(self.scripts)])
        return subprocess.run(
            command,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_install_writes_through_settings_symlink(self):
        target = self.home / "actual-settings.json"
        target.write_text('{"existing": true}\n')
        self.settings.symlink_to(target)
        done = self.run_hook("install", scripts=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(self.settings.is_symlink())
        self.assertEqual(self.settings.resolve(), target)
        data = json.loads(target.read_text())
        self.assertTrue(data["existing"])
        expected = f"python3 {self.scripts / 'usage_hook.py'}"
        commands = [
            hook["command"]
            for group in data["hooks"]["UserPromptSubmit"]
            for hook in group["hooks"]
        ]
        self.assertIn(expected, commands)
        self.assertEqual(len(list(self.home.glob("actual-settings.json.bak-*"))), 1)
        self.assertEqual(list(self.settings.parent.glob("settings.json.bak-*")), [])

    def test_uninstall_removes_only_exact_usage_hook_commands(self):
        exact = f"python3 {self.scripts / 'usage_hook.py'}"
        similar = [
            f"python3 {self.scripts / 'usage_hook.py'} --extra",
            f"echo {self.scripts / 'usage_hook.py'}",
            f"python3 {self.scripts / 'not-usage_hook.py'}",
        ]
        self.settings.write_text(json.dumps({
            "hooks": {
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": command} for command in [exact, *similar]]}
                ]
            }
        }))
        done = self.run_hook("uninstall")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        data = json.loads(self.settings.read_text())
        commands = [
            hook["command"]
            for group in data["hooks"]["UserPromptSubmit"]
            for hook in group["hooks"]
        ]
        self.assertEqual(commands, similar)

    def test_uninstall_update_removes_only_exact_update_hook_commands(self):
        exact = f"python3 {self.scripts / 'self_update.py'}"
        similar = [
            f"python3 {self.scripts / 'self_update.py'} --now",
            f"echo {self.scripts / 'self_update.py'}",
            f"python3 {self.scripts / 'not-self_update.py'}",
        ]
        self.settings.write_text(json.dumps({
            "hooks": {
                "SessionStart": [
                    {"hooks": [{"type": "command", "command": command} for command in [exact, *similar]]}
                ]
            }
        }))
        done = self.run_hook("uninstall-update")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        data = json.loads(self.settings.read_text())
        commands = [
            hook["command"]
            for group in data["hooks"]["SessionStart"]
            for hook in group["hooks"]
        ]
        self.assertEqual(commands, similar)

    def test_non_dict_hooks_is_clear_error_without_write(self):
        for action in ("install", "install-update", "uninstall", "uninstall-update"):
            with self.subTest(action=action):
                original = '{"hooks": [],"keep": true}\n'
                self.settings.write_text(original)
                done = self.run_hook(action, scripts=action.startswith("install"))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("'hooks' must be a JSON object", done.stderr)
                self.assertIn("settings unchanged", done.stderr)
                self.assertNotIn("Traceback", done.stderr)
                self.assertEqual(self.settings.read_text(), original)
                self.assertEqual(list(self.settings.parent.glob("settings.json.bak-*")), [])

    def test_non_list_event_is_clear_error_without_write(self):
        cases = (
            ("install", "UserPromptSubmit"),
            ("install-update", "SessionStart"),
            ("uninstall", "UserPromptSubmit"),
            ("uninstall-update", "SessionStart"),
        )
        for action, event in cases:
            with self.subTest(action=action):
                original = json.dumps({"hooks": {event: {}}}) + "\n"
                self.settings.write_text(original)
                done = self.run_hook(action, scripts=action.startswith("install"))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"'hooks.{event}' must be a JSON array", done.stderr)
                self.assertIn("settings unchanged", done.stderr)
                self.assertNotIn("Traceback", done.stderr)
                self.assertEqual(self.settings.read_text(), original)
                self.assertEqual(list(self.settings.parent.glob("settings.json.bak-*")), [])


if __name__ == "__main__":
    unittest.main()

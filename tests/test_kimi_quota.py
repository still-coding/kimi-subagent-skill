import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
KIMI_QUOTA = ROOT / "kimi-subagent" / "scripts" / "kimi_quota.py"
SPEC = importlib.util.spec_from_file_location("kimi_quota", KIMI_QUOTA)
kimi_quota = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(kimi_quota)


class KimiQuotaTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.base = Path(self.tempdir.name)
        self.home = self.base / "kimi-home"
        self.credentials = self.home / "credentials"
        self.credentials.mkdir(parents=True)
        self.env = mock.patch.dict(
            os.environ,
            {
                "KIMI_CODE_HOME": str(self.home),
                "XDG_CACHE_HOME": str(self.base / "cache"),
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("KIMI_QUOTA_TOKEN_REFRESH", None)
        os.environ.pop("KIMI_QUOTA_NO_TOKEN_REFRESH", None)

    def write_token(self, expires_at):
        (self.credentials / "login.json").write_text(
            json.dumps({"access_token": "secret", "refresh_token": "refresh", "expires_at": expires_at})
        )

    def run_main(self, arguments, result):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["kimi_quota.py", *arguments]):
            with mock.patch.object(kimi_quota, "get_quota", return_value=result) as get_quota:
                with redirect_stdout(output):
                    code = kimi_quota.main()
        return code, json.loads(output.getvalue()), get_quota

    def test_expired_token_is_unknown_without_refresh(self):
        self.write_token(time.time() - 3600)
        with mock.patch.object(kimi_quota, "refresh_token") as refresh:
            with mock.patch.object(kimi_quota, "fetch") as fetch:
                result = kimi_quota.get_quota(refresh=True)
        self.assertEqual(result, {"status": "unknown", "reason": "token expired"})
        refresh.assert_not_called()
        fetch.assert_not_called()

    def test_token_refresh_requires_explicit_flag_or_environment(self):
        result = {"status": "unknown", "reason": "token expired"}
        for arguments, environment, expected in (
            ([], {}, False),
            (["--no-token-refresh"], {}, False),
            ([], {"KIMI_QUOTA_NO_TOKEN_REFRESH": "1"}, False),
            (["--token-refresh"], {}, True),
            ([], {"KIMI_QUOTA_TOKEN_REFRESH": "1"}, True),
        ):
            with self.subTest(arguments=arguments, environment=environment):
                with mock.patch.dict(os.environ, environment):
                    _, _, get_quota = self.run_main(arguments, result)
                get_quota.assert_called_once_with(False, expected)

    def test_weekly_threshold_also_checks_monthly(self):
        result = {
            "status": "ok",
            "weekly": {"used_percent": 20.0},
            "monthly": {"used_percent": 90.0, "resets_in": "2d"},
        }
        code, output, _ = self.run_main(["--max-7d", "90"], result)
        self.assertEqual(code, 3)
        self.assertEqual(output["blocked"], ["monthly 90% used, resets in 2d"])

    def test_max_month_overrides_weekly_threshold(self):
        result = {
            "status": "ok",
            "weekly": {"used_percent": 20.0},
            "monthly": {"used_percent": 90.0},
        }
        code, output, _ = self.run_main(["--max-7d", "90", "--max-month", "95"], result)
        self.assertEqual(code, 0)
        self.assertNotIn("blocked", output)

        code, output, _ = self.run_main(["--max-month", "90"], result)
        self.assertEqual(code, 3)
        self.assertIn("monthly", output["blocked"][0])


if __name__ == "__main__":
    unittest.main()

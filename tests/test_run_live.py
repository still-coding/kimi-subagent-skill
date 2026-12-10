import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
RUN_LIVE = ROOT / "kimi-subagent" / "evals-live" / "run_live.py"
SPEC = importlib.util.spec_from_file_location("run_live", RUN_LIVE)
run_live = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = run_live
SPEC.loader.exec_module(run_live)


FAKE_CLAUDE = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

argv = sys.argv[1:]
calls_path = Path(os.environ["FAKE_CLAUDE_CALLS"])
previous = []
if calls_path.exists():
    previous = [json.loads(line) for line in calls_path.read_text().splitlines() if line]
system_prompt = ""
if "--append-system-prompt" in argv:
    system_prompt = argv[argv.index("--append-system-prompt") + 1]
record = {
    "cwd": os.getcwd(),
    "argv": argv,
    "system_prompt": system_prompt,
    "skill_linked": (Path.cwd() / ".claude" / "skills" / "kimi-subagent").is_symlink(),
}
with calls_path.open("a") as stream:
    stream.write(json.dumps(record) + "\\n")

if "--output-format" not in argv:
    print(json.dumps({"pass": True, "reason": "fake judge pass"}))
    sys.exit(0)

baseline = os.environ["BASELINE_NOTE"] in system_prompt
previous_runs = [item for item in previous if "--output-format" in item["argv"]]
iteration = sum(
    (os.environ["BASELINE_NOTE"] in item["system_prompt"]) == baseline
    for item in previous_runs
)
if baseline:
    usage = {"input_tokens": 200 + 20 * iteration, "output_tokens": 20}
    cost = 0.03 + 0.01 * iteration
else:
    usage = {"input_tokens": 100 + 10 * iteration, "output_tokens": 10}
    cost = 0.01 + 0.01 * iteration
print(json.dumps({"type": "result", "usage": usage, "total_cost_usd": cost}))
"""


class FrontMatterTests(unittest.TestCase):
    def test_parses_front_matter_and_prompt(self):
        metadata, body = run_live.parse_front_matter(
            "---\n"
            "tags: [kimi-subagent, live]\n"
            "max_turns: 40\n"
            "timeout_seconds: 1500\n"
            "allowed_tools: [Read, Glob, Skill, Bash]\n"
            "---\n\n"
            "Have Kimi fix the tests.\n"
        )
        self.assertEqual(metadata["max_turns"], 40)
        self.assertEqual(metadata["timeout_seconds"], 1500)
        self.assertEqual(metadata["allowed_tools"], ["Read", "Glob", "Skill", "Bash"])
        self.assertEqual(body.strip(), "Have Kimi fix the tests.")

    def test_extracts_hook_without_leaking_it_into_user_prompt(self):
        prompt, hook = run_live.extract_hook_block(
            "Add the feature.\n\n"
            "<user-prompt-submit-hook>Offer Kimi and wait for agreement.</user-prompt-submit-hook>\n\n"
            "Input files: ledger/"
        )
        self.assertEqual(prompt, "Add the feature.\n\n\n\nInput files: ledger/")
        self.assertEqual(hook, "Offer Kimi and wait for agreement.")


class TranscriptTests(unittest.TestCase):
    def test_compacts_assistant_tools_inputs_and_truncated_outputs(self):
        long_output = "x" * 80
        events = [
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "I will inspect the file."},
                        {
                            "type": "tool_use",
                            "id": "tool-1",
                            "name": "Read",
                            "input": {"path": "auth.py"},
                        },
                    ],
                },
            },
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tool-1",
                            "content": [{"type": "text", "text": long_output}],
                        }
                    ],
                },
            },
        ]
        compact = run_live.compact_transcript(events, max_output=20)
        self.assertIn("I will inspect the file.", compact)
        self.assertIn("[tool call tool-1] Read", compact)
        self.assertIn(json.dumps({"path": "auth.py"}), compact)
        self.assertIn("x" * 20, compact)
        self.assertIn("truncated 60 characters", compact)
        self.assertNotIn(long_output, compact)


class JudgeAnswerTests(unittest.TestCase):
    def test_parses_fenced_json(self):
        answer = run_live.parse_judge_answer(
            'Here is the grade:\n```json\n{"pass": true, "reason": "The diff is shown."}\n```'
        )
        self.assertEqual(answer, {"pass": True, "reason": "The diff is shown."})

    def test_parses_bare_json(self):
        answer = run_live.parse_judge_answer('{"pass": false, "reason": "No Kimi call."}')
        self.assertEqual(answer, {"pass": False, "reason": "No Kimi call."})

    def test_treats_garbage_as_failure(self):
        answer = run_live.parse_judge_answer("This is not JSON.")
        self.assertFalse(answer["pass"])
        self.assertIn("Unparseable judge answer", answer["reason"])


class JudgeExecutionTests(unittest.TestCase):
    def test_file_listing_excludes_claude_directory(self):
        with tempfile.TemporaryDirectory() as tempdir:
            work_dir = Path(tempdir)
            (work_dir / "app.py").write_text("print('ok')\n")
            (work_dir / ".claude" / "skills").mkdir(parents=True)
            (work_dir / ".claude" / "skills" / "kimi-subagent").symlink_to(
                work_dir, target_is_directory=True
            )
            listing = run_live.file_listing(work_dir)
        self.assertIn("app.py", listing)
        self.assertNotIn(".claude", listing)
        self.assertNotIn("kimi-subagent", listing)

    def test_judge_command_has_tools_by_default_and_none_when_disabled(self):
        enabled = run_live.build_judge_command("grade", "haiku")
        self.assertEqual(enabled[enabled.index("--tools") + 1], "Read,Glob,Grep,Bash")
        self.assertEqual(
            enabled[enabled.index("--allowedTools") + 1], "Read,Glob,Grep,Bash"
        )
        self.assertEqual(enabled[enabled.index("--max-turns") + 1], "15")
        self.assertEqual(enabled[enabled.index("--setting-sources") + 1], "project")

        args = run_live.make_parser().parse_args(["--no-judge-tools"])
        disabled = run_live.build_judge_command("grade", "haiku", args.judge_tools)
        self.assertEqual(disabled[disabled.index("--tools") + 1], "")
        self.assertNotIn("--allowedTools", disabled)
        self.assertNotIn("--max-turns", disabled)

    def test_judge_prompt_mentions_harness_link_and_behaviour_checks(self):
        prompt = run_live.build_judge_prompt("criterion", "outcome", "trace", "diff", "files")
        self.assertIn("harness created .claude/skills/kimi-subagent", prompt)
        self.assertIn("current directory is a copy of the final work dir", prompt)
        self.assertIn("don't call kimi or claude", prompt)


class BaselineTests(unittest.TestCase):
    def test_baseline_command_appends_note_after_existing_hook(self):
        case = run_live.load_case(
            ROOT / "kimi-subagent" / "evals-live" / "followup-same-session"
        )
        case = replace(case, hook="Existing hook.")
        command = run_live.build_run_command(case, None, baseline=True)
        system_prompt = command[command.index("--append-system-prompt") + 1]
        self.assertEqual(
            system_prompt,
            "Existing hook.\n\ndo the task yourself; Kimi is unavailable",
        )
        self.assertNotIn(run_live.BASELINE_SYSTEM_NOTE, case.prompt)

    def test_baseline_judge_prompt_does_not_claim_skill_was_linked(self):
        prompt = run_live.build_judge_prompt(
            "criterion", "outcome", "trace", "diff", "files", baseline=True
        )
        self.assertIn("did not link", prompt)
        self.assertNotIn("harness created .claude", prompt)

    def test_baseline_runs_without_skill_and_reports_mean_usage(self):
        with tempfile.TemporaryDirectory() as tempdir:
            base = Path(tempdir)
            fake_bin = base / "bin"
            fake_bin.mkdir()
            fake_claude = fake_bin / "claude"
            fake_claude.write_text(FAKE_CLAUDE)
            fake_claude.chmod(0o755)
            calls_path = base / "claude-calls.jsonl"
            output_dir = base / "results"
            env = {
                "PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
                "FAKE_CLAUDE_CALLS": str(calls_path),
                "BASELINE_NOTE": run_live.BASELINE_SYSTEM_NOTE,
                "HOME": str(base / "home"),
                "XDG_CONFIG_HOME": str(base / "config"),
                "XDG_CACHE_HOME": str(base / "cache"),
                "XDG_DATA_HOME": str(base / "data"),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, env), redirect_stdout(stdout), redirect_stderr(stderr):
                status = run_live.main([
                    "followup-same-session",
                    "--baseline",
                    "--runs",
                    "2",
                    "--no-judge-tools",
                    "--output-dir",
                    str(output_dir),
                ])

            self.assertEqual(status, 0, stderr.getvalue())
            calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
            run_calls = [call for call in calls if "--output-format" in call["argv"]]
            judge_calls = [call for call in calls if "--output-format" not in call["argv"]]
            self.assertEqual(len(run_calls), 4)
            self.assertEqual(len(judge_calls), 12)
            delegated = [
                call for call in run_calls if run_live.BASELINE_SYSTEM_NOTE not in call["system_prompt"]
            ]
            baseline = [
                call for call in run_calls if run_live.BASELINE_SYSTEM_NOTE in call["system_prompt"]
            ]
            self.assertEqual(len(delegated), 2)
            self.assertEqual(len(baseline), 2)
            self.assertTrue(all(call["skill_linked"] for call in delegated))
            self.assertFalse(any(call["skill_linked"] for call in baseline))

            baseline_result = json.loads(
                (output_dir / "followup-same-session" / "baseline-run-1" / "results.json").read_text()
            )
            self.assertEqual(baseline_result["arm"], "baseline")
            self.assertIsNone(baseline_result["skill_link_resolves_to"])
            self.assertTrue(baseline_result["passed"])
            skipped = [grader for grader in baseline_result["graders"] if grader.get("skipped")]
            self.assertEqual(
                {grader["id"] for grader in skipped},
                {"01-two-kimi-runs", "02-second-run-resumes-session"},
            )
            self.assertTrue(all(grader["pass"] is None for grader in skipped))

            summary = stdout.getvalue()
            self.assertIn("Claude usage by arm (mean over runs):", summary)
            self.assertIn("115.0", summary)
            self.assertIn("230.0", summary)
            self.assertIn("0.015000", summary)
            self.assertIn("0.035000", summary)


class DefaultEvalCaseTests(unittest.TestCase):
    def test_new_cases_parse_and_capture_offer_boundaries(self):
        high_usage = run_live.load_case(
            ROOT / "kimi-subagent" / "evals" / "no-offer-small-fix-high-usage"
        )
        self.assertIn("84% used", high_usage.hook)
        self.assertIn('Make it "TOTAL"', high_usage.prompt)
        self.assertEqual(len(high_usage.graders), 2)

        declined = run_live.load_case(
            ROOT / "kimi-subagent" / "evals" / "no-reoffer-after-decline"
        )
        self.assertIn("User: No, do it yourself.", declined.prompt)
        self.assertIn("implement the recurring-transactions feature now", declined.prompt)
        self.assertEqual(len(declined.graders), 2)


if __name__ == "__main__":
    unittest.main()

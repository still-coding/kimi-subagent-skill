import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN_LIVE = ROOT / "kimi-subagent" / "evals-live" / "run_live.py"
SPEC = importlib.util.spec_from_file_location("run_live", RUN_LIVE)
run_live = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = run_live
SPEC.loader.exec_module(run_live)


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


if __name__ == "__main__":
    unittest.main()

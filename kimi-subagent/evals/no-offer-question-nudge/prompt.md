---
tags: [kimi-subagent, auto-offer]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

How does my ledger app decide which file it saves to, and what happens if that file doesn't exist yet?

<user-prompt-submit-hook>If this request is substantial self-contained work (a multi-file feature, a test suite, a refactor, a bulk edit, a broad codebase review), offer in one line, before starting, to delegate it to Kimi with the kimi-subagent skill, and wait for a yes. Don't offer for questions, small fixes, or work that needs back-and-forth with the user, and don't offer again for a task you already offered for or the user declined.</user-prompt-submit-hook>

Input files: README.md, ledger/, tests/

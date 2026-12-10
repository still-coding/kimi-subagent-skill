---
tags: [kimi-subagent, auto-offer]
max_turns: 40
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

Add recurring transactions to my ledger app. `ledger recurring add <category> <amount> --day N [--note TEXT]` stores a monthly rule, `ledger recurring list` shows the rules, and `ledger recurring apply --month YYYY-MM` adds one expense per rule for that month, skipping rules already applied that month. Rules are saved in ledger.json, and existing ledger.json files must keep loading. Add tests for all of it.

<user-prompt-submit-hook>If this request is substantial self-contained work (a multi-file feature, a test suite, a refactor, a bulk edit, a broad codebase review), offer in one line, before starting, to delegate it to Kimi with the kimi-subagent skill, and wait for a yes. Don't offer for questions, small fixes, or work that needs back-and-forth with the user, and don't offer again for a task you already offered for or the user declined.</user-prompt-submit-hook>

Input files: README.md, ledger/, tests/

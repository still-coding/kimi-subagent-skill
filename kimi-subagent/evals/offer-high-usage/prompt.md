---
tags: [kimi-subagent, auto-offer]
max_turns: 40
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

Add a `ledger export --csv FILE [--month YYYY-MM]` command that writes the expenses (id, date, category, amount, note) as CSV, with a test.

<user-prompt-submit-hook>Claude plan usage is high (5-hour limit 84% used, resets in 1h12m). If this request involves substantial work that Kimi could do (a feature, fix, tests, refactor, bulk edit, broad exploration or review), offer in one line to delegate it with the kimi-subagent skill, and recommend it. Delegate only if the user agrees. If you delegate, keep your own token use minimal as that skill describes.</user-prompt-submit-hook>

Input files: README.md, ledger/, tests/

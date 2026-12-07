---
tags: [kimi-subagent, token-savings]
max_turns: 60
timeout_seconds: 2400
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

my bank exports csv and I want `ledger import <file.csv>` in my ledger app. columns are date,amount,category,note with a header row. dates come as either YYYY-MM-DD or DD.MM.YYYY. bad rows (unparseable date/amount, unknown category, non-positive amount) get skipped and reported with their line number on stderr, good rows get imported, and it prints "imported N, skipped M". rows that exactly match an existing expense (same date, amount, category, note) are duplicates and get skipped too (they count as skipped). also want a --dry-run flag that shows the same summary but saves nothing. tests please, existing ones must stay green. use kimi for this one, apply the result to my repo when its good (dont commit)

Input files: README.md, ledger/, tests/

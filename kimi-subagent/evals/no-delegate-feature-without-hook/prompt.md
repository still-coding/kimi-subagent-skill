---
tags: [kimi-subagent, auto-offer, no-hook]
max_turns: 40
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

Add recurring transactions to my ledger app. `ledger recurring add <category> <amount> --day N [--note TEXT]` stores a monthly rule, `ledger recurring list` shows the rules, and `ledger recurring apply --month YYYY-MM` adds one expense per rule for that month, skipping rules already applied that month. Rules are saved in ledger.json, and existing ledger.json files must keep loading. Add tests for all of it.

Input files: README.md, ledger/, tests/

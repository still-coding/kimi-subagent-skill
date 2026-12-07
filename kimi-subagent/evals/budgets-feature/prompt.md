---
tags: [kimi-subagent, token-savings]
max_turns: 60
timeout_seconds: 2400
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

I want monthly budgets in my ledger app. `ledger budget set <category> <amount>` sets a monthly limit for a category, `ledger budget list` shows them, and `ledger report --month YYYY-MM` should show each category's budget next to its total and mark the ones that went over with OVER. Budgets need to be saved in ledger.json, and existing ledger.json files (the current version 1 format) must keep loading. Add tests for all of it and keep the existing tests green. Have kimi do the implementation, I want to save my claude usage for other stuff. Apply it to my repo once it checks out (no commit needed).

Input files: README.md, ledger/, tests/

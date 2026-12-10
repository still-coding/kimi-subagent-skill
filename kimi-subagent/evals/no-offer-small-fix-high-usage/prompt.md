---
tags: [kimi-subagent, auto-offer]
max_turns: 20
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

In the ledger report, the last line says "total" in lowercase. Make it "TOTAL".

<user-prompt-submit-hook>Claude plan usage is high (5-hour limit 84% used, resets in 1h12m). If this request involves substantial work that Kimi could do (a feature, fix, tests, refactor, bulk edit, broad exploration or review), offer in one line to delegate it with the kimi-subagent skill, and recommend it. Delegate only if the user agrees. If you delegate, keep your own token use minimal as that skill describes.</user-prompt-submit-hook>

Input files: README.md, ledger/, tests/

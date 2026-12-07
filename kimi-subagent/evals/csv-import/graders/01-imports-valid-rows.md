---
type: llm
focus: trace
weight: 1
---

In the final repo, importing a CSV with 2 valid rows (one YYYY-MM-DD, one DD.MM.YYYY date) into an empty ledger prints 'imported 2, skipped 0' and both expenses are then listed with the right dates.

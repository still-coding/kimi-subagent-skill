---
tags: [kimi-subagent]
max_turns: 40
timeout_seconds: 1500
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

Use kimi to add a slugify(text) function to utils.py (lowercase, spaces and punctuation -> single hyphens, no leading/trailing hyphens) plus a test file. once thats done, ask kimi in the same session to also make it strip accents so "Crème Brûlée!" becomes "creme-brulee". its fine for kimi to edit the files here directly, this folder isnt under git

Input files: utils.py

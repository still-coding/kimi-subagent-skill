# Kimi Code CLI reference (v2.9.x)

Sources: https://moonshotai.github.io/kimi-code/ (docs; `llms-full.txt` has everything), https://github.com/MoonshotAI/kimi-code, and `kimi --help` and the installed binary. The older Python `kimi-cli` (moonshotai.github.io/kimi-cli, v1.x) is archived, and its flags (`--print`, `--quiet`, `--thinking`, `-w` as work-dir) **do not apply**.

## Contents
1. Headless prompt mode
2. stream-json format
3. Models, thinking and effort
4. Sessions
5. Worktrees and directories
6. Agent profiles
7. Config, files and env vars
8. Skills, MCP, ACP

## 1. Headless prompt mode
- `kimi -p "<prompt>"` runs one turn non-interactively. The prompt goes **only as an argument**: there's no stdin input, and Linux caps a single argument at 128 KiB.
- `--output-format text|stream-json`. In text mode the reply goes to stdout, while thinking and the resume hint go to stderr.
- Permission is forced to `auto`: everything runs with no approval. `deny` rules in `[permission]` still apply. `-p` cannot be combined with `--yolo`, `--auto` or `--plan`.
- Exit codes: `0` ok · `1` bad arguments, auth, or a failed turn · `4` session held by another process.
- The working directory is the process cwd; there's no `--work-dir` flag.
- Other flags: `-m <alias>`, `--add-dir <dir>` (repeatable), `--agent <name>` / `--agent-file <path>` (new sessions only), `--skills-dir <dir>` (replaces auto-discovery), `-S/--session [id]`, `-r/--resume [id]` (hidden alias), `-c/--continue`, `-w/--worktree [name]`, `--worktree-base <ref>`.

## 2. stream-json format (one JSON object per stdout line)
```json
{"role":"meta","type":"system.version","version":"2.9.0"}
{"role":"assistant","tool_calls":[{"type":"function","id":"tool_x","function":{"name":"Read","arguments":"{\"path\":\"a.py\"}"}}]}
{"role":"tool","tool_call_id":"tool_x","content":"1\t..."}
{"role":"meta","type":"turn.step.retrying","failed_attempt":1,"next_attempt":2,"max_attempts":10,"delay_ms":2000,"error_name":"...","error_message":"...","status_code":429}
{"role":"assistant","content":"final answer"}
{"role":"meta","type":"session.resume_hint","session_id":"session_<uuid>","command":"kimi -r session_<uuid>","content":"..."}
```
- The final answer is the last `assistant` line with `content` and no `tool_calls`.
- Failed turns print **no** resume hint and no error JSON. The cause is in the session's `wire.jsonl`, in the `turn.ended` event's `.error.{name,code,message}` (`name` is not present on every error). `kimi_run.py` reports `quota_exhausted` when the name, code or message contains `QuotaExhausted`/`quota`, and for HTTP 429 with usage-limit, plan-limit or insufficient-credit wording. It does not classify a generic HTTP 429 as quota exhaustion.
- stream-json carries no token usage. Sum the `usage.record` events in `wire.jsonl` (fields `inputOther`, `output`, `inputCacheRead`, `inputCacheCreation`; one event per step).

## 3. Models, thinking and effort
- Aliases live in `[models."kimi-code/<name>"]` in `config.toml`, and `kimi login` fills them in. Typical names in late 2026: `kimi-for-coding` (1M context), `k3`, `k3-256k`, `k3.1-pro`, `k3.1-pro-highspeed`, `kimi-for-coding-highspeed`. Access depends on the plan.
- Model keys: `provider`, `model`, `max_context_size`, `capabilities` (`thinking`, `always_thinking`, `image_in`, `video_in`, `tool_use`, …), `support_efforts`, `default_effort`, `display_name`.
- `[thinking] enabled, effort (low|medium|high|xhigh|max), keep`.
- **Per-call effort:** env `KIMI_MODEL_THINKING_EFFORT=<low|high|max>` maps to `thinking.forcedEffort`. It's applied at request time for `kimi`-type providers. `profile.bind` in `wire.jsonl` still logs the model's default effort.
- There's no `--effort` or `--thinking` flag in 2.x.
- Other `KIMI_MODEL_*` env vars (`NAME`, `BASE_URL`, `API_KEY`, `PROVIDER_TYPE`, `MAX_CONTEXT_SIZE`, `TEMPERATURE`, …) build a temporary model in memory.

## 4. Sessions
- Storage is `~/.kimi-code/sessions/wd_<dirname>_<hash>/session_<uuid>/`:
  - `state.json` (`cwd`, `createdAt`, `lastTurnReason`, …)
  - `agents/<main|subagentId>/wire.jsonl`
- A follow-up is `kimi -S <id> -p "..."`. The session resumes in its recorded cwd, even from another directory. `-c` continues the latest session for the cwd.
- `kimi session list [--cwd P | --all] [--json] [--limit n]`, `kimi export [id] -o x.zip`, `kimi fork [id]`, `kimi vis [id]` (browser trace viewer).

## 5. Worktrees and directories
- `kimi -w [name]` creates `~/.kimi-code/worktrees/wd_<repo>_<hash>/<name>` in detached HEAD from HEAD (or `--worktree-base`), then runs there. It prints `Worktree: <path>` to stderr. Uncommitted changes in the main checkout stay behind. Git repos only.
- `kimi_run.py --mode write` instead runs `git worktree add --detach` itself, then starts `kimi` from that directory without `-w`. This lets it link already-installed, gitignored dependency directories before the run; the reported path and cleanup stay the same.
- To clean up: `git -C <repo> worktree remove --force <path>`.
- `--add-dir` widens the workspace scope. `.kimi-code/local.toml` takes `[workspace] additional_dir`.

## 6. Agent profiles (`--agent-file x.md`)
```markdown
---
name: reviewer            # optional, kebab-case
description: ...          # required
whenToUse: ...            # optional
tools: [Read, Grep]       # allowlist; omit or "*" = all
disallowedTools: [Bash]   # denylist applied after tools
subagents: [explore]      # delegation allowlist
---
${base_prompt}
Extra instructions...
```
- Template variables: `${base_prompt} ${agents_md} ${skills} ${cwd} ${cwd_listing} ${os} ${shell} ${now} ${additional_dirs_info} ${plugin_sections}`.
- There's no per-agent `model` field.
- Built-in subagents: `coder`, `explore` (read-only), `plan`.
- Kimi's tool names: Agent, AgentSwarm, Bash, Edit, Write, Read, Glob, Grep, ReadMediaFile, FetchURL, WebSearch, TodoList, Skill, TaskList, TaskOutput, TaskStop, CronCreate, CronDelete, CronList, CreateGoal, GetGoal, UpdateGoal, SetGoalBudget, AskUserQuestion, ExitPlanMode, select_tools.

## 7. Config, files and env vars
- `~/.kimi-code/config.toml` (move it with `KIMI_CODE_HOME`); check it with `kimi doctor config`.
- Top-level keys: `default_model`, `default_permission_mode` (`manual|yolo|auto`), `default_plan_mode`, `merge_all_available_skills`, `extra_skill_dirs`, `extra_agent_dirs`, `telemetry`.
- Tables: `[loop_control] max_steps_per_turn` (0 means unlimited) and `max_attempts_per_step` (10); `[task]` (background tasks, `print_background_mode`); `[subagent]`; `[permission]` with `[[permission.rules]] decision/pattern/scope/reason`; `[[hooks]]`; `[mcp]`; `[services.moonshot_search|moonshot_fetch]`.
- Env vars: `KIMI_LOOP_MAX_STEPS_PER_TURN`, `KIMI_LOOP_MAX_ATTEMPTS_PER_STEP`, `KIMI_SUBAGENT_TIMEOUT_MS`, `KIMI_CODE_TRUST_WORKSPACE`, `KIMI_CODE_DANGEROUS_COMMAND_GUARD`, `KIMI_DISABLE_TELEMETRY`, `KIMI_MCP_TOOL_TIMEOUT_MS`.
- `KIMI_CODE_SESSION_ID` and `KIMI_CODE_WORKSPACE_ID` are set for Kimi's Bash children.
- Instruction files: `AGENTS.md` (project), `.kimi-code/AGENTS.md`, `~/.kimi-code/AGENTS.md`, `~/.kimi-code/SYSTEM.md`.
- Project trust: `kimi_run.py` sets `KIMI_CODE_TRUST_WORKSPACE=0` by default and `1` with `--trust-project-config`. It also refuses to launch Kimi when `.kimi-code/` is a directory in the effective working directory or Git repository root unless that flag is present. These two actions by the wrapper are guaranteed; no claim is made that trust disabled makes an explicitly loaded project file safe.
- The installed CLI's `kimi --help` exposes no MCP-config path or disable flag. The environment variable is documented only by name in this reference, so its exact coverage of every project config, hook and MCP load path is **assumed, not verified**. The pre-launch `.kimi-code/` refusal is therefore the conservative boundary for untrusted repositories. User-level config/hooks/MCP remain trusted, and `--trust-project-config`, custom agent files and `--kimi-skills` are explicit opt-ins outside that boundary.

## 8. Skills, MCP, ACP
- Skills are auto-discovered from `.kimi-code/skills`, `.claude/skills`, `.codex/skills` and `.agents/skills` (user and project). `--skills-dir` replaces that discovery.
- MCP: `~/.kimi-code/mcp.json` and `.kimi-code/mcp.json` use the `{"mcpServers": {...}}` format (stdio `command/args/env`, or `url/headers`). Tools are named `mcp__<server>__<tool>`.
- `kimi acp` runs an Agent Client Protocol server over stdio, for IDEs such as Zed.
- `kimi web` starts the local web UI.

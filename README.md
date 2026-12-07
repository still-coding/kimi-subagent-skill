# kimi-subagent: use Kimi Code CLI as a subagent from Claude Code

A [Claude Code](https://claude.com/claude-code) skill that lets Claude delegate work to [Kimi Code CLI](https://github.com/MoonshotAI/kimi-code) (`kimi`, Moonshot AI's coding agent). Claude writes a self-contained brief, runs `kimi` headless, and gets back a compact result: Kimi's final answer, its session id for follow-ups, token usage, the tools it used, and the files it changed.

Typical uses:
- **Second opinions.** Ask for a code review, a security review or a design critique from a different model family.
- **Parallel or offloaded coding.** Kimi works on a feature, bug fix, tests or a refactor in an isolated git worktree while Claude does something else.
- **Bulk or mechanical work.** Keep repetitive edits out of Claude's context window.
- **Very large inputs.** `kimi-for-coding` has a 1M-token context window.

Just ask: *"have kimi fix the failing tests"*, *"get a second opinion from kimi on auth.py"*, *"let kimi write the migration while you do the API"*.

## How it works

| Piece | What it does |
|---|---|
| `kimi-subagent/SKILL.md` | Tells Claude when to delegate, how to write a brief, which model and effort to pick, the safety rules, and how to review and merge Kimi's work |
| `kimi-subagent/scripts/kimi_land.py` | Applies a Kimi worktree to your checkout as uncommitted changes, leaves out junk, and removes the worktree (`--check`, `--discard`) |
| `kimi-subagent/scripts/kimi_run.py` | Wrapper (stdlib Python) around `kimi -p --output-format stream-json`: picks the model and effort, isolates writes, parses the stream, finds token usage and errors in Kimi's session log, and prints a summary |
| `kimi-subagent/agents/readonly.md` | Kimi agent profile without Write, Edit or Bash, used for read-only reviews |
| `kimi-subagent/references/workflow.md` | Merging a worktree, follow-ups, parallel runs, troubleshooting (read only when needed) |
| `kimi-subagent/references/kimi-cli.md` | Condensed Kimi Code CLI reference: flags, stream-json format, config, sessions |

The wrapper runs in one of two modes:
- **`--mode read`** (the default) runs Kimi in place with the read-only profile, so it can't modify anything.
- **`--mode write`** runs Kimi in a fresh **git worktree** (`kimi -w`). Your checkout stays untouched until Claude, or you, review the diff and apply it. In a directory that isn't a git repo it refuses unless you pass `--in-place`.

Kimi's headless mode auto-approves every action, so write mode always isolates it unless you opt out. The wrapper also hides your Claude skills from Kimi by default (`--skills-dir` set to an empty folder). Otherwise Kimi would try to follow them, including this one.

## Does it save Claude tokens?

Yes, but only when the task is big enough. On two multi-file features in a ~300-line app, with quality equal in every case (all objective checks passed):

| Task | Claude alone | Claude + Kimi (first draft of the skill) | Claude + Kimi (current) |
|---|---|---|---|
| budgets feature | 43.3k | 54.4k | 43.8k |
| CSV import | 46.9k | 65.4k | 48.4k |

These are Claude tokens only; Kimi's usage goes to your Kimi plan. Every Claude Code session has a fixed base of about 35k tokens, so tasks this small leave little to save. The first draft cost more because Claude read the whole codebase, then read Kimi's entire diff and re-ran its tests. The skill now tells Claude to write the brief without reading the code, make Kimi bring evidence, and check only the tests and the risky hunks.

Savings grow with tasks where Claude alone would spend hundreds of thousands of tokens exploring, editing and re-running tests. Delegation also keeps that work out of Claude's context window, and the review mode gives you a second model's opinion.

## Requirements

- Kimi Code CLI **2.9+**, logged in:
  ```bash
  curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash   # or: npm i -g @moonshot-ai/kimi-code
  kimi login
  ```
  This is the new TypeScript `kimi-code`. The archived Python `kimi-cli` 1.x has different flags and won't work.
- Python 3.9+ and git.
- Claude Code, or any agent that loads `SKILL.md` skills.

## Install

```bash
git clone https://github.com/still-coding/kimi-subagent-skill.git
cd kimi-subagent-skill
./install.sh            # symlinks the skill into ~/.claude/skills/kimi-subagent
```

Other options:
- `./install.sh --copy` copies the files instead of symlinking (symlinks let `git pull` update the skill).
- `./install.sh --project /path/to/repo` installs into `/path/to/repo/.claude/skills/`, for that project only.
- To install manually, copy or symlink the `kimi-subagent/` folder into `~/.claude/skills/`.

Restart Claude Code, or start a new session, and check that the skill shows up under `/skills`.

To uninstall: `rm ~/.claude/skills/kimi-subagent`.

## Using the wrapper directly

```bash
K=~/.claude/skills/kimi-subagent/scripts/kimi_run.py

python3 $K --mode read  --cwd ~/code/app -p "Review src/auth.py for security issues. Cite path:line."
python3 $K --mode write --cwd ~/code/app -m k3.1-pro -e high -f brief.md
python3 $K --session session_<id> -p "Also cover the empty-cart case."   # follow-up, same context and worktree
python3 $K --help

L=~/.claude/skills/kimi-subagent/scripts/kimi_land.py
python3 $L <worktree> --check    # does Kimi's change still apply cleanly?
python3 $L <worktree>            # apply it uncommitted and remove the worktree
```

Example output:

```
status: ok (exit 0) in 23.0s
session: session_61d8…  model: kimi-code/k3  effort: low  mode: write
tokens: in=1809 cached=78598 out=508
tools: Bashx3, Writex2, Readx1
worktree: ~/.kimi-code/worktrees/wd_app_…/kimi-20261207-221846
changes:
   M calc.py
  ?? test_calc.py
logs: /tmp/kimi-runs/20261207-221846-282059  (transcript.jsonl, final.md, result.json)
--- final answer ---
Fixed add() …
```

### Models and effort

Pass `-m <alias>` (the `kimi-code/` prefix is optional) and `-e low|high|max`. Effort is applied through `KIMI_MODEL_THINKING_EFFORT`. The defaults are `k3.1-pro` at `high`; override them with the `KIMI_RUN_MODEL` and `KIMI_RUN_EFFORT` environment variables. The available aliases depend on your Kimi plan; look under `[models.…]` in `~/.kimi-code/config.toml`. Some plans can't use the `*-highspeed` models, and the wrapper reports the provider's error when a model is refused.

## Evals

`kimi-subagent/evals/` holds five test cases in the `claude plugin eval` format:
- `delegate-bugfix-worktree`: a bug fix in a worktree, with the diff shown before anything lands
- `readonly-security-review`: a second-opinion review where Kimi is technically unable to write
- `followup-same-session`: two turns in one Kimi session
- `budgets-feature` and `csv-import`: multi-file features on a small app, used to compare Claude's token cost when delegating against doing the work itself

To run them:

```bash
cd kimi-subagent && claude plugin eval . --allow-tools Write,Edit,Bash --scaffold
```

These cases make real, billed calls to both Claude and Kimi.

## License

MIT

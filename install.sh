#!/usr/bin/env bash
# Install the kimi-subagent skill for Claude Code.
#   ./install.sh                     symlink into ~/.claude/skills (default)
#   ./install.sh --copy              copy instead of symlink
#   ./install.sh --project <repo>    install into <repo>/.claude/skills
#   ./install.sh --usage-hook        also add the usage status line + prompt hook to ~/.claude/settings.json
#   ./install.sh --remove-usage-hook remove them again (and nothing else)
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)/kimi-subagent"
DEST_ROOT="$HOME/.claude/skills"
MODE=link
USAGE=

while [ $# -gt 0 ]; do
  case "$1" in
    --copy) MODE=copy ;;
    --project) shift; DEST_ROOT="$(cd "${1:?--project needs a path}" && pwd)/.claude/skills" ;;
    --usage-hook) USAGE=install ;;
    --remove-usage-hook) USAGE=uninstall ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

DEST="$DEST_ROOT/kimi-subagent"
mkdir -p "$DEST_ROOT"

if [ "$USAGE" = uninstall ]; then
  python3 "$SRC/scripts/setup_usage_hook.py" uninstall; exit 0
fi

usage_hook() {
  if [ "$USAGE" = install ]; then
    echo
    python3 "$SRC/scripts/setup_usage_hook.py" install --scripts "$DEST/scripts"
  fi
}

if [ -e "$DEST" ] || [ -L "$DEST" ]; then
  if [ -L "$DEST" ] && [ "$(readlink -f "$DEST")" = "$SRC" ]; then
    echo "already installed: $DEST -> $SRC"; usage_hook; exit 0
  fi
  if [ "$USAGE" = install ] && [ -f "$DEST/scripts/usage_hook.py" ]; then
    echo "skill already at $DEST"; usage_hook; exit 0
  fi
  echo "error: $DEST already exists; remove it first" >&2; exit 1
fi

if [ "$MODE" = link ]; then
  ln -s "$SRC" "$DEST"
  echo "linked $DEST -> $SRC"
else
  mkdir -p "$DEST"
  (cd "$SRC" && tar --exclude=evals -cf - .) | (cd "$DEST" && tar -xf -)
  echo "copied skill to $DEST"
fi
chmod +x "$SRC/scripts/kimi_run.py" 2>/dev/null || true

if ! command -v kimi >/dev/null 2>&1; then
  echo
  echo "note: 'kimi' is not on PATH. Install Kimi Code CLI and log in:"
  echo "  curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash && kimi login"
elif ! kimi --version 2>/dev/null | grep -qE '^([2-9]|[1-9][0-9])\.'; then
  echo
  echo "warning: kimi $(kimi --version 2>/dev/null) found; this skill needs Kimi Code CLI 2.9+ (not the legacy Python kimi-cli)."
fi
usage_hook
echo "Restart Claude Code (or start a new session) to pick up the skill."

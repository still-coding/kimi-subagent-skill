#!/usr/bin/env bash
# Install the kimi-subagent skill for Claude Code.
#   ./install.sh                     symlink into ~/.claude/skills (default)
#   ./install.sh --copy              copy instead of symlink
#   ./install.sh --project <repo>    install into <repo>/.claude/skills
#   ./install.sh --usage-hook        also add the usage status line + prompt hook to ~/.claude/settings.json
#   ./install.sh --remove-usage-hook remove them again (and nothing else)
#   ./install.sh --auto-update [URL] clone a signed-tag install and register its SessionStart hook
#   ./install.sh --signer <line|file> pin SSH allowed_signers for --auto-update
#   ./install.sh --remove-auto-update remove only the auto-update SessionStart hook
#   ./install.sh --force             replace an existing skill installation
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)/kimi-subagent"
DEST_ROOT="$HOME/.claude/skills"
MODE=link
USAGE=
UPDATE=
UPDATE_URL=
SIGNER=
FORCE=

while [ $# -gt 0 ]; do
  case "$1" in
    --copy) MODE=copy ;;
    --project) shift; DEST_ROOT="$(cd "${1:?--project needs a path}" && pwd)/.claude/skills" ;;
    --usage-hook) USAGE=install ;;
    --remove-usage-hook) USAGE=uninstall ;;
    --auto-update)
      UPDATE=install
      if [ $# -gt 1 ] && [[ "$2" != --* ]]; then
        shift
        UPDATE_URL="$1"
      fi
      ;;
    --signer) shift; SIGNER="${1:?--signer needs an allowed_signers line or file}" ;;
    --remove-auto-update) UPDATE=uninstall ;;
    --force) FORCE=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ "$UPDATE" = uninstall ]; then
  python3 "$SRC/scripts/setup_usage_hook.py" uninstall-update
  exit 0
fi

DEST="$DEST_ROOT/kimi-subagent"
mkdir -p "$DEST_ROOT"

if [ "$USAGE" = uninstall ]; then
  python3 "$SRC/scripts/setup_usage_hook.py" uninstall; exit 0
fi

if [ "$UPDATE" = install ]; then
  REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"
  CLONE="${XDG_DATA_HOME:-$HOME/.local/share}/kimi-subagent-skill"
  SIGNERS="${XDG_CONFIG_HOME:-$HOME/.config}/kimi-subagent/allowed_signers"
  TRUSTED_DEFAULT=
  if [ -n "$SIGNER" ]; then
    mkdir -p "$(dirname "$SIGNERS")"
    SIGNERS_TMP="$SIGNERS.tmp.$$"
    if [ -f "$SIGNER" ]; then
      cp "$SIGNER" "$SIGNERS_TMP"
    else
      printf '%s\n' "$SIGNER" > "$SIGNERS_TMP"
    fi
    mv "$SIGNERS_TMP" "$SIGNERS"
  elif [ ! -f "$SIGNERS" ]; then
    DEFAULT_SIGNERS="$REPO_ROOT/ALLOWED_SIGNERS"
    if [ -f "$DEFAULT_SIGNERS" ]; then
      mkdir -p "$(dirname "$SIGNERS")"
      cp "$DEFAULT_SIGNERS" "$SIGNERS"
      TRUSTED_DEFAULT=1
    fi
  fi
  if [ ! -f "$SIGNERS" ] || ! grep -qE '^[[:space:]]*[^#[:space:]]' "$SIGNERS"; then
    echo "error: no trusted signer: pass --signer or fill ALLOWED_SIGNERS" >&2
    exit 1
  fi
  if [ "$TRUSTED_DEFAULT" = 1 ]; then
    echo "Trusted signer(s) on first use; pinned at $SIGNERS:"
    while IFS= read -r line; do printf '  %s\n' "$line"; done < "$SIGNERS"
  fi

  if [ -z "$UPDATE_URL" ]; then
    UPDATE_URL="$(git -C "$REPO_ROOT" remote get-url origin 2>/dev/null || true)"
  fi
  if [ -z "$UPDATE_URL" ]; then
    UPDATE_URL="https://github.com/still-coding/kimi-subagent-skill.git"
  fi
  if [ -e "$CLONE" ]; then
    if [ ! -f "$CLONE/.kimi-skill-auto-update" ] || ! git -C "$CLONE" rev-parse --git-dir >/dev/null 2>&1; then
      echo "error: $CLONE already exists and is not an auto-update install" >&2
      exit 1
    fi
    echo "auto-update clone already exists: $CLONE"
    git -C "$CLONE" fetch --quiet --tags origin
  else
    mkdir -p "$(dirname "$CLONE")"
    git clone --no-checkout "$UPDATE_URL" "$CLONE"
    touch "$CLONE/.kimi-skill-auto-update"
  fi
  EXCLUDE="$CLONE/.git/info/exclude"
  mkdir -p "$(dirname "$EXCLUDE")"
  grep -qxF '.kimi-skill-auto-update' "$EXCLUDE" 2>/dev/null || \
    printf '\n.kimi-skill-auto-update\n' >> "$EXCLUDE"

  SELECTED_TAG=
  SELECTED_COMMIT=
  select_verified_tag() {
    local tag="$1" data object= object_type= header= key value tagged_version
    if ! data="$(git -C "$CLONE" cat-file tag "refs/tags/$tag" 2>/dev/null)"; then
      echo "skipping tag $tag: not an annotated tag" >&2
      return 1
    fi
    while IFS=' ' read -r key value; do
      [ -n "$key" ] || break
      case "$key" in
        object) object="$value" ;;
        type) object_type="$value" ;;
        tag) header="$value" ;;
      esac
    done <<< "$data"
    if [ "$header" != "$tag" ]; then
      echo "skipping tag $tag: mismatched tag header '${header:-missing}'" >&2
      return 1
    fi
    if [ "$object_type" != commit ] || [ -z "$object" ]; then
      echo "skipping tag $tag: tag object does not point directly to a commit" >&2
      return 1
    fi
    if ! git -C "$CLONE" -c "gpg.ssh.allowedSignersFile=$SIGNERS" \
      verify-tag "refs/tags/$tag" >/dev/null 2>&1; then
      echo "skipping unsigned or unverifiable tag: $tag" >&2
      return 1
    fi
    if tagged_version="$(git -C "$CLONE" show "$object:kimi-subagent/VERSION" 2>/dev/null)"; then
      if [ "$tagged_version" != "${tag#v}" ]; then
        echo "skipping tag $tag: kimi-subagent/VERSION does not match" >&2
        return 1
      fi
    fi
    SELECTED_TAG="$tag"
    SELECTED_COMMIT="$object"
  }
  while IFS= read -r tag; do
    [ -n "$tag" ] || continue
    if select_verified_tag "$tag"; then
      break
    fi
  done < <(git -C "$CLONE" tag --list 'v*' --sort=-version:refname)
  if [ -z "$SELECTED_TAG" ]; then
    echo "error: no verified v* tag found; refusing to install an unverified checkout" >&2
    exit 1
  fi
  git -C "$CLONE" checkout --quiet --detach "$SELECTED_COMMIT"
  echo "checked out verified tag: $SELECTED_TAG"

  SRC="$CLONE/kimi-subagent"
  if [ ! -d "$SRC" ]; then
    echo "error: verified tag $SELECTED_TAG does not contain kimi-subagent/" >&2
    exit 1
  fi
  MODE=link
fi

usage_hook() {
  if [ "$USAGE" = install ]; then
    echo
    python3 "$SRC/scripts/setup_usage_hook.py" install --scripts "$DEST/scripts"
  fi
}

update_hook() {
  if [ "$UPDATE" = install ]; then
    echo
    python3 "$SRC/scripts/setup_usage_hook.py" install-update --scripts "$DEST/scripts"
  fi
}

hooks() {
  usage_hook
  update_hook
}

if [ -e "$DEST" ] || [ -L "$DEST" ]; then
  if [ -L "$DEST" ] && [ "$(readlink -f "$DEST")" = "$SRC" ]; then
    echo "already installed: $DEST -> $SRC"; hooks; exit 0
  fi
  if [ "$USAGE" = install ] && [ "$UPDATE" != install ] && [ -f "$DEST/scripts/usage_hook.py" ]; then
    echo "skill already at $DEST"; hooks; exit 0
  fi
  if [ "$FORCE" = 1 ]; then
    rm -rf "$DEST"
  else
    echo "error: $DEST already exists; remove it first or use --force" >&2; exit 1
  fi
fi

if [ "$MODE" = link ]; then
  ln -s "$SRC" "$DEST"
  echo "linked $DEST -> $SRC"
else
  mkdir -p "$DEST"
  (cd "$SRC" && tar --exclude=evals --exclude=evals-live -cf - .) | (cd "$DEST" && tar -xf -)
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
hooks
echo "Restart Claude Code (or start a new session) to pick up the skill."

#!/usr/bin/env bash
# Cut a signed release of the kimi-subagent skill.
#   ./release.sh X.Y.Z          bump kimi-subagent/VERSION, date the changelog's "Unreleased" section,
#                               run the tests, commit "Release vX.Y.Z" and create a signed tag vX.Y.Z
#   ./release.sh X.Y.Z --push   also push main and the tag (auto-update installs pick it up)
# Needs: a clean tree on main, a non-empty "## Unreleased" section in CHANGELOG.md, and git set up
# to sign with a key listed in ALLOWED_SIGNERS (gpg.format ssh, user.signingkey).
set -euo pipefail
cd "$(dirname "$0")"

VERSION="${1:?usage: ./release.sh X.Y.Z [--push]}"
PUSH="${2:-}"
TAG="v$VERSION"
die() { echo "release: $*" >&2; exit 1; }

[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version must be X.Y.Z, got '$VERSION'"
[ -z "$PUSH" ] || [ "$PUSH" = --push ] || die "unknown option: $PUSH"
[ "$(git branch --show-current)" = main ] || die "not on main"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "uncommitted changes to tracked files"
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && die "tag $TAG already exists"

LATEST="$(git tag --list 'v*' --sort=-version:refname | head -1)"
if [ -n "$LATEST" ]; then
  NEWEST="$(printf '%s\n%s\n' "${LATEST#v}" "$VERSION" | sort -V | tail -1)"
  [ "$NEWEST" = "$VERSION" ] && [ "${LATEST#v}" != "$VERSION" ] || die "$VERSION is not newer than $LATEST"
fi

python3 - "$VERSION" <<'PY' || exit 1
import datetime, re, sys
from pathlib import Path
version = sys.argv[1]
log = Path("CHANGELOG.md")
text = log.read_text()
m = re.search(r"^## Unreleased\n(.*?)(?=^## |\Z)", text, re.S | re.M)
if not m or not m.group(1).strip():
    sys.exit("release: CHANGELOG.md needs a non-empty '## Unreleased' section")
today = datetime.date.today().isoformat()
log.write_text(text.replace("## Unreleased\n", f"## Unreleased\n\n## {version} - {today}\n", 1))
PY
printf '%s\n' "$VERSION" > kimi-subagent/VERSION

set +e
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -q 2>&1 | tail -3
TEST_STATUS=${PIPESTATUS[0]}
set -e
if [ "$TEST_STATUS" -ne 0 ]; then
  git checkout -- CHANGELOG.md kimi-subagent/VERSION
  die "tests failed; release reverted"
fi

git add CHANGELOG.md kimi-subagent/VERSION
git commit -q -m "Release $TAG"
RELEASE_COMMIT="$(git rev-parse HEAD)"
git tag -s "$TAG" -m "$TAG"
if ! git -c gpg.ssh.allowedSignersFile=ALLOWED_SIGNERS verify-tag "$TAG"; then
  git tag -d "$TAG" >/dev/null
  if [ "$(git rev-parse HEAD)" = "$RELEASE_COMMIT" ] && \
    [ "$(git log -1 --format=%s)" = "Release $TAG" ]; then
    git reset --hard HEAD~1
  else
    die "tag $TAG did not verify; tag deleted, but HEAD is no longer the release commit"
  fi
  die "tag $TAG does not verify against ALLOWED_SIGNERS; release reverted"
fi
echo "released $TAG at $(git rev-parse --short HEAD)"

if [ "$PUSH" = --push ]; then
  git push origin main "$TAG"
else
  echo "push it with: git push origin main $TAG"
fi

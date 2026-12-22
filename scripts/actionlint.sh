#!/usr/bin/env bash
# Check .github/workflows with a pinned actionlint (make workflow-lint).
#
# Downloads the release for Linux on x86-64 into this user's cache, outside the
# repository, and compares it with the checksum published with that release,
# which is written below. Does not use sudo and changes nothing else. actionlint
# also checks the shell commands when shellcheck is installed and runs.
set -euo pipefail

VERSION=1.7.12
SHA256=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIR="${XDG_CACHE_HOME:-$HOME/.cache}/provgate/actionlint-$VERSION"

if [ ! -x "$DIR/actionlint" ]; then
  mkdir -p "$DIR"
  WORK="$(mktemp -d -p "$DIR")"
  trap 'rm -rf "$WORK"' EXIT
  curl -fsSL -o "$WORK/release.tar.gz" \
    "https://github.com/rhysd/actionlint/releases/download/v$VERSION/actionlint_${VERSION}_linux_amd64.tar.gz"
  echo "$SHA256  $WORK/release.tar.gz" | sha256sum --check --quiet
  tar -xzf "$WORK/release.tar.gz" -C "$WORK" actionlint
  mv "$WORK/actionlint" "$DIR/actionlint"
fi
cd "$ROOT"
SHELL_CHECK=(-shellcheck=)
if shellcheck --version >/dev/null 2>&1; then
  SHELL_CHECK=()
else
  echo "shellcheck does not run here, so the shell commands in the workflows are not checked"
fi
"$DIR/actionlint" "${SHELL_CHECK[@]}" "$@"
echo "actionlint $VERSION: no problems"

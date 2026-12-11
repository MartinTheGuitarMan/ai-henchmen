#!/bin/sh
# Install the henchmen-scan pre-push hook in one or more repos: scripts/install_prepush_hook.sh <repo> [<repo>...]
# The hook lives in the repo's own (untracked) hooks folder; it is not committed and git config is not touched.
# Needs the ai-henchmen checkout this script sits in (its .venv provides henchmen-scan). An existing, different
# pre-push hook is left alone and reported.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
scan="$here/.venv/bin/henchmen-scan"
[ -x "$scan" ] || { echo "no $scan: run 'uv sync' in $here first" >&2; exit 1; }
[ $# -gt 0 ] || { echo "usage: $0 <repo> [<repo>...]" >&2; exit 2; }
for repo in "$@"; do
  hooks=$(git -C "$repo" rev-parse --path-format=absolute --git-path hooks) || { echo "skip $repo: not a git repo" >&2; continue; }
  mkdir -p "$hooks"
  new="#!/bin/sh
# henchmen-scan pre-push hook (installed by ai-henchmen scripts/install_prepush_hook.sh)
exec \"$scan\" --repo \"\$(git rev-parse --show-toplevel)\"
"
  if [ -e "$hooks/pre-push" ] && [ "$(cat "$hooks/pre-push")" != "$(printf '%s' "$new")" ]; then
    echo "skip $repo: a different pre-push hook already exists" >&2; continue
  fi
  printf '%s' "$new" > "$hooks/pre-push"; chmod +x "$hooks/pre-push"
  echo "installed in $repo"
done

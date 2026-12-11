#!/bin/sh
# Install the henchmen-scan pre-push hook in one or more repos: scripts/install_prepush_hook.sh <repo> [<repo>...]
# The hook lives in the repo's own (untracked) hooks folder; it is not committed and git config is not touched.
# Needs the ai-henchmen checkout this script sits in (its .venv provides henchmen-scan). Our own hook is
# replaced (so re-running updates it); any other pre-push hook is left alone and reported.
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
# the model layer is local only, so it needs the roster file but no keys
[ -n \"\${MINION_ROSTER:-}\" ] || { [ -f \"\$HOME/.config/mcp-minions/roster.cloud.json\" ] && export MINION_ROSTER=\"\$HOME/.config/mcp-minions/roster.cloud.json\"; }
exec \"$scan\" --repo \"\$(git rev-parse --show-toplevel)\"
"
  if [ -e "$hooks/pre-push" ] && ! grep -q "henchmen-scan pre-push hook" "$hooks/pre-push"; then
    echo "skip $repo: a pre-push hook that is not ours already exists" >&2; continue
  fi
  printf '%s' "$new" > "$hooks/pre-push"; chmod +x "$hooks/pre-push"
  echo "installed in $repo"
done

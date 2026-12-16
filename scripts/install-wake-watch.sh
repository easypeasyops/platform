#!/usr/bin/env bash
# Install, or update, the laptop's wake watch (PT-306; RUNBOOK, Local cluster operations):
# scripts/wake-watch.py as the launchd agent com.<prefix>.wake, which runs
# `scripts/cluster.sh wake` by itself after the laptop slept. Names from platform.yaml's
# prefix (PT-278), as scripts/install-watchdog-receiver.sh does.
#
#   scripts/install-wake-watch.sh
#   scripts/install-wake-watch.sh --dry-run   # print the plist it would load; change nothing
#
# Idempotent: copies the script out of the checkout, points it at the main checkout's
# cluster.sh (not a worktree's, which may go away), writes the agent's plist from
# scripts/wake-watch.plist, and (re)loads it. Run it again after a change to either.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=scripts/lib/platform.sh
source "$ROOT/scripts/lib/platform.sh"
LABEL=com.$PLATFORM_PREFIX.wake
SCRIPT=$HOME/.local/share/$PLATFORM_PREFIX/wake-watch.py
LOG=$HOME/Library/Logs/$PLATFORM_PREFIX/wake.log
PLIST=$HOME/Library/LaunchAgents/$LABEL.plist
DOMAIN=gui/$(id -u)
# The main checkout: the first entry of `git worktree list` (this one, outside git)
main=$(git -C "$ROOT" worktree list --porcelain 2>/dev/null | sed -n '1s/^worktree //p' || true)
CLUSTER_SH=${main:-$ROOT}/scripts/cluster.sh

uv=$(command -v uv) || { echo "uv not found: scripts/install-prereqs.sh" >&2; exit 1; }
plist() {
  sed -e "s|__UV__|$uv|" -e "s|__SCRIPT__|$SCRIPT|" -e "s|__CLUSTER_SH__|$CLUSTER_SH|" \
    -e "s|__LOG__|$LOG|" -e "s|__LABEL__|$LABEL|" -e "s|__PREFIX__|$PLATFORM_PREFIX|" \
    "$ROOT/scripts/wake-watch.plist"
}
if [[ ${1:-} == --dry-run ]]; then
  echo "would write $PLIST:"
  plist
  exit
fi
mkdir -p "$(dirname "$SCRIPT")" "$(dirname "$LOG")" "$(dirname "$PLIST")"
install -m 0644 "$ROOT/scripts/wake-watch.py" "$SCRIPT"
plist >"$PLIST"
plutil -lint -s "$PLIST"

# Reload: bootout returns before the old job is gone, and bootstrap fails while it is.
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in $(seq 1 20); do
  launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break
  sleep 0.5
done
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "wake watch: loaded $LABEL ($PLIST), log $LOG"

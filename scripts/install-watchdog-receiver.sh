#!/usr/bin/env bash
# Install, or update, the laptop's Watchdog receiver (PT-14; RUNBOOK, When alerting itself
# is down): scripts/watchdog-receiver.py as the launchd agent com.<prefix>.watchdog-receiver,
# its names built from platform.yaml's prefix (PT-278).
#
#   scripts/install-watchdog-receiver.sh
#   scripts/install-watchdog-receiver.sh --dry-run   # print the plist it would load; change nothing
#
# Idempotent: copies the script out of the checkout (so a branch switch or a removed worktree
# doesn't change what runs), writes the agent's plist from scripts/watchdog-receiver.plist,
# and (re)loads it. Run it again after a change to either.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=scripts/lib/platform.sh
source "$ROOT/scripts/lib/platform.sh"
LABEL=com.$PLATFORM_PREFIX.watchdog-receiver
SCRIPT=$HOME/.local/share/$PLATFORM_PREFIX/watchdog-receiver.py
LOG=$HOME/Library/Logs/$PLATFORM_PREFIX/watchdog-receiver.log
PLIST=$HOME/Library/LaunchAgents/$LABEL.plist
DOMAIN=gui/$(id -u)

uv=$(command -v uv) || { echo "uv not found: scripts/install-prereqs.sh" >&2; exit 1; }
# shellcheck source=scripts/lib/platform-config.sh
. "$ROOT/scripts/lib/platform-config.sh" # PT-279
repo="$(platform_config github.org)/$(platform_config github.repo)"
plist() {
  sed -e "s|__UV__|$uv|" -e "s|__SCRIPT__|$SCRIPT|" -e "s|__LOG__|$LOG|" \
    -e "s|__LABEL__|$LABEL|" -e "s|__PREFIX__|$PLATFORM_PREFIX|" -e "s|__REPO__|$repo|" \
    "$ROOT/scripts/watchdog-receiver.plist"
}
if [[ ${1:-} == --dry-run ]]; then
  echo "would write $PLIST:"
  plist
  exit
fi
mkdir -p "$(dirname "$SCRIPT")" "$(dirname "$LOG")" "$(dirname "$PLIST")"
install -m 0644 "$ROOT/scripts/watchdog-receiver.py" "$SCRIPT"
plist >"$PLIST"
plutil -lint -s "$PLIST"

# Reload: bootout returns before the old process is gone, and bootstrap fails while it is.
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in $(seq 1 20); do
  launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break
  sleep 0.5
done
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "watchdog-receiver: loaded $LABEL ($PLIST), log $LOG"

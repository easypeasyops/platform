#!/usr/bin/env bash
# Install, or update, the laptop's Watchdog receiver (PT-14; RUNBOOK, When alerting itself
# is down): scripts/watchdog-receiver.py as the launchd agent com.easypeasyops.watchdog-receiver.
#
#   scripts/install-watchdog-receiver.sh
#
# Idempotent: copies the script out of the checkout (so a branch switch or a removed worktree
# doesn't change what runs), writes the agent's plist from scripts/watchdog-receiver.plist,
# and (re)loads it. Run it again after a change to either.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
LABEL=com.easypeasyops.watchdog-receiver
SCRIPT=$HOME/.local/share/easypeasyops/watchdog-receiver.py
LOG=$HOME/Library/Logs/easypeasyops/watchdog-receiver.log
PLIST=$HOME/Library/LaunchAgents/$LABEL.plist
DOMAIN=gui/$(id -u)

uv=$(command -v uv) || { echo "uv not found: scripts/install-prereqs.sh" >&2; exit 1; }
mkdir -p "$(dirname "$SCRIPT")" "$(dirname "$LOG")" "$(dirname "$PLIST")"
install -m 0644 "$ROOT/scripts/watchdog-receiver.py" "$SCRIPT"
# shellcheck source=scripts/lib/platform-config.sh
. "$ROOT/scripts/lib/platform-config.sh" # PT-279
repo="$(platform_config github.org)/$(platform_config github.repo)"
sed -e "s|__UV__|$uv|" -e "s|__SCRIPT__|$SCRIPT|" -e "s|__REPO__|$repo|" -e "s|__LOG__|$LOG|" \
  "$ROOT/scripts/watchdog-receiver.plist" >"$PLIST"
plutil -lint -s "$PLIST"

# Reload: bootout returns before the old process is gone, and bootstrap fails while it is.
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in $(seq 1 20); do
  launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break
  sleep 0.5
done
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "watchdog-receiver: loaded $LABEL ($PLIST), log $LOG"

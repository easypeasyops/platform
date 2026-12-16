# shellcheck shell=bash
# One cluster.sh run at a time on this Mac (PT-308): two rebuilds that overlapped on
# 2026-12-11 left the backups moved aside and not restored (PT-205). The lock is a directory,
# made with an atomic mkdir (macOS has no flock), holding the holder's PID and subcommand. A
# lock whose PID is gone is stale (a killed run): the next run takes it over. Not across
# machines or CI: each kind runner is its own.
#
#   cluster_lock up    # takes it or exits 1 naming the holder; released when the shell exits
#
# CLUSTER_LOCK: the lock's path (tests point it at a temp dir). RUNBOOK, Local cluster
# operations: what a refusal means and when to remove the lock by hand.
# shellcheck source=scripts/lib/platform.sh
source "$(dirname "${BASH_SOURCE[0]}")/platform.sh"
CLUSTER_LOCK=${CLUSTER_LOCK:-$HOME/.local/state/$PLATFORM_PREFIX/cluster.lock}

cluster_lock() {
  local pid subcommand
  mkdir -p "$(dirname "$CLUSTER_LOCK")"
  if ! mkdir "$CLUSTER_LOCK" 2>/dev/null; then
    pid=$(cat "$CLUSTER_LOCK/pid" 2>/dev/null || true)
    subcommand=$(cat "$CLUSTER_LOCK/subcommand" 2>/dev/null || true)
    # No PID yet: a run that is taking it right now. A live PID: a run that holds it.
    if [[ -z "$pid" ]] || kill -0 "$pid" 2>/dev/null; then
      echo "cluster.sh: another run holds the lock $CLUSTER_LOCK: PID ${pid:-?} (${subcommand:-?}). Wait for it to finish (RUNBOOK, Local cluster operations)" >&2
      exit 1
    fi
    echo "cluster.sh: taking over a stale lock from PID $pid (${subcommand:-?}), which no longer runs" >&2
    rm -rf "$CLUSTER_LOCK"
    if ! mkdir "$CLUSTER_LOCK" 2>/dev/null; then
      echo "cluster.sh: another run took the lock $CLUSTER_LOCK first" >&2
      exit 1
    fi
  fi
  echo $$ >"$CLUSTER_LOCK/pid"
  echo "$1" >"$CLUSTER_LOCK/subcommand"
  # Released on success, failure and Ctrl-C: INT and TERM exit, which runs the EXIT trap.
  trap 'rm -rf "$CLUSTER_LOCK"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

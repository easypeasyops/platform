#!/usr/bin/env bash
# The upgrade drill (PT-338), a cloud run's step on a platform installed at an older commit,
# on the current kube context:
#
#   scripts/upgrade-drill.sh <commit>
#
# Moves Argo CD to <commit> as a merge moves prod's: the platform-bootstrap Application's
# revision (its source, values and parameter), nothing re-installed. Asks shortly's /readyz
# (which pings the database) through the front door every second meanwhile. It fails unless every Application from this repo
# runs <commit>, Synced and Healthy (scripts/platform-status.py), within
# UPGRADE_DRILL_WAIT seconds, and unless the probes go unanswered for at most
# UPGRADE_DRILL_MAX_OUTAGE seconds in one stretch: the node drill's limit.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# kube, pass, die
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"

TO=${1:?usage: $0 <commit>}
[[ $TO =~ ^[0-9a-f]{40}$ ]] || die "not a full commit SHA: $TO"
NS=shortly-staging
MAX_OUTAGE=${UPGRADE_DRILL_MAX_OUTAGE:-30} # scripts/node-drill.sh's MAX_OUTAGE
WAIT=${UPGRADE_DRILL_WAIT:-1200}           # seconds for every Application to run <commit>
READY=${UPGRADE_DRILL_READY:-300}          # seconds for /readyz to answer before the move

PROBER="" LOG=$(mktemp)
finish() {
  local rc=$?
  [[ -z "$PROBER" ]] || kill "$PROBER" 2>/dev/null || true
  if ((rc != 0)); then
    kubectl -n "$NS" get pods -o wide || true
    kubectl get pods -A --field-selector status.phase!=Running,status.phase!=Succeeded || true
  fi
}
trap finish EXIT

front_door=$(kube -n gateway get gateway front-door -o jsonpath='{.status.addresses[0].value}')
host=$(kube -n "$NS" get httproute -o jsonpath='{.items[0].spec.hostnames[0]}')
url="http://$front_door/readyz"
code="" start=$SECONDS
while ((SECONDS - start < READY)); do
  code=$(curl -s -o /dev/null -w '%{http_code}' -m 3 -H "Host: $host" "$url" || true)
  [[ "$code" != 200 ]] || break
  sleep 5
done
[[ "$code" == 200 ]] || die "$host/readyz answers ${code:-nothing} before the upgrade, after ${READY}s"
from=$(kube -n argocd get application platform-bootstrap -o jsonpath='{.spec.source.targetRevision}')
echo "upgrading the platform from $from to $TO"

# The probe: one line per second, its time and the answer's code (000: none within 2 s).
(
  while :; do
    t=$(date +%s)
    c=$(curl -s -o /dev/null -w '%{http_code}' -m 2 -H "Host: $host" "$url" || true)
    echo "$t ${c:-000}" >>"$LOG"
    sleep 1
  done
) &
PROBER=$!
sleep 5

# The revision is in three places (scripts/cluster.sh's platform and root_params): the root's
# source, its values, and the parameter the platform chart's children take it from. A merge
# patch replaces a list whole: the parameters go back as they were, the revision's swapped.
params=$(kube -n argocd get application platform-bootstrap -o json |
  jq -c --arg r "$TO" '.spec.source.helm.valuesObject.parameters // []
    | if any(.name == "revision") then map(if .name == "revision" then .value = $r else . end)
      else error("no revision parameter") end') ||
  die "platform-bootstrap has no revision parameter to move (scripts/cluster.sh's root_params)"
start=$SECONDS moved=$(date +%s)
kube -n argocd patch application platform-bootstrap --type merge -p "$(jq -nc --arg r "$TO" --argjson p "$params" \
  '{spec: {source: {targetRevision: $r, helm: {valuesObject: {revision: $r, parameters: $p}}}}}')" >/dev/null
done_at="" status=""
while ((SECONDS - start < WAIT)); do
  if status=$(KUBE_CONTEXT=$(kubectl config current-context) "$ROOT/scripts/platform-status.py" "$TO" 2>&1); then
    done_at=$((SECONDS - start))
    break
  fi
  sleep 15
done
sleep 5 # the probe after the upgrade, too

total=$(wc -l <"$LOG" | tr -d ' ')
failed=$(awk '$2 != "200"' "$LOG" | wc -l | tr -d ' ')
echo "probes: $total, failed: $failed ($(awk '$2 != "200" { print $2 }' "$LOG" | sort | uniq -c | xargs || true))"
echo "failed probes (s from the move: code): $(awk -v t0="$moved" '$2 != "200" { printf "%d:%s ", $1 - t0, $2 }' "$LOG")"
# The longest stretch unanswered: from its first failed probe to the next one answered.
longest=$(awk '$2 != "200" { if (from == "") from = $1; last = $1; next }
  from != "" { if ($1 - from > max) max = $1 - from; from = "" }
  END { if (from != "" && last + 1 - from > max) max = last + 1 - from; print max + 0 }' "$LOG")
echo "longest outage: ${longest}s (at most ${MAX_OUTAGE}s)"
echo "$status"
[[ -n "$done_at" ]] || die "the platform isn't on ${TO:0:7}, Synced and Healthy, ${WAIT}s after the move"
((longest <= MAX_OUTAGE)) || die "$host/readyz unanswered for ${longest}s in one stretch (at most ${MAX_OUTAGE}s)"
pass "upgrade drill: $from to ${TO:0:7} in ${done_at}s, $total probes of $host/readyz, $failed failed, longest outage ${longest}s (at most ${MAX_OUTAGE}s)"

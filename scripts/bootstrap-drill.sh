#!/usr/bin/env bash
# The bootstrap drill (PT-352): platform-bootstrap manages itself from git, on the current
# kube context, a throwaway cluster only. It commits to the repo that cluster syncs from:
#
#   scripts/bootstrap-drill.sh <bare git repository>
#
# The adopter run's step (.github/workflows/adopter-e2e.yml), which serves that repository.
# With no cluster.sh up, it fails unless:
#   1. a revision moved by hand, as scripts/upgrade-drill.sh moves it, stays moved;
#   2. a merged change to git's part reaches the live bootstrap, and a fixed parameter the root;
#   3. a bootstrap the API server refuses changes nothing: the last good spec stays, the root
#      and its children stay Synced and Healthy, and the next good commit lands;
#   4. selfManaged turned off (the way back) leaves the bootstrap in place and Synced, and
#      on again takes it over;
# and the cluster's own values are the same after each.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# kube, pass, die
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"

BARE=${1:?usage: $0 <bare git repository>}
WAIT=${BOOTSTRAP_DRILL_WAIT:-420} # seconds for a commit to land: Argo CD polls every 60 s
HOLD=${BOOTSTRAP_DRILL_HOLD:-90}  # seconds a state must last: past the next poll
WORK=$(mktemp -d)
git clone -q --branch main "$BARE" "$WORK"
FILE=$WORK/deploy/argocd/platform-bootstrap.yaml
VALUES=$WORK/deploy/argocd/root/values.yaml

app() { kube -n argocd get application "$1" -o json; }
boot() { app platform-bootstrap | jq -r "$1"; }
head_sha() { git -C "$WORK" rev-parse HEAD; }

# replace <file> <from> <to>: one exact line fragment, which must be there.
replace() {
  grep -qF -- "$2" "$1" || die "no '$2' in ${1#"$WORK"/} to change"
  FROM=$2 TO=$3 perl -pi -e 's/\Q$ENV{FROM}\E/$ENV{TO}/' "$1"
}
merge() { # <message>
  git -C "$WORK" -c user.name=bootstrap-drill -c user.email=bootstrap-drill@users.noreply.github.com \
    commit -qam "$1"
  git -C "$WORK" push -q origin HEAD:main
  echo "merged $(head_sha | cut -c1-7): $1"
}
# until_true <what> <command...>: the command succeeds within WAIT seconds.
until_true() {
  local what=$1 t0=$SECONDS
  shift
  until "$@"; do
    if ((SECONDS - t0 >= WAIT)); then
      kube -n argocd get applications >&2 || true
      boot '{spec, conditions: .status.conditions, sync: .status.sync.status, op: .status.operationState.message}' >&2 || true
      die "$what: not within ${WAIT}s"
    fi
    sleep 5
  done
  pass "$what, after $((SECONDS - t0))s"
}

# What belongs to the cluster, which git must never change.
own() { boot '.spec.source | {targetRevision, values: .helm.valuesObject}' | jq -cS .; }
at_head() { # <application>: Synced at the last commit
  [[ "$(app "$1" | jq -r '.status.sync | "\(.status) \(.revision)"')" == "Synced $(head_sha)" ]]
}
# Healthy too: scripts/platform-status.py, which the upgrade drill waits on, asks for both.
bootstrap_at_head() { at_head platform-bootstrap && [[ "$(boot .status.health.status)" == Healthy ]]; }
# The root and every child Synced and Healthy, the root at the last commit.
platform_good() {
  at_head platform || return 1
  kube -n argocd get applications -o json | jq -e '
    [.items[] | select(.metadata.name == "platform" or .metadata.labels["app.kubernetes.io/part-of"] == "platform")
      | .status | "\(.sync.status)/\(.health.status)"]
    | length > 10 and all(. == "Synced/Healthy")' >/dev/null
}
spec_limit() { [[ "$(boot '.spec.syncPolicy.retry.limit')" == "$1" ]]; }
refused() { # the bootstrap says it can't take the last commit's own spec
  boot '[.status.conditions[]?.message, .status.operationState.message] | join(" ")' | grep -q 'retry.limit'
}
self_managed() { [[ "$(boot '.metadata.annotations["argocd.argoproj.io/tracking-id"] // ""')" == platform-bootstrap:* ]]; }
has_probe() { app platform | jq -e '.spec.source.helm.parameters | any(.name == "bootstrapDrill" and .value == "1")' >/dev/null; }
unchanged() { [[ "$(own)" == "$OWN" ]] || die "$1 changed the cluster's own values: $OWN, now $(own)"; }

uid=$(boot .metadata.uid)
until_true "the bootstrap manages itself" self_managed

# 1. As scripts/upgrade-drill.sh: the revision in its three places, by a merge patch.
params=$(boot '.spec.source.helm.valuesObject.parameters | map(if .name == "revision" then .value = "main" else . end)')
kube -n argocd patch application platform-bootstrap --type merge -p "$(jq -nc --argjson p "$params" \
  '{spec: {source: {targetRevision: "main", helm: {valuesObject: {revision: "main", parameters: $p}}}}}')" >/dev/null
OWN=$(own)
until_true "the root follows the hand-moved revision" platform_good
sleep "$HOLD"
unchanged "self-heal"
[[ "$(app platform | jq -r .spec.source.targetRevision)" == main ]] || die "the root isn't on main"
pass "a revision moved by hand stays moved for ${HOLD}s"

# 2. Git's part of the bootstrap, and a parameter git fixes for every cluster.
replace "$FILE" "limit: 20" "limit: 19"
replace "$VALUES" "fixedParameters:" $'fixedParameters:\n  - { name: bootstrapDrill, value: "1" }'
merge "a new retry limit and a fixed parameter"
until_true "the merged spec reaches the live bootstrap" spec_limit 19
until_true "the merged parameter reaches the root" has_probe
until_true "the platform is Synced and Healthy after it" platform_good
until_true "the bootstrap is Synced after it" bootstrap_at_head
unchanged "a merged change"

# 3. A spec the API server refuses.
replace "$FILE" "limit: 19" "limit: many"
merge "an invalid retry limit"
until_true "the bootstrap refuses the invalid spec" refused
until_true "the platform is Synced and Healthy beside it" platform_good
sleep "$HOLD"
platform_good || until_true "the platform is Synced and Healthy again" platform_good
spec_limit 19 || die "the last good spec is gone: $(boot .spec)"
unchanged "an invalid change"
pass "an invalid bootstrap leaves the last good spec running"
replace "$FILE" "limit: many" "limit: 18"
merge "a valid retry limit"
until_true "the next good commit lands" spec_limit 18
until_true "the bootstrap is Synced on it" bootstrap_at_head

# 4. The way back, and on again.
replace "$VALUES" "selfManaged: true" "selfManaged: false"
replace "$FILE" "limit: 18" "limit: 17"
merge "selfManaged off"
until_true "the bootstrap is Synced with selfManaged off" bootstrap_at_head
until_true "the platform is Synced and Healthy with selfManaged off" platform_good
sleep "$HOLD"
spec_limit 18 || die "selfManaged off still changes the bootstrap"
unchanged "selfManaged off"
replace "$VALUES" "selfManaged: false" "selfManaged: true"
merge "selfManaged on"
until_true "the bootstrap manages itself again" spec_limit 17
until_true "the platform is Synced and Healthy at the end" platform_good
unchanged "selfManaged on"
[[ "$(boot .metadata.uid)" == "$uid" ]] || die "platform-bootstrap was deleted and made again"
pass "bootstrap drill: every commit reached platform-bootstrap with no cluster.sh up"

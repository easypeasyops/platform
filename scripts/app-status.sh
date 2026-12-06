#!/usr/bin/env bash
# Is an app environment's deploy done? Reads its Argo CD Application and its pods, read only:
#
#   scripts/app-status.sh <app>-<env> [--expect <text>]
#
# Prints the Application's sync, health, revisions and when its last sync finished, then each
# pod's name, image, readiness and restarts. Exits 0 only when the Application is Synced and
# Healthy, every pod is Ready (a finished Job's pods, phase Succeeded, are left out; a Failed
# one counts), and <text> (a chart digest, an image digest) appears in the
# revisions or the images. Argo CD can take a minute after a merge: rerun before calling it
# stuck. KUBE_CONTEXT picks the cluster (default kind-shortly); the namespace is <app>-<env>.
set -euo pipefail

app="${1:?usage: $0 <app>-<env> [--expect <text>]}"
expect=""
if [[ "${2:-}" == --expect ]]; then expect="${3:?--expect needs a value}"; fi
k=(kubectl --context "${KUBE_CONTEXT:-kind-shortly}")

status=$("${k[@]}" -n argocd get application "$app" \
  -o jsonpath='{.status.sync.status} {.status.health.status} {.status.sync.revisions} {.status.sync.revision} {.status.operationState.finishedAt}')
pods=$("${k[@]}" -n "$app" get pods --field-selector=status.phase!=Succeeded \
  -o jsonpath='{range .items[*]}{.metadata.name} {.spec.containers[0].image} ready={.status.containerStatuses[*].ready} restarts={.status.containerStatuses[*].restartCount}{"\n"}{end}')
echo "application $app: $status"
echo "$pods"

read -r sync health _ <<<"$status"
fail() { echo "not done: $*" >&2; exit 1; }
[[ "$sync" == Synced ]] || fail "sync is $sync"
[[ "$health" == Healthy ]] || fail "health is $health"
[[ -n "$pods" ]] || fail "no pods in $app"
if grep -q 'ready=[^ ]*false' <<<"$pods"; then fail "a pod isn't Ready"; fi
if [[ -n "$expect" ]] && ! grep -qF -- "$expect" <<<"$status $pods"; then
  fail "$expect is in neither the revisions nor the images"
fi
echo "done: $app is Synced, Healthy and Ready${expect:+, on $expect}"

#!/usr/bin/env bash
# The sample limit drill (PT-379), a cloud run's step (cloud-run.yml), on the current kube
# context: an app that exposes more series than its limit must lose its own scrape, with its
# alert, while its neighbour's stays up. A failed drill fails the run. About 4 minutes.
#
#   scripts/sample-limit-drill.sh
#
# Two releases of oncall-drill v0.1.0 (it exposes about 50 series), with Helm and no Argo CD
# as scripts/canary-drill.sh, in a namespace of their own, oncall-drill-limit, gone at the
# end. The chart is this checkout's, not the one an app pins: it has monitoring.sampleLimit.
#   1. `limited` with monitoring.sampleLimit=10, `neighbour` with the chart's default;
#   2. Prometheus must refuse limited's scrape for its limit, and scrape neighbour's;
#   3. AppScrapeOverSampleLimit, the live rule with its own `for`, must reach Alertmanager
#      for limited and not for neighbour, whose target is still up.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# kube, pass, die, platform_config, PROM
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"

APP=oncall-drill
NS=$APP-limit
IMAGE=sha256:406ffcd25cd6e6d78d46a49a6cd8ccf35d939adb6848fba9197318792b3ef0e8 # oncall-drill v0.1.0
VALUES_AT=oncall-drill/v0.2.0 # the tag its values.yaml is read at: fixed, as the digest
ALERT=AppScrapeOverSampleLimit
AM=/api/v1/namespaces/monitoring/services/http:kps-alertmanager:9093/proxy
TARGET_WAIT=180 # seconds: a new monitor reaches Prometheus's config within a minute or two
ALERT_WAIT=300  # the rule's 2 minutes, an evaluation, the send, and room

org=$(platform_config github.org)
values=$(mktemp)
curl -fsS --retry 3 -o "$values" \
  "https://raw.githubusercontent.com/$org/$APP/$VALUES_AT/apps/$APP/deploy/service/values.yaml"

targets() { # "<release> <health> <last error>", one line for each of the drill's targets
  kube get --raw "$PROM/api/v1/targets?state=active" | jq -r --arg ns "$NS" '.data.activeTargets[]
    | select(.labels.namespace == $ns) | "\(.labels.job) \(.health) \(.lastError)"' | sort
}

cleanup() {
  local rc=$?
  if ((rc != 0)); then
    echo "--- $NS ---"
    kubectl -n "$NS" get pods,servicemonitor -o wide || true
    kubectl -n "$NS" get events --sort-by=.lastTimestamp | tail -20 || true
  fi
  # On failure too, so its alert and pods can't reach a later drill (PT-316).
  kubectl delete namespace "$NS" --wait=false >/dev/null || true
}
trap cleanup EXIT

release() { # release <name> [<helm argument>...]
  helm upgrade --install "$1" "$ROOT/charts/service" --namespace "$NS" --values "$values" \
    --values "$ROOT/deploy/kind/e2e-values.yaml" --set gateway.enabled=false \
    --set "image.digest=$IMAGE" "${@:2}" >/dev/null
}

# ---------------------------------------------------------------- 1. the two releases
labels=() # the ApplicationSet's managedNamespaceMetadata labels, as scripts/kind-e2e.sh fills them
while read -r l; do
  l=${l//'{{ .app }}'/$APP} l=${l//'{{ .env }}'/limit}
  labels+=("$l")
done < <(yq -r '.spec.template.spec.syncPolicy.managedNamespaceMetadata.labels | to_entries[]
  | .key + "=" + .value' "$ROOT/apps/applicationset.yaml")
kube create namespace "$NS" >/dev/null
kube label namespace "$NS" --overwrite "${labels[@]}" >/dev/null
kube -n "$NS" apply -f "$ROOT/deploy/app-namespace/" >/dev/null
release limited --set monitoring.sampleLimit=10
release neighbour
kube -n "$NS" wait deployment --all --for=condition=Available --timeout=180s >/dev/null
pass "limited (sampleLimit 10) and neighbour (the default) run in $NS"

# ---------------------------------------------------------------- 2. one scrape refused
expected=$'limited down sample limit exceeded\nneighbour up '
state=""
end=$((SECONDS + TARGET_WAIT))
while :; do
  state=$(targets || true)
  [[ "$state" != "$expected" ]] || break
  ((SECONDS < end)) || die "after ${TARGET_WAIT}s the targets are: ${state:-none}"
  sleep 5
done
pass "Prometheus refuses limited's scrape (sample limit exceeded), and neighbour's is up"

# ---------------------------------------------------------------- 3. the alert, for it alone
fired=""
end=$((SECONDS + ALERT_WAIT))
while :; do
  fired=$(kube get --raw "$AM/api/v2/alerts" | jq -r --arg ns "$NS" --arg alert "$ALERT" '.[]
    | select(.labels.alertname == $alert and .labels.namespace == $ns)
    | "\(.labels.job) (\(.labels.severity)): \(.annotations.summary)"' || true)
  [[ -z "$fired" ]] || break
  ((SECONDS < end)) || die "$ALERT not in Alertmanager for $NS after ${ALERT_WAIT}s"
  sleep 5
done
[[ "$fired" == "limited (ticket): "* && "$fired" != *$'\n'* ]] || die "$ALERT fired for more than limited: $fired"
state=$(targets)
[[ "$state" == "$expected" ]] || die "once $ALERT fired the targets are: ${state:-none}"
pass "sample limit drill: $ALERT for $fired; neighbour's target still up"

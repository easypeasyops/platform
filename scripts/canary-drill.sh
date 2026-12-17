#!/usr/bin/env bash
# The canary drill (PT-304), a cloud run's step (cloud-run.yml), on the current kube context:
# a bad release shipped as a canary must be aborted by its analysis while stable keeps
# serving. A failed drill fails the run.
#
#   scripts/canary-drill.sh
#
# The app is oncall-drill (an app-template app kept for drills; RUNBOOK, The drill): v0.1.0
# answers `/`, v0.2.0 answers it 500 (no GREETING), the "Break it on purpose" bad release.
# Both are releases, so admission takes them as any app's. In a namespace of its own,
# oncall-drill-canary, labelled as the apps ApplicationSet labels an app's, with Helm and no
# Argo CD (as scripts/kind-e2e.sh), and gone at the end: the run's oncall-drill-staging is
# off (the profile's suspendedApps) and Argo CD would fight a hand-made release there.
#   1. v0.1.0 with canary on, its chart the one apps/oncall-drill/envs/staging.yaml pins and
#      deploy/kind/e2e-values.yaml's short analysis (a step in about 20 s), Healthy;
#   2. a k6 Job in the namespace probes the stable Service, PROBE_RATE req/s for
#      PROBE_SECONDS, from before the bad release until after the abort;
#   3. v0.2.0: the Rollout must abort, on an AnalysisRun Failed, never promote;
#   4. after the abort the front door answers every request (traffic back on stable), and
#      not one probe of stable failed.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# kube, pass, die, platform_config
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"

APP=oncall-drill
NS=$APP-canary
HOST=canary.$APP.localhost
GOOD=sha256:406ffcd25cd6e6d78d46a49a6cd8ccf35d939adb6848fba9197318792b3ef0e8 # oncall-drill v0.1.0
BAD=sha256:891b1ae4909bcd336ae7801642112f3b16b920bae54c289474f5fc3c5013a0ac  # oncall-drill v0.2.0
VALUES_AT=oncall-drill/v0.2.0 # the tag its values.yaml is read at: fixed, as the digests
PROBE_RATE=5
PROBE_SECONDS=240 # the bad release's abort comes about 90 s after it is applied
ABORT_WAIT=420

org=$(platform_config github.org)
chart="oci://ghcr.io/$org/charts/service@$(yq -r .chart.digest "$ROOT/apps/$APP/envs/staging.yaml")"
values=$(mktemp)
curl -fsS --retry 3 -o "$values" \
  "https://raw.githubusercontent.com/$org/$APP/$VALUES_AT/apps/$APP/deploy/service/values.yaml"

diagnostics() {
  [[ $? -ne 0 ]] || return 0
  echo "--- $NS ---"
  kubectl -n "$NS" get rollout,analysisruns,replicasets,pods,jobs -o wide || true
  kubectl -n "$NS" get rollout "$APP" -o jsonpath='{.status.phase}: {.status.message}{"\n"}' || true
  kubectl -n "$NS" get analysisruns -o jsonpath='{range .items[*]}{.metadata.name}: {.status.phase} {.status.message}{range .status.metricResults[*]}{"\n  "}{.name}: {.phase} {.measurements[-1:].value}{end}{"\n"}{end}' || true
  kubectl -n "$NS" logs job/stable-probe --tail=20 || true
  kubectl -n "$NS" get events --sort-by=.lastTimestamp | tail -20 || true
  # Gone on failure too, so its pods and probe can't hold up a later drill (PT-316).
  kubectl delete namespace "$NS" --wait=false >/dev/null || true
}
trap diagnostics EXIT

# Client-side apply, not Helm 4's default server-side one: Argo Rollouts owns the stable and
# canary Services' selectors and the route's weights, and a server-side upgrade fails on
# that conflict (GKE run 49908722465); forcing it would point stable at the bad pods too.
release() { # release <digest>: oncall-drill at that digest, canary on
  helm upgrade --install "$APP" "$chart" --namespace "$NS" --server-side=false --values "$values" \
    --values "$ROOT/deploy/kind/e2e-values.yaml" --set canary.enabled=true \
    --set-json "gateway.hostnames=[\"$HOST\"]" --set "image.digest=$1" >/dev/null
}

# ---------------------------------------------------------------- 1. the good release
labels=() # the ApplicationSet's managedNamespaceMetadata labels, as scripts/kind-e2e.sh fills them
while read -r l; do
  l=${l//'{{ .app }}'/$APP} l=${l//'{{ .env }}'/canary}
  labels+=("$l")
done < <(yq -r '.spec.template.spec.syncPolicy.managedNamespaceMetadata.labels | to_entries[]
  | .key + "=" + .value' "$ROOT/apps/applicationset.yaml")
kube create namespace "$NS" >/dev/null
kube label namespace "$NS" --overwrite "${labels[@]}" >/dev/null
kube -n "$NS" apply -f "$ROOT/deploy/app-namespace/" >/dev/null
release "$GOOD"
kube -n "$NS" wait "rollout/$APP" --for=jsonpath='{.status.phase}'=Healthy --timeout=300s >/dev/null
stable=$(kube -n "$NS" get rollout "$APP" -o jsonpath='{.status.stableRS}')
pass "$APP v0.1.0 Healthy in $NS, canary on (stable $stable)"

# ---------------------------------------------------------------- 2. probes of stable
kube -n "$NS" create configmap stable-probe --from-literal=probe.js="$(cat <<'JS'
import http from "k6/http";
export const options = {
  discardResponseBodies: true,
  thresholds: { http_req_failed: ["rate==0"] },
  scenarios: { stable: { executor: "constant-arrival-rate", rate: Number(__ENV.RATE),
    timeUnit: "1s", duration: __ENV.DURATION, preAllocatedVUs: 5, maxVUs: 20 } },
};
export default function () { http.get(__ENV.URL); }
export function handleSummary(d) {
  const all = d.metrics.http_reqs.values.count, failed = d.metrics.http_req_failed.values.passes;
  return { stdout: `probes of stable: ${all}, failed: ${failed}\n` };
}
JS
)" >/dev/null
image=$(yq -r .canary.analysis.syntheticTraffic.image "$ROOT/charts/service/values.yaml")
kube -n "$NS" apply -f - >/dev/null <<YAML
apiVersion: batch/v1
kind: Job
metadata: { name: stable-probe }
spec:
  backoffLimit: 0
  activeDeadlineSeconds: $((PROBE_SECONDS + 120))
  template:
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      securityContext:
        { runAsNonRoot: true, runAsUser: 12345, runAsGroup: 12345, seccompProfile: { type: RuntimeDefault } }
      containers:
        - name: k6
          image: $image
          args: [run, --quiet, --no-color, /scripts/probe.js]
          env:
            - { name: URL, value: "http://$APP-stable.$NS.svc/" }
            - { name: RATE, value: "$PROBE_RATE" }
            - { name: DURATION, value: "${PROBE_SECONDS}s" }
          resources: { requests: { cpu: 50m, memory: 64Mi }, limits: { memory: 256Mi } }
          securityContext:
            { allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: { drop: [ALL] } }
          volumeMounts:
            - { name: scripts, mountPath: /scripts, readOnly: true }
            - { name: tmp, mountPath: /tmp }
      volumes:
        - { name: scripts, configMap: { name: stable-probe } }
        - { name: tmp, emptyDir: { sizeLimit: 64Mi } }
YAML
kube -n "$NS" wait pod -l job-name=stable-probe --for=condition=Ready --timeout=120s >/dev/null
pass "probing $APP-stable at $PROBE_RATE req/s for ${PROBE_SECONDS}s"

# ---------------------------------------------------------------- 3. the bad release
release "$BAD"
end=$((SECONDS + ABORT_WAIT))
until [[ "$(kube -n "$NS" get rollout "$APP" -o jsonpath='{.status.abort}')" == true ]]; do
  [[ "$(kube -n "$NS" get rollout "$APP" -o jsonpath='{.status.stableRS}')" == "$stable" ]] \
    || die "v0.2.0 was promoted to stable: the canary's analysis didn't stop it"
  ((SECONDS < end)) || die "v0.2.0's canary not aborted after ${ABORT_WAIT}s"
  sleep 5
done
phase=$(kube -n "$NS" get rollout "$APP" -o jsonpath='{.status.phase}: {.status.message}')
run=$(kube -n "$NS" get analysisruns --sort-by=.metadata.creationTimestamp -o name | tail -1)
verdict=$(kube -n "$NS" get "$run" -o jsonpath='{.status.phase}: {range .status.metricResults[*]}{.name}={.phase} {end}')
[[ $verdict == Failed:* ]] || die "the Rollout aborted, but not on its analysis: $run $verdict ($phase)"
pass "v0.2.0 aborted: Rollout $phase; ${run#*/} $verdict"

# ---------------------------------------------------------------- 4. stable kept serving
door=$(kube -n gateway get gateway front-door -o jsonpath='{.status.addresses[0].value}')
codes=$(for _ in $(seq 20); do
  curl -s -o /dev/null -m 10 -w '%{http_code}\n' -H "Host: $HOST" "http://$door/" || echo 000
done | sort | uniq -c | xargs)
[[ $codes == "20 200" ]] || die "after the abort the front door answered $HOST with: $codes (count code)"
pass "after the abort the front door answers $HOST: 20 of 20 200"
end=$((SECONDS + PROBE_SECONDS + 180))
until [[ "$(kube -n "$NS" get job stable-probe -o jsonpath='{.status.succeeded}{.status.failed}')" == 1 ]]; do
  ((SECONDS < end)) || die "the probe Job didn't finish"
  sleep 5
done
probes=$(kube -n "$NS" logs job/stable-probe | grep '^probes of stable:' || true)
[[ "$(kube -n "$NS" get job stable-probe -o jsonpath='{.status.succeeded}')" == 1 ]] \
  || die "stable didn't answer every probe: ${probes:-no summary from the probe}"
pass "${probes:?the probe printed no summary}"

kube delete namespace "$NS" --wait=false >/dev/null
pass "canary drill: v0.2.0 aborted on its analysis, stable served throughout ($NS deleted)"

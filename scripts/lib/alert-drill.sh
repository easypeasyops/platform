# shellcheck shell=bash
# alert_drill (PT-303; RUNBOOK, The chaos drill): a cloud run sets off a real platform fault
# and fails unless its alert reaches Alertmanager's receiver, firing and then resolved.
# Through scripts/cloud-run.sh <provider> alert-drill, after watchdog_check (whose receiver,
# watchdog-probe/watchdog-probe, it reads), with e2e-checks.sh sourced.
#
# The fault is the chaos drill's own (deploy/platform/chaos-drill/drill.py, run as a Job from
# its CronJob, which Argo CD deployed): External Secrets' scrape cut, its controller's pod
# deleted, ExternalSecretsDown awaited in Alertmanager, the scrape let back in, the alert
# resolved. The rule waits 10 minutes, about 13 for the whole drill, which a run under 45
# minutes can't spare (EKS took 42 without it, 2026-12-15). So for the run only, a copy of
# the live rule, its expression and labels as Argo CD synced them, with `for` shortened to
# ALERT_DRILL_FOR: the PrometheusRule external-secrets/alert-drill, which Argo CD doesn't
# track. A route of its own sends the alert to the Watchdog's receiver with sendResolved.
ALERT_DRILL_FOR=1m
ALERT_DRILL_FIRE_WITHIN=300 # the drill's DRILL_FIRE_WITHIN: the shortened rule, and room
ALERT_DRILL_WAIT=780        # seconds for the Job: 120 to reach, 300 + 60 + 300 by its deadlines
# (a fresh cluster has no policy left to remove); with the waits around it, under the step's 20 minutes

ALERT_DRILL_JOB="" # the chaos drill's Job, once created

# A failed drill can leave its Job running with the scrape still cut (the wait gave up):
# deleting the Job stops it (its SIGTERM restores the scrape) and the policy goes too, so a
# later drill doesn't meet the fault (PT-316).
alert_drill_cleanup() {
  local rc=$?
  kubectl -n external-secrets delete prometheusrule alert-drill --ignore-not-found >/dev/null || true
  kubectl -n monitoring delete alertmanagerconfig alert-drill-probe --ignore-not-found >/dev/null || true
  if ((rc != 0)) && [[ -n $ALERT_DRILL_JOB ]]; then
    kubectl -n monitoring delete job "$ALERT_DRILL_JOB" --ignore-not-found --wait=false >/dev/null || true
    kubectl -n external-secrets delete networkpolicy chaos-drill --ignore-not-found --wait=false >/dev/null || true
  fi
}

alert_drill() {
  local ns=$WATCHDOG_PROBE_NS manifest job phase log firing="" resolved="" end
  kube -n "$ns" get pod/watchdog-probe >/dev/null \
    || die "alert drill: no receiver $ns/watchdog-probe (the Watchdog step makes it)"
  trap alert_drill_cleanup EXIT
  manifest=$(mktemp)
  kube -n external-secrets get prometheusrule external-secrets -o json | jq --arg for "$ALERT_DRILL_FOR" --arg ns "$ns" '
    {apiVersion: "v1", kind: "List", items: [
      {apiVersion: .apiVersion, kind: .kind, metadata: {name: "alert-drill", namespace: "external-secrets"},
        spec: {groups: [{name: "alert-drill", rules: [.spec.groups[].rules[]
          | select(.alert == "ExternalSecretsDown") | .for = $for]}]}},
      {apiVersion: "monitoring.coreos.com/v1alpha1", kind: "AlertmanagerConfig",
        metadata: {name: "alert-drill-probe", namespace: "monitoring"},
        spec: {route: {receiver: "probe", matchers: [{name: "alertname", value: "ExternalSecretsDown", matchType: "="}],
            groupWait: "0s", groupInterval: "30s", repeatInterval: "1h"},
          receivers: [{name: "probe", webhookConfigs: [{url: "http://watchdog-probe.\($ns).svc:8080/", sendResolved: true}]}]}}]}' >"$manifest"
  [[ $(jq '.items[0].spec.groups[0].rules | length' "$manifest") == 1 ]] \
    || die "alert drill: no rule ExternalSecretsDown in external-secrets/external-secrets"
  kube apply -f "$manifest" >/dev/null
  # Both loaded before the fault: the rule in Prometheus, the route in Alertmanager.
  until_loaded() {
    kube get --raw "$PROM/api/v1/rules?type=alert" | jq -e '.data.groups[] | select(.name == "alert-drill")' >/dev/null \
      && kube get --raw /api/v1/namespaces/monitoring/services/http:kps-alertmanager:9093/proxy/api/v2/status \
      | jq -e '.config.original | contains("alert-drill-probe")' >/dev/null
  }
  end=$((SECONDS + 180))
  until until_loaded 2>/dev/null; do
    ((SECONDS < end)) || die "alert drill: the rule or the route not loaded after 180s"
    sleep 5
  done
  pass "alert drill: ExternalSecretsDown with for: $ALERT_DRILL_FOR loaded, routed to $ns's receiver"

  job=alert-drill-$(date +%s)
  kube -n monitoring create job "$job" --from=cronjob/chaos-drill --dry-run=client -o json \
    | jq --arg s "$ALERT_DRILL_FIRE_WITHIN" '.spec.template.spec.containers[0].env += [{name: "DRILL_FIRE_WITHIN", value: $s}]' >"$manifest"
  kube create -f "$manifest" >/dev/null
  ALERT_DRILL_JOB=$job
  rm -f "$manifest"
  end=$((SECONDS + ALERT_DRILL_WAIT))
  while :; do
    phase=$(kube -n monitoring get job "$job" -o jsonpath='{.status.succeeded}/{.status.failed}')
    [[ $phase == 1/* || $phase == */1 ]] && break
    ((SECONDS < end)) || break
    sleep 10
  done
  log=$(kubectl -n monitoring logs "job/$job" --tail=20 2>&1 || true)
  echo "$log"
  [[ $phase == 1/* ]] || die "alert drill: the chaos drill failed: $(grep -m1 FAIL: <<<"$log" || tail -1 <<<"$log")"
  # The resolved notification leaves at the group's next flush (groupInterval 30s).
  end=$((SECONDS + 120))
  while :; do
    log=$(kube -n "$ns" logs --timestamps pod/watchdog-probe | grep -E ' delivered .*\bExternalSecretsDown\b' || true)
    firing=$(grep -m1 ' firing$' <<<"$log" | cut -d' ' -f1 || true)
    resolved=$(grep -m1 ' resolved$' <<<"$log" | cut -d' ' -f1 || true)
    [[ -n $firing && -n $resolved ]] && break
    ((SECONDS < end)) || break
    sleep 5
  done
  echo "${log:-the receiver got no ExternalSecretsDown}"
  [[ -n $firing ]] || die "alert drill: Alertmanager fired ExternalSecretsDown, but $ns's receiver never got it"
  [[ -n $resolved && $firing < $resolved ]] \
    || die "alert drill: $ns's receiver got ExternalSecretsDown firing at $firing, not resolved after it"
  pass "alert drill: $ns's receiver got ExternalSecretsDown firing at $firing, resolved at $resolved"
}

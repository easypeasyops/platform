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

# slack_drill (PT-340; RUNBOOK, The drill's `slack` fault): a send Slack refuses is caught.
# The on-call drill's OncallDrillSlackRefused posted to Alertmanager, whose
# drill-refused-slack receiver (deploy/kind/monitoring-values.yaml, every profile's) sends it
# with a token Slack answers invalid_auth, until the stack's AlertmanagerFailedToSendAlerts
# for those sends reaches the Watchdog's receiver. A copy of the live rule
# (monitoring/kps-alertmanager.rules) with `for` shortened to SLACK_DRILL_FOR, as
# alert_drill's, and a route of its own for integration="slack", reason="clientError" only
# (a refusal's reason): a cloud run's other sends fail too, the laptop's Watchdog webhook and
# the Slack receivers whose token file a run without Slack doesn't mount (fileReadError), and
# must not stand in for the refusal. Firing only: the rule's 15-minute rate keeps it up long
# after the sends stop, so the run doesn't wait for it to resolve.
SLACK_DRILL_FOR=1m
SLACK_DRILL_FIRE_WITHIN=420 # seconds: a scrape or two, an evaluation, the `for`, the send
SLACK_DRILL_ALERT=OncallDrillSlackRefused # scripts/oncall-drill.py's SLACK_ALERT
SLACK_DRILL_FAILED=AlertmanagerFailedToSendAlerts
SLACK_DRILL_AM=/api/v1/namespaces/monitoring/services/http:kps-alertmanager:9093/proxy
SLACK_DRILL_POSTED="" # set once the drill's alert is posted: the cleanup resolves it
SLACK_DRILL_PORT=19093 # the port-forward's local end, apart from traces_check's

# slack_drill_post <seconds from now>: the drill's alert to Alertmanager until then; 0 resolves it.
# Through a port-forward with curl, as traces_check's OTLP span, in JSON: kubectl's raw POST
# through the API server's proxy got UnsupportedMediaType from Alertmanager (run 50907575886).
# Returns 1, not die: the cleanup calls it too, and must go on to the deletes.
slack_drill_post() {
  local body code="" pf pid
  body=$(jq -nc --arg name "$SLACK_DRILL_ALERT" --argjson in "$1" '[{labels: {alertname: $name, severity: "none"},
    annotations: {summary: "Cloud run (PT-340): sends Slack refuses"}, endsAt: (now + $in | todate)}]')
  pf=$(mktemp)
  kubectl -n monitoring port-forward service/kps-alertmanager "$SLACK_DRILL_PORT:9093" >"$pf" 2>&1 &
  pid=$!
  for _ in $(seq 1 30); do # the port-forward takes a moment to listen
    code=$(curl -s -o /dev/null -w '%{http_code}' -m 5 -X POST -H 'Content-Type: application/json' \
      -d "$body" "http://127.0.0.1:$SLACK_DRILL_PORT/api/v2/alerts" || true)
    [[ $code == 200 ]] && break
    sleep 2
  done
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true # its port free for the next post
  if [[ $code != 200 ]]; then
    echo "slack drill: Alertmanager answered ${code:-nothing} to the drill's alert; port-forward: $(grep -v '^Forwarding\|^Handling' "$pf" | head -c 400 | tr "\n" " ")" >&2
    rm -f "$pf"
    return 1
  fi
  rm -f "$pf"
}

slack_drill_cleanup() {
  [[ -z $SLACK_DRILL_POSTED ]] || slack_drill_post 0 || true
  kubectl -n monitoring delete prometheusrule slack-drill --ignore-not-found >/dev/null || true
  kubectl -n monitoring delete alertmanagerconfig slack-drill-probe --ignore-not-found >/dev/null || true
}

slack_drill() {
  local ns=$WATCHDOG_PROBE_NS manifest query before line="" end
  kube -n "$ns" get pod/watchdog-probe >/dev/null \
    || die "slack drill: no receiver $ns/watchdog-probe (the Watchdog step makes it)"
  trap slack_drill_cleanup EXIT
  manifest=$(mktemp)
  kube -n monitoring get prometheusrule kps-alertmanager.rules -o json | jq --arg for "$SLACK_DRILL_FOR" --arg ns "$ns" --arg alert "$SLACK_DRILL_FAILED" '
    {apiVersion: "v1", kind: "List", items: [
      {apiVersion: .apiVersion, kind: .kind, metadata: {name: "slack-drill", namespace: "monitoring"},
        spec: {groups: [{name: "slack-drill", rules: [.spec.groups[].rules[]
          | select(.alert == $alert) | .for = $for]}]}},
      {apiVersion: "monitoring.coreos.com/v1alpha1", kind: "AlertmanagerConfig",
        metadata: {name: "slack-drill-probe", namespace: "monitoring"},
        spec: {route: {receiver: "probe", matchers: [{name: "alertname", value: $alert, matchType: "="},
              {name: "integration", value: "slack", matchType: "="}, {name: "reason", value: "clientError", matchType: "="}],
            groupWait: "0s", groupInterval: "30s", repeatInterval: "1h"},
          receivers: [{name: "probe", webhookConfigs: [{url: "http://watchdog-probe.\($ns).svc:8080/", sendResolved: false}]}]}}]}' >"$manifest"
  [[ $(jq '.items[0].spec.groups[0].rules | length' "$manifest") == 1 ]] \
    || die "slack drill: no rule $SLACK_DRILL_FAILED in monitoring/kps-alertmanager.rules"
  # No refused Slack send before the drill's own, or its alert could be another's.
  query=$(jq -rn '"increase(alertmanager_notifications_failed_total{integration=\"slack\",reason=\"clientError\"}[15m]) > 0" | @uri')
  before=$(kube get --raw "$PROM/api/v1/query?query=$query" | jq -r '.data.result | if type == "array" then length else "no answer" end')
  [[ $before == 0 ]] \
    || die "slack drill: Slack sends refused before the drill (Prometheus: ${before:-no answer}), so its alert couldn't be told apart"
  kube apply -f "$manifest" >/dev/null
  rm -f "$manifest"
  until_loaded() {
    kube get --raw "$PROM/api/v1/rules?type=alert" | jq -e '.data.groups[] | select(.name == "slack-drill")' >/dev/null \
      && kube get --raw "$SLACK_DRILL_AM/api/v2/status" | jq -e '.config.original | contains("slack-drill-probe")' >/dev/null
  }
  end=$((SECONDS + 180))
  until until_loaded 2>/dev/null; do
    ((SECONDS < end)) || die "slack drill: the rule or the route not loaded after 180s"
    sleep 5
  done
  pass "slack drill: $SLACK_DRILL_FAILED with for: $SLACK_DRILL_FOR loaded, refused Slack sends routed to $ns's receiver"

  slack_drill_post $((SLACK_DRILL_FIRE_WITHIN + 120)) \
    || die "slack drill: $SLACK_DRILL_ALERT not posted to Alertmanager" # it ends by itself if the run dies first
  SLACK_DRILL_POSTED=1
  end=$((SECONDS + SLACK_DRILL_FIRE_WITHIN))
  while :; do
    line=$(kube -n "$ns" logs --timestamps pod/watchdog-probe | grep -m1 -E " delivered .*\b$SLACK_DRILL_FAILED\b.* firing$" || true)
    [[ -n $line ]] && break
    ((SECONDS < end)) || break
    sleep 10
  done
  if [[ -z $line ]]; then
    kubectl -n monitoring logs statefulset/alertmanager-kps-alertmanager -c alertmanager --tail=40 | grep -i slack || true
    die "slack drill: no $SLACK_DRILL_FAILED for refused Slack sends at $ns's receiver in ${SLACK_DRILL_FIRE_WITHIN}s (Alertmanager's Slack log above)"
  fi
  pass "slack drill: Slack refused $SLACK_DRILL_ALERT's sends, and $SLACK_DRILL_FAILED reached $ns's receiver at ${line%% *}"
}

# shellcheck shell=bash
# The e2e's checks on one app namespace, on whatever cluster the current kube context is:
# kind's e2e (scripts/kind-e2e.sh) runs them after deploying the app itself, and the weekly
# GKE run (PT-120) on each namespace Argo CD deployed. One copy, so both judge the same.
#
#   e2e_checks <namespace> <front door URL> [<tools URL>]   # e.g. http://127.0.0.1:8080,
#                                             # the users port; the tools listener's for a
#                                             # route on it (servicemonitor), else skipped
#   e2e_diagnostics <namespace> <app>         # the namespace's state, for a failed run
#   traces_check [<namespace> <front door URL> <app>]   # once per cluster: a span reaches
#                                             # Tempo; with an app, its own span too
#   watchdog_check                            # once per cluster: Alertmanager delivers
#                                             # the Watchdog to a receiver of the check's
#
# The checks: every Deployment, StatefulSet and Rollout Ready; the front door routes each
# HTTPRoute hostname to the app; Prometheus scrapes every target of each ServiceMonitor and
# PodMonitor, all up; Prometheus has loaded each PrometheusRule's groups; NetworkPolicy is
# enforced on each app Service (netpol_probe); the admission policies refuse a foreign image
# and one without provenance (admission_refuses). A failed check exits (die).
# shellcheck source=scripts/lib/platform-config.sh
. "$(dirname "${BASH_SOURCE[0]}")/platform-config.sh"
PROM=/api/v1/namespaces/monitoring/services/http:kps-prometheus:9090/proxy

pass() { echo "ok   $* (${SECONDS}s)"; }
die() { echo "FAIL: $*" >&2; exit 1; }

# kube <kubectl arguments>: kubectl, tried again while the API server can't be reached. GKE
# resizes a new zonal control plane once the platform's load arrives, and its API server
# refuses connections for moments while it does (run 46761863944); the GKE run checks
# during the resize rather than waiting it out, up to 8 minutes (PT-146). Up to 20 tries,
# 6 s apart. Any other error fails at once, as kubectl's own, with its message.
KUBE_UNREACHABLE='connection refused|was refused|server is currently unable|unexpected EOF|TLS handshake timeout|i/o timeout|connection reset by peer'
kube() {
  local try rc err
  err=$(mktemp)
  for try in $(seq 1 20); do
    rc=0
    kubectl "$@" 2>"$err" || rc=$?
    if ((rc == 0 || try == 20)) || ! grep -qE "$KUBE_UNREACHABLE" "$err"; then break; fi
    echo "kubectl $1: the API server can't be reached (try $try of 20), again in 6 s: $(head -c 200 "$err" | tr '\n' ' ')" >&2
    sleep 6
  done
  cat "$err" >&2
  rm -f "$err"
  return "$rc"
}

# workload_replicas <namespace> <workload>...: their spec.replicas, summed. kubectl answers
# one name with the object itself and several with a List (PT-159); a workload without
# spec.replicas runs 1, as Kubernetes defaults it.
workload_replicas() {
  local ns=$1
  shift
  kube -n "$ns" get "$@" -o json | jq '[if .items then .items[] else . end | .spec.replicas // 1] | add // 0'
}

# netpol_probe <namespace> <service>: from a pod in a namespace of its own (no app label, so
# the admission policies don't apply, and not monitoring), the Service's http port answers and
# its metrics port doesn't (PT-153). The chart's NetworkPolicy admits only Prometheus to the
# metrics port, and step 3 showed Prometheus gets through; the http answer shows the probe's
# network works, so the refusal is the policy's. A CNI that stores NetworkPolicies without
# enforcing them (EKS's VPC CNI unless turned on) fails here.
NETPOL_PROBE_NS=e2e-netpol-probe
NETPOL_PROBE_IMAGE=python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67
# Prints "<port> open" or "<port> closed <why>" for each port given after the host.
NETPOL_PROBE_PY='
import socket, sys
for port in sys.argv[2:]:
    try:
        socket.create_connection((sys.argv[1], int(port)), timeout=5).close()
        print(port, "open")
    except OSError as e:
        print(port, "closed", e)
'
netpol_probe() {
  local ns=$1 svc=$2 http metrics overrides out policies
  http=$(kube -n "$ns" get service "$svc" -o jsonpath='{.spec.ports[?(@.name=="http")].port}')
  metrics=$(kube -n "$ns" get service "$svc" -o jsonpath='{.spec.ports[?(@.name=="metrics")].port}')
  kube create namespace "$NETPOL_PROBE_NS" --dry-run=client -o yaml | kube apply -f - >/dev/null
  # As in watchdog_check: a bare pod is refused until the namespace has its service account.
  kube -n "$NETPOL_PROBE_NS" wait --for=create serviceaccount/default --timeout=60s >/dev/null
  # Restricted Pod Security, as any namespace may require it. --overrides replaces the
  # container whole (run 47042260154), so it carries the image and command too.
  overrides=$(jq -nc --arg image "$NETPOL_PROBE_IMAGE" --arg code "$NETPOL_PROBE_PY" \
    --arg host "$svc.$ns.svc.cluster.local" --arg http "$http" --arg metrics "$metrics" '{spec: {
      securityContext: {runAsNonRoot: true, runAsUser: 65534, seccompProfile: {type: "RuntimeDefault"}},
      containers: [{name: "probe", image: $image, command: ["python", "-c", $code, $host, $http, $metrics],
        securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: ["ALL"]}}}]}}')
  out=$(kube -n "$NETPOL_PROBE_NS" run "probe-$svc-$RANDOM" --rm -i --quiet --restart=Never \
    --image="$NETPOL_PROBE_IMAGE" --overrides="$overrides")
  # The policies in the namespace that name the metrics port, for the log.
  policies=$(kube -n "$ns" get networkpolicy -o json | jq -r --argjson p "$metrics" \
    '[.items[] | select(any(.spec.ingress[]?.ports[]?; .port == $p)) | .metadata.name] | join(",")')
  grep -q "^$http open" <<<"$out" \
    || die "netpol: $svc's http port $http doesn't answer from $NETPOL_PROBE_NS, so a refusal would prove nothing: $(xargs <<<"$out")"
  [[ -n "$policies" ]] || policies="(none on port $metrics: the chart's is $svc)"
  grep -q "^$metrics closed" <<<"$out" \
    || die "netpol: $svc's metrics port $metrics answered from $NETPOL_PROBE_NS: NetworkPolicy $policies isn't enforced"
  pass "netpol: $svc answers on $http and refuses $metrics from $NETPOL_PROBE_NS (NetworkPolicy $policies)"
}

# traces_check: where the traces path runs (components.traces, cluster.sh's TRACES=1; PT-174),
# a span sent to the collector over OTLP is found in Tempo by its trace ID, so the collector
# takes OTLP, hands it on, and Tempo keeps it and answers for it. Through port-forwards to
# both Services, which no NetworkPolicy sees: the policies are tests/test_platform.py's.
# Without the collector (the laptop, TRACES off) there is nothing to check.
# With an app (PT-181): a request to it through the front door, on its HTTPRoute's first
# hostname, carries a W3C traceparent with a trace ID of the check's own; the app continues
# that trace, so its span, with service.name <app>, is in Tempo under that ID. The front door
# makes no span, so the span is the app's, sent through the collector over its NetworkPolicy.
TRACES_NS=traces
traces_check() {
  local ns=${1:-} front_door=${2:-} app=${3:-}
  local trace span now body code found pf host services pids=()
  if ! kube -n "$TRACES_NS" get deployment trace-collector >/dev/null 2>&1; then
    echo "skip traces: no collector in $TRACES_NS (TRACES off)"
    return 0
  fi
  kube -n "$TRACES_NS" rollout status deployment/trace-collector --timeout=180s >/dev/null
  kube -n "$TRACES_NS" rollout status statefulset/tempo --timeout=180s >/dev/null
  pf=$(mktemp) # the port-forwards' own errors, for a failure's message
  kubectl -n "$TRACES_NS" port-forward service/trace-collector 14318:4318 >"$pf" 2>&1 &
  pids+=($!)
  kubectl -n "$TRACES_NS" port-forward service/tempo 13200:3200 >>"$pf" 2>&1 &
  pids+=($!)
  trace=$(openssl rand -hex 16) span=$(openssl rand -hex 8) now=$(date +%s)
  # One span, as an app's SDK would send it (OTLP/HTTP, JSON).
  body=$(jq -nc --arg trace "$trace" --arg span "$span" --arg start "${now}000000000" \
    --arg end "${now}500000000" '{resourceSpans: [{
      resource: {attributes: [{key: "service.name", value: {stringValue: "e2e-traces-check"}}]},
      scopeSpans: [{spans: [{traceId: $trace, spanId: $span, name: "e2e-traces-check", kind: 2,
        startTimeUnixNano: $start, endTimeUnixNano: $end}]}]}]}')
  code=""
  for _ in $(seq 1 30); do # the port-forward takes a moment to listen
    code=$(curl -s -o /dev/null -w '%{http_code}' -m 5 -X POST -H 'Content-Type: application/json' \
      -d "$body" http://127.0.0.1:14318/v1/traces || true)
    [[ "$code" == 200 ]] && break
    sleep 2
  done
  [[ "$code" == 200 ]] || { kill "${pids[@]}" 2>/dev/null; die "traces: the collector answered ${code:-nothing} to an OTLP span; port-forward: $(grep -v '^Forwarding\|^Handling' "$pf" | head -c 400 | tr "\n" " ")"; }
  found=""
  for _ in $(seq 1 30); do # the collector batches, then Tempo's live store has it
    if curl -sf -m 5 "http://127.0.0.1:13200/api/v2/traces/$trace" | grep -q e2e-traces-check; then
      found=1
      break
    fi
    sleep 2
  done
  [[ -n "$found" ]] || { kill "${pids[@]}" 2>/dev/null; die "traces: trace $trace, sent to the collector, isn't in Tempo after 60 s"; }
  pass "traces: trace $trace, sent to the collector over OTLP, found in Tempo by its ID"
  if [[ -n "$app" ]]; then
    host=$(kube -n "$ns" get httproute -o json \
      | jq -r '[.items[] | select(.spec.parentRefs[0].sectionName // "" | contains("tools") | not) | .spec.hostnames[]?][0] // ""')
    [[ -n "$host" ]] || { kill "${pids[@]}" 2>/dev/null; die "traces: no HTTPRoute hostname on the users' listener in $ns to send $app a request"; }
    trace=$(openssl rand -hex 16) span=$(openssl rand -hex 8)
    code=$(curl -s -o /dev/null -w '%{http_code}' -m 10 -H "Host: $host" \
      -H "traceparent: 00-$trace-$span-01" "$front_door/" || true)
    services=""
    for _ in $(seq 1 30); do # the SDK batches (5 s), then the collector, then Tempo
      services=$(curl -sf -m 5 "http://127.0.0.1:13200/api/v2/traces/$trace" \
        | jq -r '[.. | objects | select(.key? == "service.name") | .value.stringValue] | unique | join(",")' || true)
      [[ ",$services," == *",$app,"* ]] && break
      sleep 2
    done
    kill "${pids[@]}" 2>/dev/null || true
    [[ ",$services," == *",$app,"* ]] \
      || die "traces: a request to http://$host/ (HTTP ${code:-none}) with trace $trace: no span of $app in Tempo after 60 s (services in the trace: ${services:-none}); $app's log: $(kubectl -n "$ns" logs -l "app.kubernetes.io/instance=$app" --tail=5 2>&1 | grep -i -E 'otlp|export|trace' | head -c 300)"
    pass "traces: a request to http://$host/ (HTTP $code), trace $trace, found in Tempo with $app's span"
    trace_logs_check "$ns" "$app" "$trace"
  fi
  kill "${pids[@]}" 2>/dev/null || true
}

# trace_logs_check <namespace> <app> <trace>: the app logged a line under the trace ID of its
# span, and VictoriaLogs has it as the line's trace_id field: the join Grafana's links make
# between a trace and its logs (PT-192; RUNBOOK, Follow one request). Asked of every app that
# sends spans. Without VictoriaLogs (MONITORING=0) nothing is asked.
vl_count() { # vl_count <LogsQL>: how many lines match, from the port-forward below
  curl -sf -m 5 http://127.0.0.1:19428/select/logsql/query \
    --data-urlencode "query=$1 | stats count() n" | jq -r '.n // 0' 2>/dev/null || echo 0
}
trace_logs_check() {
  local ns=$1 app=$2 trace=$3 pid n=0 any stream
  if ! kube -n monitoring get statefulset victoria-logs >/dev/null 2>&1; then
    echo "skip trace logs: no VictoriaLogs in monitoring (MONITORING off)"
    return 0
  fi
  kubectl -n monitoring port-forward service/victoria-logs 19428:9428 >/dev/null 2>&1 &
  pid=$!
  stream="{kubernetes.pod_namespace=\"$ns\"}"
  for _ in $(seq 1 30); do # the collector sends a line within seconds
    n=$(vl_count "$stream trace_id:=\"$trace\"")
    [[ "$n" -gt 0 ]] && break
    sleep 2
  done
  # For the message: does the app put a trace_id on any line at all?
  [[ "$n" -gt 0 ]] || any=$(vl_count "$stream _time:15m trace_id:*")
  kill "$pid" 2>/dev/null || true
  [[ "$n" -gt 0 ]] \
    || die "trace logs: no line of $app in VictoriaLogs with its span's trace_id $trace after 60 s ($any line(s) of $app in 15 min carry a trace_id at all; none: it logs none)"
  pass "trace logs: $n line(s) of $app in VictoriaLogs with trace_id $trace"
}

# admission_refuses <namespace> <policy> <image>: a server-side dry-run create of a Pod running
# the image in the namespace is refused, and the refusal names the policy (PT-171). The policies
# are tested offline (tests/test_admission_policies.py); this shows they are live in the app's
# namespace: the webhook registered, the namespace selected, the action Deny. The Pod passes Pod
# Security "restricted", so only an image policy can refuse it, and a dry-run stores nothing.
admission_refuses() {
  local ns=$1 policy=$2 image=$3 out
  out=$(jq -nc --arg image "$image" '{apiVersion: "v1", kind: "Pod", metadata: {name: "e2e-admission-probe"},
      spec: {automountServiceAccountToken: false,
        securityContext: {runAsNonRoot: true, runAsUser: 65532, seccompProfile: {type: "RuntimeDefault"}},
        containers: [{name: "probe", image: $image,
          securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: ["ALL"]}}}]}}' \
    | kube -n "$ns" create --dry-run=server -f - 2>&1) \
    && die "admission: $ns admitted $image: $policy didn't refuse it"
  grep -q "denied the request: Policy $policy " <<<"$out" \
    || die "admission: $image in $ns was refused, but not by $policy: $(head -c 400 <<<"$out")"
  pass "admission: $ns refuses $image ($policy)"
}

# watchdog_check: Alertmanager delivers the stack's always-firing Watchdog (PT-287). Once per
# cluster, on the e2e's and the cloud run's own clusters, never the laptop's: a webhook
# receiver of its own in namespace watchdog-probe, and an AlertmanagerConfig in monitoring
# that sends it Watchdog. The operator puts that route first, with `continue`, so the
# platform's own routes still get the alert, and Alertmanager's namespace adds no namespace
# matcher (alertmanagerConfigMatcherStrategy, deploy/kind/monitoring-values.yaml). It waits
# up to 5 minutes for one delivery; none fails with Alertmanager's log.
WATCHDOG_PROBE_NS=watchdog-probe
WATCHDOG_PROBE_PY='
import http.server, json
class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        names = sorted({a["labels"].get("alertname", "") for a in body.get("alerts", [])})
        print("delivered", body.get("receiver"), ",".join(names), body.get("status"), flush=True)
        self.send_response(200)
        self.end_headers()
    def log_message(self, *args):
        pass
http.server.HTTPServer(("", 8080), Handler).serve_forever()
'
watchdog_check() {
  local ns=$WATCHDOG_PROBE_NS line="" manifest
  # From a file, not stdin: kube's retry through a resizing control plane reads it again.
  manifest=$(mktemp)
  kubectl create namespace "$ns" --dry-run=client -o yaml >"$manifest"
  kube apply -f "$manifest" >/dev/null
  # Kubernetes makes a namespace's default service account a moment later, and refuses a pod
  # until then (EKS run 52505450928, PT-415).
  kube -n "$ns" wait --for=create serviceaccount/default --timeout=60s >/dev/null
  jq -nc --arg ns "$ns" --arg image "$NETPOL_PROBE_IMAGE" --arg code "$WATCHDOG_PROBE_PY" '{apiVersion: "v1", kind: "List", items: [
    {apiVersion: "v1", kind: "Pod", metadata: {name: "watchdog-probe", namespace: $ns, labels: {app: "watchdog-probe"}},
      spec: {securityContext: {runAsNonRoot: true, runAsUser: 65534, seccompProfile: {type: "RuntimeDefault"}},
        containers: [{name: "probe", image: $image, command: ["python", "-c", $code], ports: [{containerPort: 8080}],
          securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: ["ALL"]}}}]}},
    {apiVersion: "v1", kind: "Service", metadata: {name: "watchdog-probe", namespace: $ns},
      spec: {selector: {app: "watchdog-probe"}, ports: [{port: 8080}]}},
    {apiVersion: "monitoring.coreos.com/v1alpha1", kind: "AlertmanagerConfig",
      metadata: {name: "watchdog-probe", namespace: "monitoring"},
      spec: {route: {receiver: "probe", matchers: [{name: "alertname", value: "Watchdog", matchType: "="}],
          groupWait: "0s", groupInterval: "1m", repeatInterval: "1m"},
        receivers: [{name: "probe", webhookConfigs: [{url: "http://watchdog-probe.\($ns).svc:8080/", sendResolved: false}]}]}}]}' >"$manifest"
  kube apply -f "$manifest" >/dev/null
  rm -f "$manifest"
  kube -n "$ns" wait pod/watchdog-probe --for=condition=Ready --timeout=180s >/dev/null
  for _ in $(seq 1 60); do # the operator's new config, Alertmanager's reload, then the send
    line=$(kube -n "$ns" logs pod/watchdog-probe | grep -m1 -E '^delivered .*\bWatchdog\b' || true)
    [[ -n "$line" ]] && break
    sleep 5
  done
  if [[ -z "$line" ]]; then
    kubectl -n monitoring get alertmanager -o jsonpath='{range .items[*]}{.metadata.name}:{range .status.conditions[*]} {.type}={.status} {.reason} {.message}{end}{"\n"}{end}' || true
    kubectl -n monitoring logs statefulset/alertmanager-kps-alertmanager -c alertmanager --tail=40 || true
    kubectl -n monitoring logs deploy/kps-operator --tail=40 | grep -i alertmanager || true
    die "watchdog: no Watchdog delivered to $ns's receiver in 5 minutes (Alertmanager's state and log above)"
  fi
  pass "watchdog: Alertmanager delivered the Watchdog to $ns's receiver ($line)"
}

e2e_diagnostics() {
  local ns=$1 app=$2
  echo "--- $ns ---"
  kubectl -n "$ns" get all,externalsecret,httproute,servicemonitor,podmonitor,prometheusrule -o wide || true
  kubectl -n "$ns" get events --sort-by=.lastTimestamp | tail -30 || true
  kubectl -n "$ns" describe pods | grep -A15 -E '^(Name:|Conditions:|Events:)' | head -150 || true
  kubectl -n "$ns" logs -l "app.kubernetes.io/instance=$app" --all-containers --prefix --tail=30 || true
  kubectl -n "$ns" get externalsecret -o jsonpath='{range .items[*]}{.metadata.name}: {.status.conditions[*].message}{"\n"}{end}' || true
  kubectl -n "$ns" get httproute -o jsonpath='{range .items[*]}{.metadata.name}:{range .status.parents[*].conditions[*]} {.type}={.status} ({.message}){end}{"\n"}{end}' || true
  kubectl -n "$ns" get policyreport -o wide 2>/dev/null || true
  kubectl describe nodes | sed -n '/^Allocated resources:/,/^Events:/p' || true
}

e2e_checks() {
  local ns=$1 front_door=$2 tools=${3:-} listener url
  local workloads rollouts r w all hosts h code monitors m state groups missing loaded replicas
  local services s app

  # -------------------------------------------------------------- 1. workloads ready
  workloads=$(kube -n "$ns" get deployment,statefulset -o name)
  for w in $workloads; do kube -n "$ns" rollout status "$w" --timeout=180s >/dev/null; done
  rollouts=$(kube -n "$ns" get rollouts.argoproj.io -o name 2>/dev/null || true)
  for r in $rollouts; do
    kube -n "$ns" wait "$r" --for=jsonpath='{.status.phase}'=Healthy --timeout=300s >/dev/null
  done
  all=$(echo "$workloads $rollouts" | xargs)
  [[ -n "$all" ]] || die "no Deployment, StatefulSet or Rollout in $ns"
  pass "ready: $all"

  # -------------------------------------------------------------- 2. front door
  # Any answer but 404 (what the Gateway gives a hostname no route takes) and 5xx: the
  # request reached the app.
  # Each hostname on its route's listener: the users' (no sectionName), or the tools'.
  hosts=$(kube -n "$ns" get httproute -o json \
    | jq -r '.items[] | (.spec.parentRefs[0].sectionName // "") as $l | .spec.hostnames[]? | "\(.)|\($l)"')
  for h in $hosts; do
    listener=${h#*|} h=${h%%|*} url=$front_door
    if [[ "$listener" == *tools* ]]; then
      [[ -n "$tools" ]] || { echo "skip front door: http://$h/ is on the tools listener"; continue; }
      url=$tools
    fi
    code=""
    for _ in $(seq 1 30); do
      code=$(curl -s -o /dev/null -w '%{http_code}' -m 5 -H "Host: $h" "$url/" || true)
      [[ "$code" =~ ^[234][0-9][0-9]$ && "$code" != 404 ]] && break
      sleep 2
    done
    [[ "$code" =~ ^[234][0-9][0-9]$ && "$code" != 404 ]] || die "front door: http://$h/ answered ${code:-nothing}"
    pass "front door: http://$h/ answers $code"
  done
  [[ -n "$hosts" ]] || echo "skip front door: no HTTPRoute in $ns"

  # -------------------------------------------------------------- 3. metrics targets up
  # Prometheus Operator names each monitor's scrape pool <serviceMonitor|podMonitor>/<ns>/<name>/<n>.
  monitors=$(kube -n "$ns" get servicemonitor,podmonitor -o json 2>/dev/null \
    | jq -r '.items[] | "\(.kind[:1] | ascii_downcase)\(.kind[1:])/\(.metadata.namespace)/\(.metadata.name)/"' || true)
  # A namespace whose workloads are all scaled to zero (dbcanary: only its database runs)
  # has nothing behind its ServiceMonitors; its PodMonitors still have their pods.
  # shellcheck disable=SC2086 # $all: step 1's workloads, one name each
  replicas=$(workload_replicas "$ns" $all)
  for m in $monitors; do
    if [[ "$replicas" == 0 && "$m" == serviceMonitor/* ]]; then
      echo "skip metrics: $m (every workload in $ns is scaled to zero)"
      continue
    fi
    state=""
    for _ in $(seq 1 60); do # a new monitor reaches Prometheus' config within a minute or two
      # A read that fails (the API server briefly refusing, as a new GKE control plane
      # does) is retried like an answer without the targets, not the end of the check.
      state=$(kube get --raw "$PROM/api/v1/targets?state=active" | jq -r --arg m "$m" \
        '[.data.activeTargets[] | select(.scrapePool | startswith($m)) | .health] | "\(length) \(unique | join(","))"' || true)
      [[ "$state" == "0 " || "$state" != *" up" ]] || break
      sleep 3
    done
    [[ "$state" != "0 " && "$state" == *" up" ]] || die "metrics: $m targets (count, health): ${state:-none}"
    pass "metrics: ${state%% *} targets of $m up"
  done
  [[ -n "$monitors" ]] || echo "skip metrics: no ServiceMonitor or PodMonitor in $ns"

  # -------------------------------------------------------------- 4. rules loaded
  groups=$(kube -n "$ns" get prometheusrule -o json 2>/dev/null | jq -r '.items[].spec.groups[].name' || true)
  if [[ -n "$groups" ]]; then
    missing=""
    for _ in $(seq 1 60); do
      loaded=$(kube get --raw "$PROM/api/v1/rules" | jq -r '.data.groups[].name' || true)
      missing=$(comm -23 <(echo "$groups" | sort -u) <(echo "$loaded" | sort -u) | xargs)
      [[ -n "$missing" ]] || break
      sleep 3
    done
    [[ -z "$missing" ]] || die "rules: Prometheus hasn't loaded $missing"
    pass "rules: Prometheus has $(echo "$groups" | wc -l | tr -d ' ') groups of $ns's PrometheusRules"
  else
    echo "skip rules: no PrometheusRule in $ns"
  fi

  # -------------------------------------------------------------- 5. NetworkPolicy enforced
  # Each Service the service chart makes (an http and a metrics port), with pods behind it.
  services=$(kube -n "$ns" get service -o json \
    | jq -r '.items[] | select([.spec.ports[].name] | (index("http") and index("metrics"))) | .metadata.name')
  if [[ "$replicas" == 0 ]]; then
    echo "skip netpol: every workload in $ns is scaled to zero"
  else
    for s in $services; do netpol_probe "$ns" "$s"; done
    [[ -n "$services" ]] || echo "skip netpol: no Service with an http and a metrics port in $ns"
  fi

  # -------------------------------------------------------------- 6. foreign images refused
  # An image from outside the allowed ones, and the namespace's own app from our registry at a
  # digest no release built, so there is no provenance to find.
  app=$(kube get namespace "$ns" -o jsonpath='{.metadata.labels.easypeasyops\.github\.io/app}')
  [[ -n "$app" ]] || die "admission: $ns has no easypeasyops.github.io/app label, so no image policy selects it"
  admission_refuses "$ns" app-allowed-images docker.io/library/busybox:1.37.0
  org=$(platform_config github.org) # PT-279
  admission_refuses "$ns" require-release-provenance \
    "ghcr.io/$org/e2e-unreleased/$app@sha256:$(printf '0%.0s' {1..64})"
}

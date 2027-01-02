#!/usr/bin/env bash
# The node drill (PT-301), a cloud run's step after its checks, on the current kube context:
#
#   scripts/node-drill.sh
#
# Drains the node that holds shortly-staging's database primary while asking shortly's
# /readyz (which pings the database) through the front door every second, then uncordons it.
# It fails if the probes go unanswered for more than NODE_DRILL_MAX_OUTAGE seconds in one
# stretch, if CloudNativePG hasn't promoted
# the replica on the other node within NODE_DRILL_FAILOVER seconds, if the drain doesn't
# finish within NODE_DRILL_DRAIN seconds, or if Argo CD doesn't sync shortly-staging within
# NODE_DRILL_SYNC seconds while the node is still cordoned (PT-302). The other node is full of
# batch pods first (PT-380), and it fails too if none was evicted. The cloud profiles give
# what it needs: two nodes, shortly-staging's two pods (their PodDisruptionBudget the chart's) and two database
# instances, and two front door proxies (appValues, frontDoorReplicas).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# kube, pass, die
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"

NS=shortly-staging
FILLER=node-drill-filler # a namespace of its own, gone at the end
# Seconds unanswered in one stretch: the switchover's. They took 11 to 16 s on the runs that
# passed (2026-12-17), so 30 is about twice the longest; GKE run 49980118013's 51 s, with its
# old primary crashing, fails. Seconds, not probes: a probe that times out takes 3 s, one
# that gets a 503 takes 1 s, so a count meant a different outage on each cloud (PT-316).
MAX_OUTAGE=${NODE_DRILL_MAX_OUTAGE:-30}
FAILOVER=${NODE_DRILL_FAILOVER:-120}    # seconds from the cordon to a new, ready primary
DRAIN=${NODE_DRILL_DRAIN:-420}          # seconds for kubectl drain
SYNC=${NODE_DRILL_SYNC:-300}            # seconds for the sync during the drain (PT-302)

NODE="" PROBER="" FOLLOWERS=() LOG=$(mktemp)
# The batch pods evicted so far.
evictions() {
  kube -n "$FILLER" get events --field-selector reason=Preempted -o json |
    jq '[.items[].involvedObject.name] | unique | length'
}
finish() {
  local rc=$?
  [[ -z "$PROBER" ]] || kill "$PROBER" 2>/dev/null || true
  for f in ${FOLLOWERS[@]+"${FOLLOWERS[@]}"}; do
    pkill -P "$f" 2>/dev/null || true # its kubectl first: orphaned, it would follow on
    kill "$f" 2>/dev/null || true
  done
  [[ -z "$NODE" ]] || kube uncordon "$NODE" >/dev/null || true
  if ((rc != 0)); then
    kubectl -n "$FILLER" get events --field-selector reason=Preempted | tail -40 || true
    kubectl get nodes -o wide || true
    kubectl -n "$NS" get pods,pdb -o wide || true
    kubectl -n "$NS" get clusters.postgresql.cnpg.io -o wide || true
    kubectl get pods -A --field-selector status.phase!=Running,status.phase!=Succeeded || true
    # The switchover's own account (PT-316): the operator since just before the cordon.
    if [[ -n "${cordoned:-}" ]]; then
      echo "--- cnpg-system/cloudnative-pg since the cordon ---"
      # Every replica's: the leader is one of them, and may change during the drill (PT-348).
      kubectl -n cnpg-system logs -l app.kubernetes.io/name=cloudnative-pg --prefix --tail=-1 \
        --since="$(($(date +%s) - cordoned + 30))s" | grep -F "$NS" | tail -150 || true
    fi
  fi
  kubectl delete namespace "$FILLER" --ignore-not-found --wait=false >/dev/null || true
  # What the two instances did (PT-348): when the old primary stopped and released its lease,
  # when the new one took it and promoted, and what the backup plugin did on both, such as each
  # WAL or timeline file PostgreSQL asked it for on the way. On a pass too: a slow cloud is
  # read against a fast one. Not record.query: a statement can hold a secret.
  if [[ -n "${cordoned:-}" ]]; then
    echo "--- $NS/$db: both instances since the cordon ---"
    sort -u "$LOG".db.* | sort -s -k2,2 | jq -Rr 'capture("^\\[pod/(?<pod>[^/]+)/(?<container>[^]]+)\\] (?<at>[^ ]+) (?<line>.*)$")
      | . as $l | (.line | fromjson? | objects)
      | [$l.at, $l.pod, (.logger // $l.container), .msg, .walName, .record.message?, .error, .err]
      | map(select(. != null) | tostring | .[:300]) | join(" ")' |
      awk 'NR <= 1000; END { if (NR > 1000) print "(" NR - 1000 " later lines left out)" }' || true
  fi
}
trap finish EXIT

# What the drill needs, before it drains anything.
nodes=$(kube get nodes -o json | jq '[.items[] | select(any(.status.conditions[]; .type == "Ready" and .status == "True"))] | length')
((nodes >= 2)) || die "the node drill needs two ready nodes; $nodes"
db=$(kube -n "$NS" get clusters.postgresql.cnpg.io -o jsonpath='{.items[0].metadata.name}')
[[ -n "$db" ]] || die "no database Cluster in $NS"
ready=$(kube -n "$NS" get cluster "$db" -o jsonpath='{.status.readyInstances}')
[[ "$ready" == 2 ]] || die "$NS/$db has ${ready:-0} ready instances, not 2 (the profile's appValues)"
primary=$(kube -n "$NS" get cluster "$db" -o jsonpath='{.status.currentPrimary}')
NODE=$(kube -n "$NS" get pod "$primary" -o jsonpath='{.spec.nodeName}')
# CloudNativePG switches over off a cordoned node only to a replica on another node
# (internal/controller/replicas.go); its anti-affinity only prefers that.
others=$(kube -n "$NS" get pods -l "cnpg.io/cluster=$db" -o json |
  jq --arg n "$NODE" '[.items[] | select(.spec.nodeName != $n)] | length')
((others >= 1)) || die "both of $NS/$db's instances are on $NODE: nothing to fail over to"
front_door=$(kube -n gateway get gateway front-door -o jsonpath='{.status.addresses[0].value}')
host=$(kube -n "$NS" get httproute -o jsonpath='{.items[0].spec.hostnames[0]}')
url="http://$front_door/readyz"
code=$(curl -s -o /dev/null -w '%{http_code}' -m 3 -H "Host: $host" "$url" || true)
[[ "$code" == 200 ]] || die "$host/readyz answers ${code:-nothing} before the drill"
echo "primary $primary on $NODE; shortly's pods on: $(kube -n "$NS" get pods \
  -l app.kubernetes.io/name=shortly -o jsonpath='{range .items[*]}{.spec.nodeName} {end}')"
# Whether the drain takes the operator that leads (its lease's holder is <pod>_<uuid>): only then
# does the drill show another taking over (PT-348).
leader=$(kube -n cnpg-system get lease db9c8771.cnpg.io -o jsonpath='{.spec.holderIdentity}' || true)
echo "CloudNativePG's leader: ${leader%%_*} on $(kube -n cnpg-system get pod "${leader%%_*}" \
  -o jsonpath='{.spec.nodeName}' || true)"

# The other node full of batch pods (PT-380): what the drain moves finds room only by evicting
# them. 40 of 250m, more than its 4 CPUs; full once each either runs or has no room.
kube create namespace "$FILLER" >/dev/null
jq -nc --arg node "$NODE" '{
  apiVersion: "apps/v1", kind: "Deployment", metadata: {name: "filler"},
  spec: {replicas: 40, selector: {matchLabels: {app: "filler"}}, template: {
    metadata: {labels: {app: "filler"}},
    spec: {
      priorityClassName: "batch", terminationGracePeriodSeconds: 0,
      affinity: {nodeAffinity: {requiredDuringSchedulingIgnoredDuringExecution: {nodeSelectorTerms: [
        {matchFields: [{key: "metadata.name", operator: "NotIn", values: [$node]}]}]}}},
      containers: [{name: "pause", image: "registry.k8s.io/pause:3.10",
        resources: {requests: {cpu: "250m"}}}]}}}}' >"$LOG.filler"
kube -n "$FILLER" apply -f "$LOG.filler" >/dev/null
filled="" running=0 waiting=0
for _ in $(seq 1 30); do
  read -r running waiting < <(kube -n "$FILLER" get pods -o json | jq -r '
    "\([.items[] | select(.status.phase == "Running")] | length) \([.items[]
      | select(any(.status.conditions[]?; .type == "PodScheduled" and .reason == "Unschedulable"))] | length)"')
  if ((running > 0 && waiting > 0 && running + waiting == 40)); then filled=1 && break; fi
  sleep 4
done
[[ -n "$filled" ]] || die "the filler never filled the other node: of 40 pods $running run, $waiting have no room"
echo "the other node is full: $running batch pods run, $waiting have no room"
early=$(evictions) # by a pod of the platform's that came before the cordon: not the drill's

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

# Both instances' logs, followed: the drain deletes the old primary's pod, and its log with it
# (PT-348). Again whenever it ends (the API server's path to a kubelet goes, say), from the
# same moment: the repeats are dropped when it is printed. It ends only when both streams do,
# so an instance restarted or recreated beside a running one may not be followed again.
# The Barman Cloud plugin's container too: PostgreSQL's restore_command asks it for files while
# it promotes, and only the plugin logs that.
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
for container in postgres plugin-barman-cloud; do
  : >"$LOG.db.$container"
  (
    while :; do
      kubectl -n "$NS" logs -f -l "cnpg.io/cluster=$db" -c "$container" --prefix --timestamps \
        --ignore-errors --tail=-1 --since-time="$since" >>"$LOG.db.$container" 2>/dev/null || true
      sleep 1
    done
  ) &
  FOLLOWERS+=($!)
done

start=$SECONDS cordoned=$(date +%s)
kube cordon "$NODE" >/dev/null
# CloudNativePG moves the primary off a node that can't take pods (a switchover); the
# drain's evictions wait on the primary's own PodDisruptionBudget until it has.
kubectl drain "$NODE" --ignore-daemonsets --delete-emptydir-data --force \
  --timeout="${DRAIN}s" >"$LOG.drain" 2>&1 &
drain=$!
failover=""
while ((SECONDS - start < FAILOVER)); do
  now=$(kube -n "$NS" get cluster "$db" -o jsonpath='{.status.currentPrimary}')
  if [[ -n "$now" && "$now" != "$primary" ]] &&
    [[ "$(kube -n "$NS" get pod "$now" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')" == True ]]; then
    failover=$((SECONDS - start))
    break
  fi
  sleep 2
done
# The app reaches the new primary only once the operator has labelled it: the database's
# Service selects on that label (PT-348). In the background: a late label doesn't hold up the
# drain's end or the sync.
(
  while [[ -n "$failover" ]] && ((SECONDS - start < FAILOVER)); do
    if [[ " $(kube -n "$NS" get pods -l "cnpg.io/cluster=$db,cnpg.io/instanceRole=primary" \
      -o jsonpath='{.items[*].metadata.name}') " == *" $now "* ]]; then
      echo $((SECONDS - start)) >"$LOG.labelled"
      break
    fi
    sleep 1
  done
) &
labeller=$!
FOLLOWERS+=("$labeller")
rc=0
wait "$drain" || rc=$?
drained=$((SECONDS - start))
sed 's/^/  drain: /' "$LOG.drain" # whole: which pods it evicted, and when it waited

# A sync lands while the node is still cordoned (PT-302): nothing is committed; Argo CD is
# asked to sync shortly-staging, as its UI's Sync does, and the run waits for it to succeed.
synced="" phase="" asked="" sync_done=""
if ((rc == 0)); then
  asked=$((SECONDS - start))
  before=$(kube -n argocd get application "$NS" -o jsonpath='{.status.operationState.startedAt}')
  kube -n argocd patch application "$NS" --type merge \
    -p '{"operation":{"initiatedBy":{"username":"node-drill"},"sync":{}}}' >/dev/null
  sync_start=$SECONDS
  while ((SECONDS - sync_start < SYNC)); do
    state=$(kube -n argocd get application "$NS" -o jsonpath='{.status.operationState.startedAt} {.status.operationState.phase}')
    phase=${state#* }
    if [[ "${state%% *}" != "$before" && "$phase" == Succeeded ]]; then
      synced=$((SECONDS - sync_start)) sync_done=$((SECONDS - start))
      break
    fi
    sleep 3
  done
fi
sleep 5 # the probe after the drain and the sync, too
wait "$labeller" || true
labelled=$(cat "$LOG.labelled" 2>/dev/null || true)

total=$(wc -l <"$LOG" | tr -d ' ')
failed=$(awk '$2 != "200"' "$LOG" | wc -l | tr -d ' ')
echo "probes: $total, failed: $failed ($(awk '$2 != "200" { print $2 }' "$LOG" | sort | uniq -c | xargs || true))"
# When, on failure too (PT-316): each failed probe in seconds from the cordon, and the
# drill's own moments on the same clock, to tell the failover, the drain and the sync apart.
echo "failed probes (s from the cordon: code): $(awk -v t0="$cordoned" '$2 != "200" { printf "%d:%s ", $1 - t0, $2 }' "$LOG")"
# The longest stretch unanswered: from its first failed probe to the next one answered.
longest=$(awk '$2 != "200" { if (from == "") from = $1; last = $1; next }
  from != "" { if ($1 - from > max) max = $1 - from; from = "" }
  END { if (from != "" && last + 1 - from > max) max = last + 1 - from; print max + 0 }' "$LOG")
echo "longest outage: ${longest}s (at most ${MAX_OUTAGE}s)"
evicted=$(($(evictions) - early))
echo "batch pods evicted for the drained node's: $evicted"
[[ -n "$sync_done" ]] || sync_done="never (last phase ${phase:-none})"
echo "moments (s from the cordon): new primary ${failover:-never}, labelled ${labelled:-never}, drain done $drained (exit $rc), sync asked ${asked:-never}, sync done $sync_done"
[[ -n "$failover" ]] || die "$NS/$db: no new ready primary ${FAILOVER}s after cordoning $NODE (still $primary)"
((rc == 0)) || die "kubectl drain $NODE failed after ${drained}s"
((longest <= MAX_OUTAGE)) || die "$host/readyz unanswered for ${longest}s in one stretch (at most ${MAX_OUTAGE}s)"
[[ -n "$synced" ]] || die "Argo CD didn't sync $NS within ${SYNC}s while $NODE was drained (last phase: ${phase:-none})"
((evicted > 0)) || die "no batch pod was evicted: the other node wasn't full, or the classes don't work"
pass "node drill: drained $NODE in ${drained}s, $db failed over to $now in ${failover}s, $total probes of $host/readyz, $failed failed, longest outage ${longest}s (at most ${MAX_OUTAGE}s), $evicted batch pods evicted; a sync of $NS during the drain in ${synced}s"

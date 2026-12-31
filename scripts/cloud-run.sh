#!/usr/bin/env bash
# A cloud run's steps around Terraform (PT-120, PT-152), on the current kube context and
# the provider's current account, the provider's own part in its hooks file,
# scripts/cloud/<provider>.sh:
#
#   scripts/cloud-run.sh <provider> check                # kind e2e's checks on every app namespace
#   scripts/cloud-run.sh <provider> drill <bucket_url>   # dbcanary's backups in the bucket, restored
#   scripts/cloud-run.sh <provider> alert-drill          # a real fault's alert at the Watchdog's receiver (scripts/lib/alert-drill.sh)
#   scripts/cloud-run.sh <provider> slack-drill          # refused Slack sends' alert at the same receiver (the same file)
#   scripts/cloud-run.sh <provider> drain <run_id>       # what Kubernetes made in the cloud, deleted and gone
#   scripts/cloud-run.sh <provider> leftovers <run_id> <since>   # what the run left; non-zero if any
#   STATE_BUCKET=<b> scripts/cloud-run.sh <provider> reap [--dry-run]   # every run's, older than 3 hours
#
# And for the run's workflow (.github/workflows/cloud-run.yml), around its Terraform steps:
#
#   scripts/cloud-run.sh <provider> env                  # TF_ROOT=, WAIT_SCALE=, CLOUD_ENV, for $GITHUB_ENV
#   scripts/cloud-run.sh <provider> backend <state_bucket> <run_id>   # terraform init's -backend-config
#   scripts/cloud-run.sh <provider> forget               # the state addresses destroy skips, one a line
#   scripts/cloud-run.sh <provider> private-control-plane <outputs.json> <run_id>   # fails if its public IP answers
#   scripts/cloud-run.sh <provider> control-plane <outputs.json> <run_id>   # its status, and what runs on it
#   terraform state pull | scripts/cloud-run.sh <provider> no-secret-in-state   # fails if it holds a generated value
#   scripts/cloud-run.sh <provider> install              # this commit's priority classes, then ./scripts/cluster.sh install, once more on an /openapi/v2 timeout
#
# The hooks a provider file defines (scripts/cloud/gke.sh is GKE's):
#
#   CLOUD                              # the cloud's name in messages: GCP
#   CLOUD_TF_ROOT                      # the Terraform root a run applies
#   CLOUD_WAIT_SCALE                   # install's WAIT_SCALE: how much longer its waits are
#   CLOUD_ENV                          # optional: one more NAME=value for the run's Terraform
#   CLOUD_TF_FORGET                    # optional: state addresses the teardown forgets before
#                                      # `terraform destroy`, as deleting their parent deletes them
#   CLOUD_SECRET_VERSION, CLOUD_SECRET_VALUE   # the secret version's resource type, and the
#                                      # attribute a write-only value leaves null in the state
#   cloud_tf_backend <state_bucket> <run_id>   # prints terraform init's backend settings
#   cloud_control_plane_public_ip <outputs.json> <run_id>   # prints it; empty without one
#   cloud_control_plane_status <outputs.json> <run_id>      # prints one line
#   cloud_front_door_rules             # prints the firewall the front door's source ranges became
#   cloud_bucket_has <url>             # whether anything is stored under <url>
#   cloud_workload_checks              # optional: the provider's own checks, after the apps'
#   cloud_drain_left <run_id>          # optional: prints what controllers made for the run that the
#                                      # cloud still has, "<kind> <id>" a line; drain waits for none
#   cloud_leftovers <run_id> <since>   # prints "<kind> <name>" for each thing the run left
#   CLOUD_LEFTOVER_KINDS               # the kinds it looks at, for the message when none is left
#   CLOUD_DRAIN_KINDS                  # optional: the kinds cloud_drain_left looks at, likewise
#   cloud_reap <cutoff>                # each thing a run made before <cutoff>, through reap_each
#
# check: each namespace the apps ApplicationSet labelled, through the front door's load
# balancer (the Gateway's address), with scripts/lib/e2e-checks.sh, the checks kind's e2e
# runs. A failed check prints that namespace's state and fails.
#
# drill (PT-137): the database canary's (dbcanary-ops, there for this) first base backup and
# its WAL archived, both seen in the run's bucket (<bucket>/<namespace>/<cluster>/), then
# its daily restore drill run once, now: restore-drill/drill-dbcanary-ops, the CronJob
# Kyverno generated, as kind's runs at 16:00. A failed drill fails the run, with the drill's
# log, the database's backups and what is left in restore-drill.
#
# drain: Terraform knows nothing of what controllers inside the cluster made in the cloud
# (the front door's load balancer, the PersistentVolumes' disks), and destroying the cluster
# first strands them. So, before `terraform destroy`: Argo CD stops (nothing re-creates
# what is deleted), the Gateways and every LoadBalancer Service go, then each namespace
# with a PVC and each app namespace, and it waits until no LoadBalancer Service and no
# PersistentVolume is left. Both carry a finalizer that the cloud's controller removes only
# once the load balancer or the disk is deleted, so their absence is the cloud's. Where a
# controller's finalizer goes before all it made in the cloud has (AWS's Load Balancer
# Controller's security groups, an EBS volume still deleting), the provider's
# cloud_drain_left lists what is still there, and drain waits for that too (PT-158).
#
# leftovers: after `terraform destroy`, what still exists in the cloud (cloud_leftovers).
#
# reap (.github/workflows/gke-reaper.yml): what a run that never reached its teardown left:
# anything older than REAP_AFTER_HOURS (3; a run's job times out after 2), by the provider's
# own API (cloud_reap). It prints each deletion, and exits 1 when it deleted anything, so
# the run is red and its email says so. --dry-run lists what it would delete and exits 0.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# e2e_checks, e2e_diagnostics, traces_check, pass, die
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"
# alert_drill (PT-303), slack_drill (PT-340)
# shellcheck source=scripts/lib/alert-drill.sh
source "$ROOT/scripts/lib/alert-drill.sh"

PROVIDER=${1:-}
[[ -f "$ROOT/scripts/cloud/$PROVIDER.sh" ]] || die "usage: $0 <provider> <step>: no scripts/cloud/$PROVIDER.sh"
shift
# CLOUD, cloud_front_door_rules, cloud_bucket_has, cloud_leftovers, cloud_reap
# shellcheck source=scripts/cloud/gke.sh
source "$ROOT/scripts/cloud/$PROVIDER.sh"

APP_LABEL=easypeasyops.github.io/app # apps/applicationset.yaml's namespace label
DRAIN_TIMEOUT=900                    # seconds; a load balancer goes in about a minute

CHECKING="" # the namespace being checked, whose state a failed check prints
FRONT_DOOR="" # the Gateway's address
diagnostics() {
  [[ $? -ne 0 && -n "$CHECKING" ]] || return 0
  e2e_diagnostics "$CHECKING" "$(kubectl get ns "$CHECKING" -o json | jq -r --arg l "$APP_LABEL" '.metadata.labels[$l]')"
  front_door_diagnostics
}

# Where a request to the front door stops: the load balancer's ports, the routes each
# listener took, and one timed request per listener. A connect time of 0 means nothing
# answered on that port; a connect but no first byte means the app did not answer.
# The Envoy proxy's pods and endpoints, and one request per port from inside the cluster
# (through the API server's service proxy: no Host header, so Envoy's own 404 means the
# listener answers), tell the cloud's load balancer apart from Envoy (PT-150).
front_door_diagnostics() {
  local h url port
  echo "--- front door ($FRONT_DOOR) ---"
  kubectl -n envoy-gateway-system get service front-door -o wide || true
  kubectl -n envoy-gateway-system get pods -o wide \
    -l gateway.envoyproxy.io/owning-gateway-name=front-door || true
  kubectl -n envoy-gateway-system get endpointslices -l kubernetes.io/service-name=front-door || true
  for port in $(kubectl -n envoy-gateway-system get service front-door -o jsonpath='{.spec.ports[*].port}'); do
    echo "in-cluster :$port: $(kubectl get --raw \
      "/api/v1/namespaces/envoy-gateway-system/services/http:front-door:$port/proxy/" 2>&1 \
      | head -1 | cut -c1-200)"
  done
  kubectl -n gateway get gateway front-door \
    -o jsonpath='{range .status.listeners[*]}{.name}: {.attachedRoutes} routes{range .conditions[*]} {.type}={.status}{end}{"\n"}{end}' || true
  for h in $(kubectl -n "$CHECKING" get httproute -o jsonpath='{.items[*].spec.hostnames[*]}'); do
    for url in "http://$FRONT_DOOR" "http://$FRONT_DOOR:8081"; do
      curl -s -o /dev/null -m 10 -H "Host: $h" "$url/" \
        -w "$h on $url: code %{http_code}, connect %{time_connect}s, first byte %{time_starttransfer}s\n" || true
    done
  done
}

check() {
  local ip namespaces sources
  ip=$(kube -n gateway get gateway front-door -o jsonpath='{.status.addresses[0].value}')
  FRONT_DOOR=$ip
  [[ -n "$ip" ]] || die "the front door's Gateway has no address"
  # Only the runner reaches the front door (PT-149): the Service's source ranges, and the
  # firewall the cloud made from them (printed, not judged: its names are the cloud's).
  sources=$(kube -n envoy-gateway-system get service front-door -o jsonpath='{.spec.loadBalancerSourceRanges}')
  [[ -n "$sources" ]] || die "the front door's Service admits every address: no loadBalancerSourceRanges"
  pass "front door admits only $sources"
  cloud_front_door_rules
  # An app environment's namespace has both labels; provenance-canary has only the app one
  # (so the admission policies treat it as an app's), and no workload to check.
  namespaces=$(kube get ns -l "$APP_LABEL,easypeasyops.github.io/env" -o name | sed 's|^namespace/||')
  [[ -n "$namespaces" ]] || die "no app namespace (label $APP_LABEL): did install run with ARGOCD_APPS=0?"
  trap diagnostics EXIT
  for CHECKING in $namespaces; do
    # An environment that is off answers nothing on purpose: nothing to check. Off is the
    # chart's `suspended`, from its env file (enabled: false, PT-126) or the cluster's
    # suspendedApps (the cloud's profile), as its Application says.
    if [[ "$(kube -n argocd get application "$CHECKING" \
      -o jsonpath='{.spec.sources[0].helm.parameters[?(@.name=="suspended")].value}')" == true ]]; then
      echo "== $CHECKING: off (suspended), not checked"
      continue
    fi
    echo "== $CHECKING, through the front door at $ip"
    e2e_checks "$CHECKING" "http://$ip" "http://$ip:8081" # the Gateway's listeners: users, tools
  done
  CHECKING=""
  pass "every app namespace: $(echo "$namespaces" | xargs)"
  # shortly sends a span per request (links' apps/shortly): a request to it through the
  # front door finds its span in Tempo (PT-181).
  traces_check shortly-staging "http://$ip" shortly
  if declare -F cloud_workload_checks >/dev/null; then cloud_workload_checks; fi
}

drain() {
  local run=${1:?drain needs the run ID} controllers lbs namespaces left
  # Only what the install got to: a run that died before Argo CD has neither (PT-184).
  controllers=$(kube -n argocd get statefulset/argocd-application-controller \
    deployment/argocd-applicationset-controller --ignore-not-found -o name | xargs)
  # shellcheck disable=SC2086 # one object per word
  if [[ -n "$controllers" ]]; then kube -n argocd scale $controllers --replicas=0; else echo "no Argo CD to stop"; fi
  if [[ -n "$(kube get crd gateways.gateway.networking.k8s.io --ignore-not-found -o name)" ]]; then
    kube delete gateways.gateway.networking.k8s.io -A --all --wait=false
  fi
  lbs=$(kube get svc -A -o json | jq -r '.items[] | select(.spec.type == "LoadBalancer") | "\(.metadata.namespace) \(.metadata.name)"')
  while read -r ns name; do
    [[ -z "$ns" ]] || kube -n "$ns" delete svc "$name" --wait=false --ignore-not-found
  done <<<"$lbs"
  namespaces=$({
    kube get pvc -A -o jsonpath='{range .items[*]}{.metadata.namespace}{"\n"}{end}'
    kube get ns -l "$APP_LABEL" -o name | sed 's|^namespace/||'
  } | sort -u | xargs)
  # shellcheck disable=SC2086 # one namespace per word
  [[ -z "$namespaces" ]] || kube delete ns $namespaces --wait=false --ignore-not-found
  for ((i = 0; i < DRAIN_TIMEOUT; i += 10)); do
    left=$({
      kube get svc -A -o json | jq -r '.items[] | select(.spec.type == "LoadBalancer") | "service/\(.metadata.namespace)/\(.metadata.name)"'
      kube get pv -o name
      if declare -F cloud_drain_left >/dev/null; then cloud_drain_left "$run"; fi
    } | xargs)
    if [[ -z "$left" ]]; then
      pass "drained: no LoadBalancer Service, no PersistentVolume${CLOUD_DRAIN_KINDS:+, no $CLOUD_DRAIN_KINDS} (namespaces deleted: ${namespaces:-none})"
      return 0
    fi
    sleep 10
  done
  kubectl get svc -A --field-selector spec.type=LoadBalancer || true
  kubectl get pv,pvc -A || true
  die "after ${DRAIN_TIMEOUT}s still in the cluster, so still in $CLOUD: $left"
}

leftovers() {
  [[ $# -eq 2 ]] || die "usage: $0 $PROVIDER leftovers <run_id> <since, RFC 3339>"
  local run=$1 found
  found=$(cloud_leftovers "$run" "$2" | sed '/^$/d')
  if [[ -n "$found" ]]; then
    echo "$found"
    die "run $run left $(echo "$found" | wc -l | tr -d ' ') resources in $CLOUD (RUNBOOK, The weekly GKE run: clean up by hand)"
  fi
  pass "run $run left nothing: no $CLOUD_LEFTOVER_KINDS"
}

# The control plane is reached from outside only through the provider's checked endpoint
# (PT-142): the run fails if its public IP answers at all, even with a 403.
private_control_plane() {
  local ip
  ip=$(cloud_control_plane_public_ip "$1" "$2")
  if [[ -n $ip ]] && curl -sk --connect-timeout 10 -o /dev/null "https://$ip/version"; then
    die "the control plane answers on its public IP $ip"
  fi
  pass "public IP endpoint ${ip:-(none)} doesn't answer; kubectl uses $(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')"
}

# The run's generated secrets reach the secret backend write-only (PT-141): the state, on
# stdin, holds no value of them. A provider may keep the plain attribute as an empty string
# rather than null (AWS's secret_string, run 48449717835): no value either.
no_secret_in_state() {
  jq -e --arg type "$CLOUD_SECRET_VERSION" --arg value "$CLOUD_SECRET_VALUE" '[.resources[]
    | select(.type == "random_password" or (.type == $type
        and any(.instances[]; (.attributes[$value] // "") != "")))] == []' >/dev/null \
    || die "the run's state holds a generated secret's value"
  pass "no generated secret value in the state"
}

# The platform installed by the current directory's scripts/cluster.sh: the base commit's own
# installer (PT-338), which may predate PT-315's retry of kubectl's validation read of
# /openapi/v2. On a new EKS control plane that read timed out while the install's CRDs were
# being created (runs 50463341092, 50465466105), and that apply applied nothing: the install,
# which only applies, runs once more, when the CRDs are already there. Not on the line an
# installer's own retry printed (`<what> try <n>: the API server didn't answer`): that read
# was answered later. Any other failure, or a second one, fails.
install_platform() {
  local log status=0
  log=$(mktemp)
  # This commit's priority classes first (PT-380): the base may be older than they are, while
  # the apps' chart pins are main's, and a pod that names a missing class is refused. Not
  # validated, as that read is the one that times out; any other read that does is tried again.
  local KUBE_UNREACHABLE="$KUBE_UNREACHABLE|Client\.Timeout"
  kube ${CONTEXT:+--context "$CONTEXT"} apply --validate=false \
    -f "$ROOT/deploy/platform/priority-classes/priority-classes.yaml" >/dev/null
  scripts/cluster.sh install 2>&1 | tee "$log" || status=$?
  if ((status != 0)) && grep -v " try [0-9]*: the API server didn't answer" "$log" \
    | grep -q 'error validating .*openapi/v2'; then
    echo "install: kubectl's validation read of /openapi/v2 timed out, so that apply applied nothing: again, once"
    status=0
    scripts/cluster.sh install 2>&1 | tee "$log" || status=$?
  fi
  rm -f "$log"
  return "$status"
}

REAPED=()
DRY=0
# reap_each <kind> <delete command...>: delete each ID (a name or a URI) read on stdin. Fed
# a here-string of a list already made (ids=$(list)), not a pipe, so REAPED is this
# shell's and a refused list fails the reap rather than reading as empty.
reap_each() {
  local kind=$1 id
  shift
  while read -r id; do
    [[ -n "$id" ]] || continue
    echo "reap $kind $id"
    REAPED+=("$kind $id")
    if ((DRY == 0)); then "$@" "$id" --quiet </dev/null; fi
  done
}

# drop_state <delete command...>: as reap_each, for the runs' Terraform state, but not
# counted in REAPED. Every run leaves its state, even after a clean destroy (PT-202), so on
# its own it is cleanup, not a teardown that didn't happen, and doesn't make a reap red.
drop_state() {
  local id
  while read -r id; do
    [[ -n "$id" ]] || continue
    echo "drop state $id"
    if ((DRY == 0)); then "$@" "$id" </dev/null >/dev/null; fi
  done
}

reap() {
  [[ "${1:-}" != --dry-run ]] || DRY=1
  : "${STATE_BUCKET:?set STATE_BUCKET, the state bucket: <project_id>-tfstate}"
  local cutoff
  cutoff=$(REAP_AFTER_HOURS="${REAP_AFTER_HOURS:-3}" python3 -c 'import datetime as d, os
print((d.datetime.now(d.timezone.utc) - d.timedelta(hours=float(os.environ["REAP_AFTER_HOURS"]))).strftime("%Y-%m-%dT%H:%M:%SZ"))')
  echo "reaping what runs made before $cutoff"
  cloud_reap "$cutoff"

  if ((${#REAPED[@]} == 0)); then
    pass "nothing older than $cutoff left by a run"
  elif ((DRY)); then
    echo "dry run: would reap ${#REAPED[@]}, deleted nothing"
  else
    die "reaped ${#REAPED[@]} resources a run left (RUNBOOK, The weekly GKE run: which run, and why its teardown did not)"
  fi
}

DRILL_DB=dbcanary-ops/dbcanary-db # <namespace>/<Cluster>: apps/dbcanary
DRILL_WAIT=600                    # seconds for the first base backup and WAL, and for the CronJob
DRILL_JOB=""                      # the drill's Job, once created
drill_diagnostics() {
  [[ $? -ne 0 ]] || return 0
  local ns=${DRILL_DB%/*}
  echo "--- $ns: backups, archiving ---"
  kubectl -n "$ns" get backups.postgresql.cnpg.io,scheduledbackups.postgresql.cnpg.io,objectstores.barmancloud.cnpg.io || true
  kubectl -n "$ns" get cluster "${DRILL_DB#*/}" -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}' || true
  echo "--- restore-drill ---"
  kubectl -n restore-drill get cronjobs,jobs,pods,clusters.postgresql.cnpg.io,objectstores.barmancloud.cnpg.io || true
  kubectl -n restore-drill get events --sort-by=.lastTimestamp | tail -20 || true
  # A Job still running when the wait gave up keeps its scratch Cluster, whose primary's
  # PodDisruptionBudget could hold up the node drill's drain (PT-316): both go.
  if [[ -n $DRILL_JOB ]]; then
    kubectl -n restore-drill delete job "$DRILL_JOB" --ignore-not-found --wait=false >/dev/null || true
    kubectl -n restore-drill delete clusters.postgresql.cnpg.io "drill-$ns" --ignore-not-found --wait=false >/dev/null || true
    kubectl -n restore-drill delete objectstores.barmancloud.cnpg.io "drill-$ns-source" --ignore-not-found --wait=false >/dev/null || true
  fi
}

# until <seconds> <what> <command...>: the command, every 10 s until it succeeds; fails
# naming <what> after <seconds>.
until_ok() {
  local limit=$1 what=$2
  shift 2
  local end=$((SECONDS + limit))
  until "$@" >/dev/null 2>&1; do
    ((SECONDS < end)) || die "$what, after ${limit}s"
    sleep 10
  done
}

drill() {
  local bucket=${1:?drill needs the bucket of the run, its URL} ns=${DRILL_DB%/*} cluster=${DRILL_DB#*/}
  local job phase log
  trap drill_diagnostics EXIT
  completed() {
    kube -n "$ns" get backups.postgresql.cnpg.io -o jsonpath='{.items[*].status.phase}' | grep -qw completed
  }
  archiving() {
    [[ "$(kube -n "$ns" get cluster "$cluster" \
      -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}')" == True ]]
  }
  in_bucket() { cloud_bucket_has "$bucket/$ns/$cluster/$1"; }
  until_ok "$DRILL_WAIT" "$ns/$cluster: no completed base backup" completed
  until_ok "$DRILL_WAIT" "$ns/$cluster: WAL isn't archiving (condition ContinuousArchiving)" archiving
  in_bucket base || die "$ns/$cluster: no base backup under $bucket/$ns/$cluster/base/"
  in_bucket wals || die "$ns/$cluster: no WAL under $bucket/$ns/$cluster/wals/"
  pass "$ns/$cluster: a base backup and WAL in $bucket/$ns/$cluster/"
  until_ok "$DRILL_WAIT" "no CronJob restore-drill/drill-$ns (Kyverno's restore-drill policy)" \
    kube -n restore-drill get cronjob "drill-$ns"
  job=drill-$ns-run
  kube -n restore-drill create job --from="cronjob/drill-$ns" "$job" >/dev/null
  DRILL_JOB=$job
  # The drill's own waits are bounded; its Job's deadline is 21600 s for a sleeping laptop
  # (deploy/policies/restore-drill.yaml), so this gives up first and the cleanup stops it.
  local end=$((SECONDS + 960))
  while :; do
    phase=$(kube -n restore-drill get job "$job" \
      -o jsonpath='{.status.succeeded}/{.status.failed}')
    [[ $phase == 1/* || $phase == */1 ]] && break
    ((SECONDS < end)) || break
    sleep 10
  done
  log=$(kubectl -n restore-drill logs "job/$job" --tail=40 2>&1 || true)
  echo "$log"
  [[ $phase == 1/* ]] || die "restore drill of $ns/$cluster failed: $(echo "$log" | tail -1)"
  pass "restore drill of $ns/$cluster: $(echo "$log" | tail -1)"
}

case "${1:-}" in
  check) check ;;
  drill) shift; drill "$@" ;;
  alert-drill) alert_drill ;;
  slack-drill) slack_drill ;;
  drain) shift; drain "$@" ;;
  leftovers) shift; leftovers "$@" ;;
  reap) shift; reap "$@" ;;
  env) printf 'TF_ROOT=%s\nWAIT_SCALE=%s\n' "$CLOUD_TF_ROOT" "$CLOUD_WAIT_SCALE"; [[ -z "${CLOUD_ENV:-}" ]] || echo "$CLOUD_ENV" ;;
  backend) shift; cloud_tf_backend "$@" ;;
  forget) for address in ${CLOUD_TF_FORGET:-}; do echo "$address"; done ;;
  private-control-plane) shift; private_control_plane "$@" ;;
  control-plane) shift; echo "control plane: $(cloud_control_plane_status "$@")" ;;
  no-secret-in-state) no_secret_in_state ;;
  install) install_platform ;;
  *) die "usage: $0 $PROVIDER check | drill <bucket_url> | alert-drill | slack-drill | drain <run_id> | leftovers <run_id> <since> | reap [--dry-run] | env | backend | forget | private-control-plane | control-plane | no-secret-in-state | install" ;;
esac

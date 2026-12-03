#!/usr/bin/env bash
# The weekly GKE run's steps around Terraform (PT-120, .github/workflows/gke-e2e.yml), on
# the current kube context and gcloud project:
#
#   scripts/gke-run.sh check                # kind e2e's checks on every app namespace
#   scripts/gke-run.sh drill <bucket_url>   # dbcanary's backups in the bucket, restored
#   scripts/gke-run.sh drain                # what Kubernetes made in GCP, deleted and gone
#   scripts/gke-run.sh leftovers <run_id> <since>   # what the run left in GCP; non-zero if any
#   STATE_BUCKET=<b> scripts/gke-run.sh reap [--dry-run]   # every run's, older than 3 hours
#
# check: each namespace the apps ApplicationSet labelled, through the front door's load
# balancer (the Gateway's address), with scripts/lib/e2e-checks.sh, the checks kind's e2e
# runs. A failed check prints that namespace's state and fails.
#
# drill (PT-137): the database canary's (dbcanary-ops, there for this) first base backup and
# its WAL archived, both seen in the run's bucket (gs://<bucket>/<namespace>/<cluster>/),
# then its daily restore drill run once, now: restore-drill/drill-dbcanary-ops, the CronJob
# Kyverno generated, as kind's runs at 04:30. A failed drill fails the run, with the drill's
# log, the database's backups and what is left in restore-drill.
#
# drain: Terraform knows nothing of what controllers inside the cluster made in GCP (the
# front door's load balancer, the PersistentVolumes' disks), and destroying the cluster
# first strands them. So, before `terraform destroy`: Argo CD stops (nothing re-creates
# what is deleted), the Gateways and every LoadBalancer Service go, then each namespace
# with a PVC and each app namespace, and it waits until no LoadBalancer Service and no
# PersistentVolume is left. Both carry a finalizer that GKE removes only once the load
# balancer or the disk is deleted in GCP, so their absence is GCP's.
#
# leftovers: after `terraform destroy`, what still exists in GCP: the run's own resources by
# their label run-id=<run_id> (clusters, disks, addresses, forwarding rules, buckets), and
# what Kubernetes made since <since> (RFC 3339), which carries no label: forwarding rules
# and disks whose description names a Kubernetes object. The project holds nothing but
# runs (DESIGN.md, The GKE run), one at a time (the workflow's concurrency group).
#
# reap (.github/workflows/gke-reaper.yml): what a run that never reached its teardown left,
# by gcloud alone: anything older than REAP_AFTER_HOURS (3; a run's job times out after 2)
# that carries a run-id label, that Kubernetes made, or that is named platform-<run>. In
# dependency order: clusters, load balancers (forwarding rules, target pools, backend
# services), addresses, disks, secrets, buckets, then the VPC (firewall rules, routers,
# subnets, the network), and last the runs' Terraform state in STATE_BUCKET. It prints each
# deletion, and exits 1 when it deleted anything, so the run is red and its email says so.
# --dry-run lists what it would delete and exits 0.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# e2e_checks, e2e_diagnostics, pass, die
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"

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
# listener answers), tell GCP's load balancer apart from Envoy (PT-150).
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
  # firewall rule GKE made from them (printed, not judged: the rule's name is GKE's).
  sources=$(kube -n envoy-gateway-system get service front-door -o jsonpath='{.spec.loadBalancerSourceRanges}')
  [[ -n "$sources" ]] || die "the front door's Service admits every address: no loadBalancerSourceRanges"
  pass "front door admits only $sources"
  # By name only: the API refuses a filter on allowed[].ports (run 46988836325). GKE names
  # it k8s-fw-* or k8s2-* by load balancer kind; run 47031145630 had no k8s-fw-* one.
  rules=$(gcloud compute firewall-rules list --filter="name~^k8s" \
    --format='value(name,sourceRanges.list(),allowed[].map().firewall_rule().list())' || true)
  echo "front door firewall rules (name, sources, ports):"
  echo "${rules:-  none named k8s*}"
  # An app environment's namespace has both labels; provenance-canary has only the app one
  # (so the admission policies treat it as an app's), and no workload to check.
  namespaces=$(kube get ns -l "$APP_LABEL,easypeasyops.github.io/env" -o name | sed 's|^namespace/||')
  [[ -n "$namespaces" ]] || die "no app namespace (label $APP_LABEL): did install run with ARGOCD_APPS=0?"
  trap diagnostics EXIT
  for CHECKING in $namespaces; do
    # An environment that is off answers nothing on purpose: nothing to check. Off is the
    # chart's `suspended`, from its env file (enabled: false, PT-126) or the cluster's
    # suspendedApps (the gke profile), as its Application says.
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
}

drain() {
  local lbs namespaces left
  kube -n argocd scale statefulset/argocd-application-controller deployment/argocd-applicationset-controller --replicas=0
  kube delete gateways.gateway.networking.k8s.io -A --all --wait=false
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
    } | xargs)
    if [[ -z "$left" ]]; then
      pass "drained: no LoadBalancer Service, no PersistentVolume (namespaces deleted: ${namespaces:-none})"
      return 0
    fi
    sleep 10
  done
  kubectl get svc -A --field-selector spec.type=LoadBalancer || true
  kubectl get pv,pvc -A || true
  die "after ${DRAIN_TIMEOUT}s still in the cluster, so still in GCP: $left"
}

leftovers() {
  [[ $# -eq 2 ]] || die "usage: $0 leftovers <run_id> <since, RFC 3339>"
  local run=$1 since=$2 label made found=""
  label="labels.run-id=$run"
  made="description~'kubernetes.io/|networking.gke.io/' AND creationTimestamp>='$since'"
  found+=$(gcloud container clusters list --filter="resourceLabels.run-id=$run" --format='value(name)' | sed 's/^/cluster /')
  found+=$'\n'$(gcloud compute disks list --filter="$label OR ($made)" --format='value(name)' | sed 's/^/disk /')
  found+=$'\n'$(gcloud compute addresses list --filter="$label" --format='value(name)' | sed 's/^/address /')
  found+=$'\n'$(gcloud compute forwarding-rules list --filter="$label OR ($made)" --format='value(name)' | sed 's/^/forwarding-rule /')
  found+=$'\n'$(gcloud storage buckets list --filter="$label" --format='value(name)' | sed 's/^/bucket /')
  found=$(echo "$found" | sed '/^$/d')
  if [[ -n "$found" ]]; then
    echo "$found"
    die "run $run left $(echo "$found" | wc -l | tr -d ' ') resources in GCP (RUNBOOK, The weekly GKE run: clean up by hand)"
  fi
  pass "run $run left nothing: no cluster, disk, address, forwarding rule or bucket"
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

reap() {
  [[ "${1:-}" != --dry-run ]] || DRY=1
  : "${STATE_BUCKET:?set STATE_BUCKET, the state bucket: <project_id>-tfstate}"
  local cutoff old ours kind name where ids
  cutoff=$(REAP_AFTER_HOURS="${REAP_AFTER_HOURS:-3}" python3 -c 'import datetime as d, os
print((d.datetime.now(d.timezone.utc) - d.timedelta(hours=float(os.environ["REAP_AFTER_HOURS"]))).strftime("%Y-%m-%dT%H:%M:%SZ"))')
  echo "reaping what runs made before $cutoff"
  old="creationTimestamp<'$cutoff'"
  ours="labels.run-id:* OR name~^platform- OR description~'kubernetes.io/|networking.gke.io/'"

  ids=$(gcloud container clusters list --filter="resourceLabels.run-id:* AND createTime<'$cutoff'" --format='value(name,location)')
  while read -r name where; do
    [[ -n "$name" ]] || continue
    echo "reap cluster $name ($where)"
    REAPED+=("cluster $name")
    if ((DRY == 0)); then gcloud container clusters delete "$name" --location "$where" --quiet </dev/null; fi
  done <<<"$ids"
  for kind in forwarding-rules target-pools backend-services addresses disks; do
    ids=$(gcloud compute "$kind" list --filter="$old AND ($ours)" --uri)
    reap_each "$kind" gcloud compute "$kind" delete <<<"$ids"
  done
  ids=$(gcloud secrets list --filter="labels.run-id:* AND createTime<'$cutoff'" --format='value(name)')
  reap_each secret gcloud secrets delete <<<"$ids"
  ids=$(gcloud storage buckets list --filter="labels.run-id:* AND creation_time<'$cutoff'" --format='value(name)' | sed 's|^|gs://|')
  reap_each bucket gcloud storage rm -r --all-versions <<<"$ids"
  # The VPC last, in its order: what refers to the network goes before it.
  ids=$(gcloud compute firewall-rules list --filter="$old AND network~/networks/platform-" --uri)
  reap_each firewall-rule gcloud compute firewall-rules delete <<<"$ids"
  ids=$(gcloud compute routers list --filter="$old AND name~^platform-" --uri)
  reap_each router gcloud compute routers delete <<<"$ids"
  ids=$(gcloud compute networks subnets list --filter="$old AND name~^platform-" --uri)
  reap_each subnet gcloud compute networks subnets delete <<<"$ids"
  ids=$(gcloud compute networks list --filter="$old AND name~^platform-" --uri)
  reap_each network gcloud compute networks delete <<<"$ids"
  ids=$(gcloud storage objects list "gs://$STATE_BUCKET" --filter="name~^gke/ AND update_time<'$cutoff'" --format='value(name)' | sed "s|^|gs://$STATE_BUCKET/|")
  reap_each state gcloud storage rm <<<"$ids"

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
drill_diagnostics() {
  [[ $? -ne 0 ]] || return 0
  local ns=${DRILL_DB%/*}
  echo "--- $ns: backups, archiving ---"
  kubectl -n "$ns" get backups.postgresql.cnpg.io,scheduledbackups.postgresql.cnpg.io,objectstores.barmancloud.cnpg.io || true
  kubectl -n "$ns" get cluster "${DRILL_DB#*/}" -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}' || true
  echo "--- restore-drill ---"
  kubectl -n restore-drill get cronjobs,jobs,pods,clusters.postgresql.cnpg.io,objectstores.barmancloud.cnpg.io || true
  kubectl -n restore-drill get events --sort-by=.lastTimestamp | tail -20 || true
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
  local bucket=${1:?drill needs the bucket of the run, gs://...} ns=${DRILL_DB%/*} cluster=${DRILL_DB#*/}
  local job phase log
  trap drill_diagnostics EXIT
  completed() {
    kube -n "$ns" get backups.postgresql.cnpg.io -o jsonpath='{.items[*].status.phase}' | grep -qw completed
  }
  archiving() {
    [[ "$(kube -n "$ns" get cluster "$cluster" \
      -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}')" == True ]]
  }
  in_bucket() { [[ -n "$(gcloud storage ls "$bucket/$ns/$cluster/$1/" 2>/dev/null)" ]]; }
  until_ok "$DRILL_WAIT" "$ns/$cluster: no completed base backup" completed
  until_ok "$DRILL_WAIT" "$ns/$cluster: WAL isn't archiving (condition ContinuousArchiving)" archiving
  in_bucket base || die "$ns/$cluster: no base backup under $bucket/$ns/$cluster/base/"
  in_bucket wals || die "$ns/$cluster: no WAL under $bucket/$ns/$cluster/wals/"
  pass "$ns/$cluster: a base backup and WAL in $bucket/$ns/$cluster/"
  until_ok "$DRILL_WAIT" "no CronJob restore-drill/drill-$ns (Kyverno's restore-drill policy)" \
    kube -n restore-drill get cronjob "drill-$ns"
  job=drill-$ns-run
  kube -n restore-drill create job --from="cronjob/drill-$ns" "$job" >/dev/null
  # The Job's own deadline is 900 s (deploy/policies/restore-drill.yaml); a little over it.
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
  drain) drain ;;
  leftovers) shift; leftovers "$@" ;;
  reap) shift; reap "$@" ;;
  *) die "usage: $0 check | drill <bucket_url> | drain | leftovers <run_id> <since> | reap [--dry-run]" ;;
esac

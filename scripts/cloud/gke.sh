# shellcheck shell=bash
# The GKE run's hooks (PT-152): what scripts/cloud-run.sh does in GCP, by gcloud on the
# current gcloud project. Sourced by `scripts/cloud-run.sh gke ...`; every hook a provider
# file defines is listed in cloud-run.sh's header.

# shellcheck disable=SC2034 # read by scripts/cloud-run.sh
CLOUD=GCP
# shellcheck disable=SC2034
CLOUD_TF_ROOT=infra/gcp/gke # the root a run applies; its state is gke/<run_id>
# A new zonal control plane starts small. Argo CD's dry-run diffs of the platform's CRDs
# overload it until GKE resizes it, about 17 minutes in, after the default waits (900 s,
# 300 s) have given up (runs 46772185615, 46778192031).
# shellcheck disable=SC2034
CLOUD_WAIT_SCALE=2
# The run's generated secrets reach Secret Manager write-only (PT-141): a version's
# secret_data stays null in the state.
# shellcheck disable=SC2034
CLOUD_SECRET_VERSION=google_secret_manager_secret_version
# shellcheck disable=SC2034
CLOUD_SECRET_VALUE=secret_data

# Deleting a GKE cluster deletes its node pools. Terraform deletes the pool first, then the
# cluster, one after the other: 3 to 4 minutes of every teardown (runs 47207232506,
# 47044769716, 47036269232) for what the cluster's deletion does anyway. Forgotten from the
# state before `terraform destroy`, the pool goes with its cluster.
# shellcheck disable=SC2034
CLOUD_TF_FORGET="module.gke.google_container_node_pool.spot"

# cloud_tf_backend <state_bucket> <run_id>: terraform init's backend settings, one a line.
cloud_tf_backend() { printf '%s\n' "-backend-config=bucket=$1" "-backend-config=prefix=gke/$2"; }

# cloud_control_plane_public_ip <outputs.json> <run_id>: the cluster's public IP endpoint,
# empty without one (PT-142: reached only through its IAM-checked DNS endpoint).
cloud_control_plane_public_ip() {
  gcloud container clusters describe "platform-$2" --location "$(jq -r .secret_store.value.gcpsm.auth.workloadIdentity.clusterLocation "$1")" \
    --format='value(privateClusterConfig.publicEndpoint)'
}

# cloud_control_plane_status <outputs.json> <run_id>: the control plane's status, and the
# operation on it still going (GKE resizes a new one once the platform's load arrives).
cloud_control_plane_status() {
  local where
  where=$(jq -r .secret_store.value.gcpsm.auth.workloadIdentity.clusterLocation "$1")
  echo "$(gcloud container clusters describe "platform-$2" --location "$where" --format='value(status)')" \
    "$(gcloud container operations list --location "$where" \
      --filter="status=RUNNING AND targetLink~platform-$2" --format='value(operationType)' | xargs)"
}

# The front door's firewall rules, printed, not judged: GKE makes one from the Service's
# loadBalancerSourceRanges (PT-149), and names it. By name only: the API refuses a filter
# on allowed[].ports (run 46988836325). GKE names it k8s-fw-* or k8s2-* by load balancer
# kind; run 47031145630 had no k8s-fw-* one.
cloud_front_door_rules() {
  local rules
  rules=$(gcloud compute firewall-rules list --filter="name~^k8s" \
    --format='value(name,sourceRanges.list(),allowed[].map().firewall_rule().list())' || true)
  echo "front door firewall rules (name, sources, ports):"
  echo "${rules:-  none named k8s*}"
}

# cloud_bucket_has <url>: whether anything is stored under <url> (gs://...).
cloud_bucket_has() { [[ -n "$(gcloud storage ls "$1/" 2>/dev/null)" ]]; }

# cloud_leftovers <run_id> <since>: what still exists in GCP, one "<kind> <name>" a line:
# the run's own resources by their label run-id=<run_id> (clusters, disks, addresses,
# forwarding rules, buckets), and what Kubernetes made since <since> (RFC 3339), which
# carries no label: forwarding rules and disks whose description names a Kubernetes object.
# A refused list fails it (pipefail), rather than reading as
# nothing left. The project holds nothing but runs (DESIGN.md, The GKE run), one at a time (the
# workflow's concurrency group).
# shellcheck disable=SC2034 # read by scripts/cloud-run.sh
CLOUD_LEFTOVER_KINDS="cluster, disk, address, forwarding rule or bucket"
cloud_leftovers() {
  local run=$1 since=$2 label made
  label="labels.run-id=$run"
  made="description~'kubernetes.io/|networking.gke.io/' AND creationTimestamp>='$since'"
  gcloud container clusters list --filter="resourceLabels.run-id=$run" --format='value(name)' | sed 's/^/cluster /' || return
  gcloud compute disks list --filter="$label OR ($made)" --format='value(name)' | sed 's/^/disk /' || return
  gcloud compute addresses list --filter="$label" --format='value(name)' | sed 's/^/address /' || return
  gcloud compute forwarding-rules list --filter="$label OR ($made)" --format='value(name)' | sed 's/^/forwarding-rule /' || return
  gcloud storage buckets list --filter="$label" --format='value(name)' | sed 's/^/bucket /' || return
}

# cloud_reap <cutoff>: by gcloud alone, anything made before <cutoff> that carries a run-id
# label, that Kubernetes made, or that is named platform-<run>, through cloud-run.sh's
# reap_each. In dependency order: clusters, load balancers (forwarding rules, target pools,
# backend services), addresses, disks, secrets, buckets, then the VPC (firewall rules,
# routers, subnets, the network), and last the runs' Terraform state in STATE_BUCKET.
cloud_reap() {
  local cutoff=$1 old ours kind name where ids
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
  # The bucket keeps old versions, which the list includes: only the live ones (no
  # noncurrent_time) are there to delete.
  ids=$(gcloud storage objects list "gs://$STATE_BUCKET/gke/**" --filter="update_time<'$cutoff'" \
    --format='value[separator="|"](name,noncurrent_time)' | awk -F'|' -v b="gs://$STATE_BUCKET/" '$2 == "" { print b $1 }')
  drop_state gcloud storage rm --quiet <<<"$ids"
}

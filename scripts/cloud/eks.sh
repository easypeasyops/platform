# shellcheck shell=bash
# The EKS run's hooks (PT-157): what scripts/cloud-run.sh does in AWS, by the aws CLI as
# whoever the current credentials are (CI's role, or the laptop's). Sourced by
# `scripts/cloud-run.sh eks ...`; every hook a provider file defines is listed in
# cloud-run.sh's header. The install side (PT-157), then the teardown's: drain's wait,
# leftovers and the reaper (PT-158).

# The foundation's one region, platform.yaml's aws.region (PT-276): infra/aws/eks's backend
# and state read take it from here, and so do the hooks without the outputs (the front
# door's rules, the bucket).
# Read with awk: yq is a laptop prerequisite cluster.sh can do without, so this doesn't rely
# on it either. An empty region stops here rather than reaching the backend.
: "${AWS_REGION:=$(awk '/^aws:/ { a = 1; next } /^[^ #]/ { a = 0 } a && $1 == "region:" { print $2 }' \
  "$(dirname "${BASH_SOURCE[0]}")/../../platform.yaml")}"
[[ -n "$AWS_REGION" ]] || { echo "eks.sh: platform.yaml names no aws.region" >&2; exit 1; }
export AWS_REGION

# shellcheck disable=SC2034 # read by scripts/cloud-run.sh
CLOUD=AWS
# shellcheck disable=SC2034
CLOUD_TF_ROOT=infra/aws/eks # the root a run applies; its state is eks/<run_id>/
# EKS sizes its control plane before handing it over, unlike GKE's (gke.sh): install's
# own waits.
# shellcheck disable=SC2034
CLOUD_WAIT_SCALE=1
# More of the run's environment, for $GITHUB_ENV: the root's region variable.
# shellcheck disable=SC2034
CLOUD_ENV="TF_VAR_region=$AWS_REGION"
# The run's generated secrets reach Secrets Manager write-only (PT-141): a version's
# secret_string stays null in the state (secret_string_wo).
# shellcheck disable=SC2034
CLOUD_SECRET_VERSION=aws_secretsmanager_secret_version
# shellcheck disable=SC2034
CLOUD_SECRET_VALUE=secret_string

# cloud_tf_backend <state_bucket> <run_id>: terraform init's backend settings, one a line.
cloud_tf_backend() {
  printf '%s\n' "-backend-config=bucket=$1" "-backend-config=key=eks/$2/terraform.tfstate" \
    "-backend-config=region=$AWS_REGION"
}

# cloud_control_plane_public_ip <outputs.json> <run_id>: none. EKS's public endpoint is
# the one kubectl uses, checked by access entries only once a connection reaches it: a gap
# EKS doesn't close (DESIGN.md, Cluster contract), so there's no other address to refuse.
cloud_control_plane_public_ip() { :; }

# cloud_control_plane_status <outputs.json> <run_id>: the cluster's status, and the
# updates on it still going.
cloud_control_plane_status() {
  local name=platform-$2 region updates
  region=$(jq -r .secret_store.value.aws.region "$1")
  updates=$(aws eks list-updates --region "$region" --name "$name" --query 'updateIds' --output text | xargs)
  echo "$(aws eks describe-cluster --region "$region" --name "$name" --query cluster.status --output text)" \
    "${updates:+updates $updates}"
}

# The front door's security group rules, printed, not judged: the AWS Load Balancer
# Controller makes them from the Service's loadBalancerSourceRanges on the NLB whose DNS
# name is the Gateway's address.
cloud_front_door_rules() {
  local dns groups
  dns=$(kubectl -n gateway get gateway front-door -o jsonpath='{.status.addresses[0].value}')
  groups=$(aws elbv2 describe-load-balancers \
    --query "LoadBalancers[?DNSName=='$dns'].SecurityGroups[]" --output text || true)
  echo "front door security group rules (group, protocol, from, to, source):"
  if [[ -z "$groups" ]]; then
    echo "  no NLB named $dns"
    return 0
  fi
  aws ec2 describe-security-group-rules --filters "Name=group-id,Values=$(echo "$groups" | xargs | tr ' ' ,)" \
    --query 'SecurityGroupRules[?!IsEgress].[GroupId,IpProtocol,FromPort,ToPort,CidrIpv4]' --output text || true
}

# cloud_workload_checks: a pod gets AWS credentials only through Pod Identity, never as the
# node (PT-199): the node's metadata service (IMDS) doesn't answer a pod, as the launch
# template's hop limit is 1. Asked from an app's database pod, whose egress is open (the
# bucket), so a NetworkPolicy can't be what stops it: bash's /dev/tcp sends IMDSv2's token
# request and reads the status line. At hop limit 2 it reads "HTTP/1.1 200 OK".
cloud_workload_checks() {
  local pod answer
  pod=$(kube get pods -A -l cnpg.io/instanceRole=primary \
    -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name}{"\n"}{end}' | head -1)
  [[ -n "$pod" ]] || die "no database pod to ask the metadata service from"
  # shellcheck disable=SC2016 # expanded by the pod's bash
  answer=$(kube -n "${pod%/*}" exec "${pod#*/}" -c postgres -- timeout 10 bash -c '
    exec 3<>/dev/tcp/169.254.169.254/80 || { echo "no connection"; exit; }
    printf "PUT /latest/api/token HTTP/1.1\r\nHost: 169.254.169.254\r\nX-aws-ec2-metadata-token-ttl-seconds: 60\r\nConnection: close\r\n\r\n" >&3
    IFS= read -r -t 5 line <&3 && echo "answered: $line" || echo "no answer"' 2>&1) || true
  case "$answer" in
    "no answer" | "no connection") pass "the node's metadata service doesn't answer a pod ($pod: $answer)" ;;
    *) die "a pod reached the node's metadata service ($pod: ${answer:-nothing printed}): its hop limit isn't 1" ;;
  esac
}

# cloud_bucket_has <url>: whether anything is stored under <url> (s3://...).
cloud_bucket_has() { [[ -n "$(aws s3 ls "$1/" 2>/dev/null)" ]]; }

# What controllers make in AWS outside Terraform, by the tags they put on it: the AWS Load
# Balancer Controller tags its NLBs, target groups and security groups
# elbv2.k8s.aws/cluster=<cluster>; EBS CSI tags its volumes with the run's run-id
# (modules/eks, extraVolumeTags) and CSIVolumeName, which the node's own disk lacks.
LBC_TAG=elbv2.k8s.aws/cluster

# ids <kind>: the IDs the aws CLI printed as text (tab- or line-separated; "None" for a
# query that found no list), as "<kind> <id>" lines; nothing for none.
ids() { tr -s '\t ' '\n' | sed -e '/^$/d' -e '/^None$/d' -e "s|^|$1 |"; }

# cloud_lbc <run_id>: the controller's NLBs and target groups for the run's cluster, as
# "<kind> <arn>" lines. By ELB's own API, which stops listing one once it is deleted (the
# tagging API can lag minutes behind, and the drain waits on this). describe-tags takes 20
# ARNs at a time; the account holds only runs, so there are few.
cloud_lbc() {
  local run=$1 kind arns batch
  for kind in load-balancer target-group; do
    if [[ $kind == load-balancer ]]; then
      arns=$(aws elbv2 describe-load-balancers --query 'LoadBalancers[].LoadBalancerArn' --output text) || return
    else
      arns=$(aws elbv2 describe-target-groups --query 'TargetGroups[].TargetGroupArn' --output text) || return
    fi
    while read -r batch; do
      [[ -n $batch && $batch != None ]] || continue
      # shellcheck disable=SC2086 # one ARN per word
      aws elbv2 describe-tags --resource-arns $batch --output text \
        --query "TagDescriptions[?Tags[?Key=='$LBC_TAG' && Value=='platform-$run']].ResourceArn" || return
    done <<<"$(tr -s '\t ' '\n' <<<"$arns" | xargs -n 20)" | ids "$kind" || return
  done
}

# The drain's wait (cloud-run.sh drain, PT-158): a Service's or a PV's finalizer can go
# before all the controller made has (its security groups; a volume still deleting), and
# a security group or a volume left in the VPC makes `terraform destroy` hang on it.
# shellcheck disable=SC2034 # read by scripts/cloud-run.sh
CLOUD_DRAIN_KINDS="load balancer, target group, Load Balancer Controller security group or EBS CSI volume"
cloud_drain_left() {
  local run=$1
  cloud_lbc "$run" || return
  aws ec2 describe-security-groups --filters "Name=tag:$LBC_TAG,Values=platform-$run" \
    --query 'SecurityGroups[].GroupId' --output text | ids security-group || return
  aws ec2 describe-volumes --filters "Name=tag:run-id,Values=$run" Name=tag-key,Values=CSIVolumeName \
    --query 'Volumes[].VolumeId' --output text | ids volume || return
}

# cloud_leftovers <run_id> <since>: what still exists in AWS after the destroy, one
# "<kind> <id>" a line: everything Terraform tags run-id=<run_id> (provider default_tags,
# the launch template's instance and disk) by each service's own API, which, unlike the
# tagging API, doesn't list what was just deleted; what the Load Balancer Controller and
# EBS CSI made (cloud_drain_left); and the run's bucket. <since> isn't needed: everything
# of a run carries its tag. A refused list fails it, rather than reading as nothing left.
# shellcheck disable=SC2034 # read by scripts/cloud-run.sh
CLOUD_LEFTOVER_KINDS="cluster, instance, NAT gateway, address, VPC, network interface, security group, volume, launch template, secret, load balancer, target group or bucket"
cloud_leftovers() {
  local run=$1 tag kind query account
  tag="Name=tag:run-id,Values=$run"
  aws eks list-clusters --query "clusters[?@=='platform-$run']" --output text | ids cluster || return
  # describe-nat-gateways alone takes --filter, not --filters (run 48449717835).
  while read -r kind option query; do
    aws ec2 "describe-$kind" "$option" "$tag" --query "$query" --output text | ids "$kind" || return
  done <<'LIST'
instances --filters Reservations[].Instances[?State.Name!='terminated'][].InstanceId
nat-gateways --filter NatGateways[?State!='deleted'].NatGatewayId
addresses --filters Addresses[].AllocationId
vpcs --filters Vpcs[].VpcId
network-interfaces --filters NetworkInterfaces[].NetworkInterfaceId
security-groups --filters SecurityGroups[].GroupId
volumes --filters Volumes[].VolumeId
launch-templates --filters LaunchTemplates[].LaunchTemplateId
LIST
  aws secretsmanager list-secrets --filters Key=tag-key,Values=run-id "Key=tag-value,Values=$run" \
    --query 'SecretList[].Name' --output text | ids secret || return
  cloud_drain_left "$run" || return
  account=$(aws sts get-caller-identity --query Account --output text) || return
  if aws s3api head-bucket --bucket "$account-platform-$run-backups" 2>/dev/null; then
    echo "bucket $account-platform-$run-backups"
  fi
}

# listed <what> <command...>: what <command...> printed, or, when it fails, a line naming
# <what> and a non-zero status (PT-328). The reap's listings go through it into variables,
# never straight into a `for` list, where a refused or throttled listing read as nothing there.
listed() {
  local what=$1 out
  shift
  out=$("$@") || {
    echo "eks.sh: listing $what failed (exit $?): the reap stops before deleting anything more, and the run's state stays" >&2
    return 1
  }
  printf '%s\n' "$out"
}

# old_runs <cutoff>: the runs that began before <cutoff>, one a line. Each run's age is its
# oldest resource that has a creation time: its cluster, NAT gateway, volumes, secrets,
# backup bucket or Terraform state. A VPC, subnets or a target group have none, so a run
# left with only those is found by its state, written as the run began. A failed listing
# fails it, rather than hiding a run.
old_runs() {
  local cutoff=$1 account names name at clusters="" nats volumes secrets buckets states
  account=$(listed account aws sts get-caller-identity --query Account --output text) || return
  names=$(listed clusters aws eks list-clusters --query 'clusters' --output text) || return
  for name in $names; do
    [[ $name == platform-* ]] || continue
    at=$(listed "cluster $name" aws eks describe-cluster --name "$name" --query cluster.createdAt --output text) || return
    clusters+="${name#platform-} $at"$'\n'
  done
  nats=$(listed "NAT gateways" aws ec2 describe-nat-gateways --filter Name=tag-key,Values=run-id \
    --query "NatGateways[?State!='deleted'].[Tags[?Key=='run-id']|[0].Value,CreateTime]" --output text) || return
  volumes=$(listed volumes aws ec2 describe-volumes --filters Name=tag-key,Values=run-id \
    --query "Volumes[].[Tags[?Key=='run-id']|[0].Value,CreateTime]" --output text) || return
  secrets=$(listed secrets aws secretsmanager list-secrets --filters Key=tag-key,Values=run-id \
    --query "SecretList[].[Tags[?Key=='run-id']|[0].Value,CreatedDate]" --output text) || return
  buckets=$(listed buckets aws s3api list-buckets \
    --query "Buckets[?starts_with(Name,'$account-platform-')].[Name,CreationDate]" --output text) || return
  states=$(listed states aws s3api list-objects-v2 --bucket "$STATE_BUCKET" --prefix eks/ \
    --query 'Contents[].[Key,LastModified]' --output text) || return
  {
    printf '%s\n' "$clusters" "$nats" "$volumes" "$secrets"
    sed -E "s/^$account-platform-(.*)-backups/\1/" <<<"$buckets"
    sed -E 's|^eks/([^/]+)/[^[:space:]]*|\1|' <<<"$states"
  } | CUTOFF=$cutoff python3 -c 'import datetime as d, os, sys
cutoff = d.datetime.fromisoformat(os.environ["CUTOFF"].replace("Z", "+00:00"))
oldest = {}
for line in sys.stdin:
    run, _, at = line.strip().partition("\t" if "\t" in line else " ")
    if not run or run == "None" or not at.strip():
        continue
    when = d.datetime.fromisoformat(at.strip().replace("Z", "+00:00"))
    when = when if when.tzinfo else when.replace(tzinfo=d.timezone.utc)
    oldest[run] = min(when, oldest.get(run, when))
print("\n".join(sorted(r for r, t in oldest.items() if t < cutoff)))'
}

# reap_one <kind> <id> <command...>: say it, count it, and unless a dry run, run
# <command...> <id> (aws takes no --quiet, unlike reap_each's gcloud).
reap_one() {
  local kind=$1 id=$2
  shift 2
  echo "reap $kind $id"
  REAPED+=("$kind $id")
  if ((DRY == 0)); then "$@" "$id" >/dev/null </dev/null; fi
}

# waits <command...>: an aws waiter, skipped in a dry run.
waits() { if ((DRY == 0)); then "$@"; fi; }

# reap_list <kind> <run> [<vpc>]: the IDs of one kind cloud_reap deletes for <run>, through
# listed; <vpc> for what is in a VPC. Reads cloud_reap's account.
reap_list() {
  local kind=$1 run=$2 vpc=${3:-} tag="Name=tag:run-id,Values=$2"
  case $kind in
    lbc) listed "load balancers and target groups" cloud_lbc "$run" ;;
    node-group) listed "node groups" aws eks list-nodegroups --cluster-name "platform-$run" --query nodegroups --output text ;;
    instance) listed instances aws ec2 describe-instances --filters "$tag" Name=instance-state-name,Values=pending,running,stopping,stopped \
      --query 'Reservations[].Instances[].InstanceId' --output text ;;
    nat-gateway) listed "NAT gateways" aws ec2 describe-nat-gateways --filter "$tag" --query "NatGateways[?State!='deleted'].NatGatewayId" --output text ;;
    address) listed addresses aws ec2 describe-addresses --filters "$tag" --query 'Addresses[].AllocationId' --output text ;;
    volume) listed volumes aws ec2 describe-volumes --filters "$tag" --query 'Volumes[].VolumeId' --output text ;;
    launch-template) listed "launch templates" aws ec2 describe-launch-templates --filters "$tag" --query 'LaunchTemplates[].LaunchTemplateId' --output text ;;
    secret) listed secrets aws secretsmanager list-secrets --filters Key=tag-key,Values=run-id "Key=tag-value,Values=$run" \
      --query 'SecretList[].ARN' --output text ;;
    bucket) listed buckets aws s3api list-buckets --query "Buckets[?Name=='$account-platform-$run-backups'].Name" --output text ;;
    vpc) listed VPCs aws ec2 describe-vpcs --filters "$tag" --query 'Vpcs[].VpcId' --output text ;;
    network-interface) listed "network interfaces of $vpc" aws ec2 describe-network-interfaces --filters "Name=vpc-id,Values=$vpc" \
      Name=status,Values=available --query 'NetworkInterfaces[].NetworkInterfaceId' --output text ;;
    security-group) listed "security groups of $vpc" aws ec2 describe-security-groups --filters "Name=vpc-id,Values=$vpc" \
      --query "SecurityGroups[?GroupName!='default'].GroupId" --output text ;;
    internet-gateway) listed "internet gateways of $vpc" aws ec2 describe-internet-gateways --filters "Name=attachment.vpc-id,Values=$vpc" \
      --query 'InternetGateways[].InternetGatewayId' --output text ;;
    subnet) listed "subnets of $vpc" aws ec2 describe-subnets --filters "Name=vpc-id,Values=$vpc" --query 'Subnets[].SubnetId' --output text ;;
    route-table) listed "route tables of $vpc" aws ec2 describe-route-tables --filters "Name=vpc-id,Values=$vpc" \
      --query 'RouteTables[?!(Associations[?Main])].RouteTableId' --output text ;;
    state) listed state aws s3api list-objects-v2 --bucket "$STATE_BUCKET" --prefix "eks/$run/" --query 'Contents[].Key' --output text ;;
    *) echo "eks.sh: reap_list: no kind $kind" >&2; return 1 ;;
  esac
}

# cloud_reap <cutoff>: every run that began before <cutoff>, by the aws CLI alone (no
# Terraform: its state may be half-written), each in dependency order: the Load Balancer
# Controller's NLBs, the node groups and the cluster (its add-ons, access entries and Pod
# Identity associations go with it), target groups, instances, NAT gateways and their
# addresses, volumes, launch templates, secrets, the backup bucket, then the VPC (network
# interfaces, security groups, internet gateway, subnets, route tables), and last the
# run's Terraform state in STATE_BUCKET. Every listing is taken once before the run's first
# deletion, so a failed one stops the reap with nothing of that run deleted and its state
# kept (PT-328); then each kind is listed again where it is deleted, as the deletions before
# it remove some (a node's disk goes with its node, EKS's security group with the cluster).
cloud_reap() {
  local cutoff=$1 runs run cluster vpc vpcs kind id ng account clusters live list
  account=$(listed account aws sts get-caller-identity --query Account --output text) || return
  runs=$(old_runs "$cutoff") || return
  clusters=$(listed clusters aws eks list-clusters --query clusters --output text | ids cluster) || return
  for run in $runs; do
    cluster=platform-$run live=0
    echo "== run $run"
    if grep -xF "cluster $cluster" <<<"$clusters" >/dev/null; then live=1; fi
    for kind in lbc instance nat-gateway address volume launch-template secret bucket state; do
      reap_list "$kind" "$run" >/dev/null || return
    done
    if ((live)); then reap_list node-group "$run" >/dev/null || return; fi
    vpcs=$(reap_list vpc "$run") || return
    for vpc in $vpcs; do
      for kind in network-interface security-group internet-gateway subnet route-table; do
        reap_list "$kind" "$run" "$vpc" >/dev/null || return
      done
    done

    list=$(reap_list lbc "$run") || return
    while read -r kind id; do
      if [[ $kind == load-balancer ]]; then reap_one "$kind" "$id" aws elbv2 delete-load-balancer --load-balancer-arn; fi
    done <<<"$list"
    if ((live)); then
      list=$(reap_list node-group "$run") || return
      for ng in $list; do
        reap_one node-group "$ng" aws eks delete-nodegroup --cluster-name "$cluster" --nodegroup-name
        waits aws eks wait nodegroup-deleted --cluster-name "$cluster" --nodegroup-name "$ng"
      done
      reap_one cluster "$cluster" aws eks delete-cluster --name
      waits aws eks wait cluster-deleted --name "$cluster"
    fi
    list=$(reap_list lbc "$run") || return
    while read -r kind id; do
      if [[ $kind == target-group ]]; then reap_one "$kind" "$id" aws elbv2 delete-target-group --target-group-arn; fi
    done <<<"$list"
    list=$(reap_list instance "$run") || return
    for id in $list; do
      reap_one instance "$id" aws ec2 terminate-instances --instance-ids
      waits aws ec2 wait instance-terminated --instance-ids "$id"
    done
    list=$(reap_list nat-gateway "$run") || return
    for id in $list; do
      reap_one nat-gateway "$id" aws ec2 delete-nat-gateway --nat-gateway-id
      waits aws ec2 wait nat-gateway-deleted --nat-gateway-ids "$id"
    done
    list=$(reap_list address "$run") || return
    for id in $list; do
      reap_one address "$id" aws ec2 release-address --allocation-id
    done
    list=$(reap_list volume "$run") || return
    for id in $list; do
      reap_one volume "$id" aws ec2 delete-volume --volume-id
    done
    list=$(reap_list launch-template "$run") || return
    for id in $list; do
      reap_one launch-template "$id" aws ec2 delete-launch-template --launch-template-id
    done
    list=$(reap_list secret "$run") || return
    for id in $list; do
      reap_one secret "$id" aws secretsmanager delete-secret --force-delete-without-recovery --secret-id
    done
    list=$(reap_list bucket "$run") || return
    for id in $list; do
      reap_one bucket "s3://$id" aws s3 rb --force
    done
    for vpc in $vpcs; do
      list=$(reap_list network-interface "$run" "$vpc") || return
      for id in $list; do
        reap_one network-interface "$id" aws ec2 delete-network-interface --network-interface-id
      done
      list=$(reap_list security-group "$run" "$vpc") || return
      for id in $list; do
        reap_one security-group "$id" aws ec2 delete-security-group --group-id
      done
      list=$(reap_list internet-gateway "$run" "$vpc") || return
      for id in $list; do
        waits aws ec2 detach-internet-gateway --vpc-id "$vpc" --internet-gateway-id "$id"
        reap_one internet-gateway "$id" aws ec2 delete-internet-gateway --internet-gateway-id
      done
      list=$(reap_list subnet "$run" "$vpc") || return
      for id in $list; do
        reap_one subnet "$id" aws ec2 delete-subnet --subnet-id
      done
      list=$(reap_list route-table "$run" "$vpc") || return
      for id in $list; do
        reap_one route-table "$id" aws ec2 delete-route-table --route-table-id
      done
      reap_one vpc "$vpc" aws ec2 delete-vpc --vpc-id
    done
    list=$(reap_list state "$run") || return
    for id in $list; do
      if [[ $id != None ]]; then drop_state aws s3 rm <<<"s3://$STATE_BUCKET/$id"; fi
    done
  done
}

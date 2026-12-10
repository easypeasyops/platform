# shellcheck shell=bash
# The EKS run's hooks (PT-157): what scripts/cloud-run.sh does in AWS, by the aws CLI as
# whoever the current credentials are (CI's role, or the laptop's). Sourced by
# `scripts/cloud-run.sh eks ...`; every hook a provider file defines is listed in
# cloud-run.sh's header. The install side (PT-157), then the teardown's: drain's wait and
# leftovers (PT-158).

# The foundation's one region (infra/aws/eks's backend): the hooks without the outputs
# (the front door's rules, the bucket) take it from here.
: "${AWS_REGION:=us-east-2}"
export AWS_REGION

# shellcheck disable=SC2034 # read by scripts/cloud-run.sh
CLOUD=AWS
# shellcheck disable=SC2034
CLOUD_TF_ROOT=infra/aws/eks # the root a run applies; its state is eks/<run_id>/
# EKS sizes its control plane before handing it over, unlike GKE's (gke.sh): install's
# own waits.
# shellcheck disable=SC2034
CLOUD_WAIT_SCALE=1
# The run's generated secrets reach Secrets Manager write-only (PT-141): a version's
# secret_string stays null in the state (secret_string_wo).
# shellcheck disable=SC2034
CLOUD_SECRET_VERSION=aws_secretsmanager_secret_version
# shellcheck disable=SC2034
CLOUD_SECRET_VALUE=secret_string

# cloud_tf_backend <state_bucket> <run_id>: terraform init's backend settings, one a line.
cloud_tf_backend() { printf '%s\n' "-backend-config=bucket=$1" "-backend-config=key=eks/$2/terraform.tfstate"; }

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
  while read -r kind query; do
    aws ec2 "describe-$kind" --filters "$tag" --query "$query" --output text | ids "$kind" || return
  done <<'LIST'
instances Reservations[].Instances[?State.Name!='terminated'][].InstanceId
nat-gateways NatGateways[?State!='deleted'].NatGatewayId
addresses Addresses[].AllocationId
vpcs Vpcs[].VpcId
network-interfaces NetworkInterfaces[].NetworkInterfaceId
security-groups SecurityGroups[].GroupId
volumes Volumes[].VolumeId
launch-templates LaunchTemplates[].LaunchTemplateId
LIST
  aws secretsmanager list-secrets --filters Key=tag-key,Values=run-id "Key=tag-value,Values=$run" \
    --query 'SecretList[].Name' --output text | ids secret || return
  cloud_drain_left "$run" || return
  account=$(aws sts get-caller-identity --query Account --output text) || return
  if aws s3api head-bucket --bucket "$account-platform-$run-backups" 2>/dev/null; then
    echo "bucket $account-platform-$run-backups"
  fi
}


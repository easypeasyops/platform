# shellcheck shell=bash
# The EKS run's hooks (PT-157): what scripts/cloud-run.sh does in AWS, by the aws CLI as
# whoever the current credentials are (CI's role, or the laptop's). Sourced by
# `scripts/cloud-run.sh eks ...`; every hook a provider file defines is listed in
# cloud-run.sh's header. The install side only so far: the teardown's (leftovers, reap)
# come with PT-158.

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

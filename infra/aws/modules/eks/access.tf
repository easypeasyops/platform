# What pods reach outside the cluster, through EKS Pod Identity: each ServiceAccount is
# associated with one of the foundation's roles, whose policy reaches only what carries
# the session's own cluster, namespace or ServiceAccount (infra/aws/foundation/
# pod-identity.tf). Nothing is annotated on a ServiceAccount.
locals {
  store_secrets = merge([
    for sa, secrets in var.secret_stores : { for s in secrets : s => sa }
  ]...)
  backup_principals = { for p in var.backup_principals : "${p.namespace}/${p.service_account}" => p }
}

# The run's backups (cluster contract, bucket): Barman Cloud writes <bucket>/<namespace>.
# Named after the cluster, which is what the backups role's policy matches. Deleted with
# the run, objects and all; private by the account's Block Public Access.
resource "aws_s3_bucket" "backups" {
  bucket        = "${var.account_id}-${local.name}-backups"
  force_destroy = true
}

# The run's secrets: made empty here, tagged with the one store that reads them and the
# run's cluster, which the secret-store role's policy matches. Named as the ExternalSecrets'
# remote keys are (grafana-admin), so no consumer changes. Deleted at once on destroy, so
# the next run can make the same name; a failed run's leftover makes the next apply fail
# until the reaper removes it.
resource "aws_secretsmanager_secret" "this" {
  for_each = local.store_secrets

  name                    = each.key
  recovery_window_in_days = 0
  tags = {
    secret-store     = each.value
    eks-cluster-name = aws_eks_cluster.this.name
  }
}

resource "aws_eks_pod_identity_association" "store" {
  for_each = var.secret_stores

  cluster_name    = aws_eks_cluster.this.name
  namespace       = "secret-store"
  service_account = each.key
  role_arn        = var.pod_role_arns["secret-store"]
}

resource "aws_eks_pod_identity_association" "backups" {
  for_each = local.backup_principals

  cluster_name    = aws_eks_cluster.this.name
  namespace       = each.value.namespace
  service_account = each.value.service_account
  role_arn        = var.pod_role_arns["backups"]
}

# The front door's load balancer (cluster contract, LoadBalancer): the platform's AWS Load
# Balancer Controller, in kube-system as its chart names it, makes the NLB as the
# foundation's lbc role.
resource "aws_eks_pod_identity_association" "lbc" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "kube-system"
  service_account = "aws-load-balancer-controller"
  role_arn        = var.pod_role_arns["lbc"]
}

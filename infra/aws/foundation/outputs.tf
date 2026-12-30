output "account_id" {
  description = "The account everything here lives in."
  value       = var.account_id
}

output "region" {
  description = "The region the EKS module builds in."
  value       = var.region
}

output "state_bucket" {
  description = "The state bucket: `-backend-config=bucket=` for this configuration and the EKS module's."
  value       = aws_s3_bucket.state.bucket
}

output "ci_role_arn" {
  description = "The role CI assumes (repository variable AWS_CI_ROLE_ARN)."
  value       = aws_iam_role.ci.arn
}

output "eks_cluster_role_arn" {
  description = "The role the EKS module's control plane runs as."
  value       = aws_iam_role.eks_cluster.arn
}

output "eks_node_role_arn" {
  description = "The role the EKS module's nodes run as."
  value       = aws_iam_role.eks_nodes.arn
}

output "eks_pod_role_arns" {
  description = "The roles the EKS module associates with its pods' ServiceAccounts (pod-identity.tf), by use: ebs-csi, secret-store, backups, lbc."
  value       = { for k, r in aws_iam_role.pods : k => r.arn }
}

output "ci_plan_role_arn" {
  description = "The read-only role a pull request's plan assumes (repository variable AWS_CI_PLAN_ROLE_ARN)."
  value       = aws_iam_role.ci_plan.arn
}

output "ci_apply_role_arn" {
  description = "The role an approved apply of this configuration assumes (repository variable AWS_CI_APPLY_ROLE_ARN)."
  value       = aws_iam_role.ci_apply.arn
}

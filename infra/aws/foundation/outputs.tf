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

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

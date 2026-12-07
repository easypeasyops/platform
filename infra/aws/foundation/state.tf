# Terraform's state, for the foundation (foundation/) and the EKS module. Versioned, so a
# bad write can be rolled back to an earlier version. Encrypted with S3's own key (SSE-S3,
# the default), private by the account's Block Public Access (account.tf).
resource "aws_s3_bucket" "state" {
  bucket = "${var.account_id}-tfstate"

  # Only the teardown destroys it, with the state already back on the laptop (RUNBOOK.md):
  # its old versions go with it, which S3 would otherwise refuse to delete the bucket over.
  force_destroy = true
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id

  versioning_configuration {
    status = "Enabled"
  }
}

# Old versions: the last 10 of each object are enough to roll back.
resource "aws_s3_bucket_lifecycle_configuration" "state" {
  bucket = aws_s3_bucket.state.id

  rule {
    id     = "old-versions"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days           = 1
      newer_noncurrent_versions = 10
    }
  }

  depends_on = [aws_s3_bucket_versioning.state]
}

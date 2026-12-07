# Account-wide defaults a new account leaves off. Block Public Access covers every bucket,
# the state bucket and the runs' backup buckets included, whatever their own settings say.
resource "aws_s3_account_public_access_block" "this" {
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Every new EBS volume in the region, a node's disk or a PersistentVolume, is encrypted with
# the account's AWS-managed key (aws/ebs). Per region: this one, where the runs build.
resource "aws_ebs_encryption_by_default" "this" {
  enabled = true
}

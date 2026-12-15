terraform {
  # ci.yml's TERRAFORM_VERSION is the version CI runs; Renovate moves both.
  required_version = "~> 1.17"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.75.0"
    }
  }

  # The state lives in the bucket this configuration makes (state.tf), so its name and region
  # are given at init: `terraform init -backend-config=bucket=<account_id>-tfstate
  # -backend-config=region=<platform.yaml's aws.region>`. The first apply
  # runs before the bucket exists, with a local backend_override.tf (RUNBOOK.md, The AWS
  # foundation). use_lockfile: the lock is an object next to the state, no DynamoDB table.
  backend "s3" {
    key          = "foundation/terraform.tfstate"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region

  # Credentials for any other account fail the plan instead of changing that account.
  allowed_account_ids = [var.account_id]

  default_tags {
    tags = {
      managed-by = "terraform"
      stack      = "foundation"
    }
  }
}

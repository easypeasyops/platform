# One EKS run (PT-155): the cluster modules/eks makes, in the foundation's account, as
# whoever applies (CI's role, or the laptop). Its state is the run's own, beside the
# foundation's:
#   terraform init -backend-config=bucket=<account_id>-tfstate -backend-config=key=eks/<run_id>/terraform.tfstate
#     -backend-config=region=<platform.yaml's aws.region>   (scripts/cloud-run.sh eks backend)
terraform {
  required_version = "~> 1.17"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.75.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "3.9.1"
    }
  }

  backend "s3" {
    encrypt      = true
    use_lockfile = true
  }
}

# The foundation's outputs: the account, the region, the roles.
data "terraform_remote_state" "foundation" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "foundation/terraform.tfstate"
    region = var.region
  }
}

locals {
  foundation = data.terraform_remote_state.foundation.outputs
}

provider "aws" {
  region              = local.foundation.region
  allowed_account_ids = [local.foundation.account_id]

  # run-id on everything the provider makes, for the reaper and the leftover check.
  default_tags {
    tags = {
      managed-by = "terraform"
      stack      = "eks"
      run-id     = var.run_id
    }
  }
}

# Who applies gets cluster admin through an access entry too: the role behind the session,
# not the session (CI's platform-ci, or the laptop's).
data "aws_caller_identity" "current" {}

data "aws_iam_session_context" "current" {
  arn = data.aws_caller_identity.current.arn
}

module "eks" {
  source = "../modules/eks"

  account_id           = local.foundation.account_id
  region               = local.foundation.region
  run_id               = var.run_id
  cluster_role_arn     = local.foundation.eks_cluster_role_arn
  node_role_arn        = local.foundation.eks_node_role_arn
  pod_role_arns        = local.foundation.eks_pod_role_arns
  admin_principal_arns = distinct([local.foundation.ci_role_arn, data.aws_iam_session_context.current.issuer_arn])
  backup_principals    = var.backup_principals
  secret_stores        = var.secret_stores
  generated_secrets    = var.generated_secrets
}

# The module's input validation, offline: mocked providers, plan only.
# Run: terraform init -backend=false && terraform test (CI's terraform job copies in
# infra/aws/eks's lock file first, so the providers are the ones a run uses).

mock_provider "aws" {
  source = "./tests/mocks"
}
mock_provider "random" {}

variables {
  account_id           = "123456789012"
  region               = "us-east-2"
  run_id               = "r1"
  cluster_role_arn     = "arn:aws:iam::123456789012:role/platform-eks-cluster"
  node_role_arn        = "arn:aws:iam::123456789012:role/platform-eks-nodes"
  admin_principal_arns = ["arn:aws:iam::123456789012:role/platform-ci"]
  pod_role_arns = {
    ebs-csi       = "arn:aws:iam::123456789012:role/platform-eks-ebs-csi"
    secret-store  = "arn:aws:iam::123456789012:role/platform-eks-secret-store"
    secret-broker = "arn:aws:iam::123456789012:role/platform-eks-secret-broker"
    backups       = "arn:aws:iam::123456789012:role/platform-eks-backups"
    lbc           = "arn:aws:iam::123456789012:role/platform-eks-lbc"
  }
}

# run_id names the cluster (platform-<run_id>) and the bucket (at most 63 characters).

run "run_id_thirty_one_characters" {
  command = plan
  variables {
    run_id = "a123456789012345678901234567890"
  }
}

run "run_id_one_character" {
  command = plan
  variables {
    run_id = "a"
  }
  expect_failures = [var.run_id]
}

run "run_id_thirty_two_characters" {
  command = plan
  variables {
    run_id = "a1234567890123456789012345678901"
  }
  expect_failures = [var.run_id]
}

run "run_id_uppercase" {
  command = plan
  variables {
    run_id = "Weekly"
  }
  expect_failures = [var.run_id]
}

run "run_id_ending_with_a_hyphen" {
  command = plan
  variables {
    run_id = "weekly-"
  }
  expect_failures = [var.run_id]
}

# A secret belongs to one store: listed by two, it would be tagged for only one (PT-145).

run "secret_under_two_stores" {
  command = plan
  variables {
    secret_stores = { platform-reader = ["grafana-admin"], app-reader = ["grafana-admin", "app-db"] }
  }
  expect_failures = [var.secret_stores]
}

run "generated_secret_without_properties" {
  command = plan
  variables {
    secret_stores     = { platform-reader = ["grafana-admin"] }
    generated_secrets = { grafana-admin = [] }
  }
  expect_failures = [var.generated_secrets]
}

# Pod Identity associates a ServiceAccount, never a whole namespace.

run "backup_principal_without_service_account" {
  command = plan
  variables {
    backup_principals = [{ namespace = "restore-drill" }]
  }
  expect_failures = [var.backup_principals]
}

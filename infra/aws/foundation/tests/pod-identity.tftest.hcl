# The pods' roles reach only their own run's and their own store's resources (PT-155),
# offline: a mocked provider, plan only. One role serves every run, so the scoping is all
# in the conditions on Pod Identity's session tags, and a dropped condition opens every
# run's secrets or bucket to every pod with the role.
# Run: terraform init -backend=false && terraform test

mock_provider "aws" {
  # A role's trust policy must parse as JSON, which the mock's made-up string doesn't.
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{}" }
  }
}

variables {
  account_id   = "123456789012"
  budget_email = "alerts@example.com"
}

run "secret_store_reads_its_own_secrets_only" {
  command = plan

  assert {
    condition = local.pod_policies["secret-store"].Statement[0].Condition == {
      StringEquals = {
        "aws:ResourceTag/secret-store"          = "$${aws:PrincipalTag/kubernetes-service-account}"
        "aws:ResourceTag/eks-cluster-name"      = "$${aws:PrincipalTag/eks-cluster-name}"
        "aws:PrincipalTag/kubernetes-namespace" = "secret-store"
      }
    }
    error_message = "A store reads a secret only if it is tagged with that store and the store's own cluster, from the secret-store namespace."
  }
  assert {
    condition     = local.pod_policies["secret-store"].Statement[0].Action == ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    error_message = "A store only reads."
  }
}

run "backups_reach_their_own_runs_bucket_only" {
  command = plan

  assert {
    condition = local.pod_policies.backups.Statement[0].Resource == [
      "arn:aws:s3:::123456789012-$${aws:PrincipalTag/eks-cluster-name}-backups",
      "arn:aws:s3:::123456789012-$${aws:PrincipalTag/eks-cluster-name}-backups/*",
    ]
    error_message = "Reads stay in the bucket named after the session's own cluster."
  }
  assert {
    condition     = local.pod_policies.backups.Statement[1].Resource == "arn:aws:s3:::123456789012-$${aws:PrincipalTag/eks-cluster-name}-backups/$${aws:PrincipalTag/kubernetes-namespace}/*"
    error_message = "Writes stay under the session's own namespace in its own run's bucket."
  }
  assert {
    condition     = local.pod_policies.backups.Statement[1].Action == ["s3:PutObject", "s3:DeleteObject"]
    error_message = "Only objects are written; the bucket's settings stay out of reach."
  }
}

run "roles" {
  command = plan

  assert {
    condition     = toset([for r in aws_iam_role.pods : r.name]) == toset(["platform-eks-ebs-csi", "platform-eks-secret-store", "platform-eks-backups", "platform-eks-lbc"])
    error_message = "One role per use, named as the EKS module expects."
  }
}

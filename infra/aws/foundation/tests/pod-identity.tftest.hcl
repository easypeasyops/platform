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
  region       = "us-east-2" # platform.yaml's aws.region in a real apply
  # CI's own repository in a real apply (terraform-plan.yml).
  github_repository     = "example/platform"
  github_subject_prefix = "repo:example@1/platform@2"
}

run "secret_store_reads_its_own_secrets_only" {
  command = plan

  assert {
    condition = local.pod_policies["secret-store"].Statement[0].Condition == {
      StringEquals = {
        "aws:ResourceTag/secret-store"                = "$${aws:PrincipalTag/secret-store}"
        "aws:ResourceTag/eks-cluster-name"            = "$${aws:PrincipalTag/eks-cluster-name}"
        "aws:PrincipalTag/kubernetes-namespace"       = "external-secrets"
        "aws:PrincipalTag/kubernetes-service-account" = "external-secrets"
      }
    }
    error_message = "A store reads a secret only if it is tagged with the store its session names and with the cluster Pod Identity tagged External Secrets' controller with."
  }
  assert {
    condition     = local.pod_policies["secret-store"].Statement[0].Action == ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    error_message = "A store only reads."
  }
}

run "only_the_broker_becomes_the_secret_store_for_one_store" {
  command = plan

  assert {
    condition = local.pod_policies["secret-broker"].Statement == [{
      Sid      = "BecomeSecretStoreForOneStore"
      Effect   = "Allow"
      Action   = ["sts:AssumeRole", "sts:TagSession"]
      Resource = "arn:aws:iam::123456789012:role/platform-eks-secret-store"
      Condition = {
        Null                        = { "aws:RequestTag/secret-store" = "false" }
        "ForAllValues:StringEquals" = { "aws:TagKeys" = ["secret-store", "eks-cluster-arn", "eks-cluster-name", "kubernetes-namespace", "kubernetes-service-account", "kubernetes-pod-name", "kubernetes-pod-uid"] }
      }
    }]
    error_message = "The broker can only become secret-store, and only naming a store beside Pod Identity's transitive tags."
  }
  assert {
    condition = (
      one(data.aws_iam_policy_document.secret_store.statement[0].principals).identifiers == toset(["arn:aws:iam::123456789012:root"])
      && toset(one(data.aws_iam_policy_document.secret_store.statement[0].condition).values) == toset(["arn:aws:iam::123456789012:role/platform-eks-secret-broker"])
    )
    error_message = "secret-store trusts only the broker, not Pod Identity: no pod is the store directly."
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
    condition     = toset([for r in aws_iam_role.pods : r.name]) == toset(["platform-eks-ebs-csi", "platform-eks-secret-store", "platform-eks-backups", "platform-eks-lbc", "platform-eks-secret-broker"])
    error_message = "One role per use, named as the EKS module expects."
  }
}

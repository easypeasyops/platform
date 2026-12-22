# GitHub Actions assumes the CI role (ci.tf) with its OIDC token, so no key is ever stored.
# AWS checks GitHub's certificate against its own trusted CAs, so no thumbprint is pinned.
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

# Who may assume the CI role: a token for this repository's main branch, or for a pull request
# into main in it (PT-342: terraform-plan.yml plans a foundation PR). Another branch's token says its
# own ref and is refused; a fork's PR gets no OIDC token at all. The repository uses GitHub's
# immutable subject, which names the owner and the repository by ID too, so a re-created
# repository of the same name doesn't match. Unlike GCP's provider (infra/gcp/foundation/wif.tf),
# IAM can't check the workflow file: any workflow on main, or in a same-repository PR, may
# assume it. The role can write (ci.tf: EKS, EC2, load balancers, run buckets and secrets),
# so whoever can push a branch here can use those rights from a PR's workflow.
data "aws_iam_policy_document" "ci_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["${var.github_subject_prefix}:ref:refs/heads/main"]
    }
  }

  # A pull request into main (its token's base_ref; a push's is empty, so it's a statement
  # of its own).
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["${var.github_subject_prefix}:pull_request"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:base_ref"
      values   = ["main"]
    }
  }
}

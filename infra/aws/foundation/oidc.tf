# GitHub Actions assumes the CI role (ci.tf) with its OIDC token, so no key is ever stored.
# AWS checks GitHub's certificate against its own trusted CAs, so no thumbprint is pinned.
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

# Who may assume the CI role: a token for this repository's main branch, nothing else. A pull
# request's token says `pull_request`, another branch's its own ref, and a fork's its own
# repository, so they are all refused. The repository uses GitHub's immutable subject, which
# names the owner and the repository by ID too, so a re-created repository of the same name
# doesn't match. Unlike GCP's provider (infra/gcp/foundation/wif.tf), IAM can't check the
# workflow file: any workflow on main may assume it, and main changes only through a
# reviewed PR.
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
}

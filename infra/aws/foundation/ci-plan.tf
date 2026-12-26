# The role a pull request's plan acts as (terraform-plan.yml, PT-342): read only, so a PR's
# own workflow and .tf files can't write with it. CI's write role (ci.tf) admits main only
# (oidc.tf). Reading the state is ReadOnlyAccess's s3:GetObject and s3:ListBucket; the plan
# runs with -lock=false, so it writes no lock object (versions.tf: use_lockfile). It reads
# every object in the account, the state (and its sensitive values, such as the budget
# email) and the run buckets included, but no Secrets Manager value.
data "aws_iam_policy_document" "ci_plan_trust" {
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

    # A pull request's token in this repository (the immutable subject, as oidc.tf). IAM
    # checks neither the PR's base branch nor the workflow file: any same-repository PR's
    # workflow may assume it, which is why it only reads. A fork's PR gets no token.
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["${var.github_subject_prefix}:pull_request"]
    }
  }
}

resource "aws_iam_role" "ci_plan" {
  name                 = "platform-ci-plan"
  description          = "A pull request's terraform plan in ${var.github_repository}, read only"
  assume_role_policy   = data.aws_iam_policy_document.ci_plan_trust.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy_attachment" "ci_plan_read" {
  role       = aws_iam_role.ci_plan.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}
# PT-342 demo: this comment changes nothing; it only starts a pull request plan.

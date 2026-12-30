# The approved apply's role can't widen its own access (PT-381), offline: a mocked provider,
# plan only. Every other role carries the boundary, and the apply's role changes a role only
# while it does.
# Run: terraform init -backend=false && terraform test

mock_provider "aws" {
  override_during = plan

  # A role's trust policy must parse as JSON, which the mock's made-up string doesn't.
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{}" }
  }
  mock_resource "aws_iam_policy" {
    defaults = { arn = "arn:aws:iam::123456789012:policy/platform-boundary" }
  }
  mock_resource "aws_iam_openid_connect_provider" {
    defaults = { arn = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::123456789012-tfstate" }
  }
}

variables {
  account_id            = "123456789012"
  budget_email          = "alerts@example.com"
  region                = "us-east-2"
  github_repository     = "example/platform"
  github_subject_prefix = "repo:example@1/platform@2"
}

run "every_other_role_has_the_boundary" {
  command = plan

  assert {
    condition = alltrue([
      for r in concat([aws_iam_role.ci, aws_iam_role.ci_plan, aws_iam_role.eks_cluster, aws_iam_role.eks_nodes], values(aws_iam_role.pods)) :
      r.permissions_boundary == "arn:aws:iam::123456789012:policy/platform-boundary"
    ])
    error_message = "A role without the boundary can't be changed by an approved apply, and nothing caps it."
  }
  assert {
    condition     = local.boundary_arn == aws_iam_policy.boundary.arn
    error_message = "The apply's condition must name the boundary this configuration makes."
  }
}

run "the_boundary_allows_no_iam_change" {
  command = plan

  assert {
    condition     = data.aws_iam_policy_document.boundary.statement[0].not_actions == toset(["iam:*"])
    error_message = "The boundary's broad statement must leave IAM out."
  }
  assert {
    condition = toset(flatten([
      for s in data.aws_iam_policy_document.boundary.statement : tolist(s.actions) if s.effect != "Deny" && s.actions != null
    ])) == toset(["iam:Get*", "iam:List*", "iam:Generate*", "iam:Simulate*", "iam:PassRole", "iam:CreateServiceLinkedRole"])
    error_message = "Of IAM, a bounded role only reads, passes the platform's roles and makes service-linked ones."
  }
}

run "only_the_approved_environment_may_apply" {
  command = plan

  assert {
    condition = anytrue([
      for c in data.aws_iam_policy_document.ci_apply_trust.statement[0].condition :
      endswith(c.variable, ":sub") && c.test == "StringEquals" && toset(c.values) == toset(["repo:example@1/platform@2:environment:foundation-apply"])
    ])
    error_message = "Only a job in the foundation-apply environment, which waits for the owner, assumes the role."
  }
}

run "the_apply_role_changes_only_bounded_roles_and_never_itself" {
  command = plan

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.ci_apply.statement :
      s.sid == "TagRoles" || s.effect == "Deny" || !anytrue([for a in s.actions : startswith(a, "iam:")]) || (
        one(s.condition).variable == "iam:PermissionsBoundary" && one(s.condition).test == "StringEquals"
        && toset(one(s.condition).values) == toset(["arn:aws:iam::123456789012:policy/platform-boundary"])
      )
    ])
    error_message = "Every IAM change but tagging needs the boundary on the role."
  }
  assert {
    condition = !anytrue(flatten([
      for s in data.aws_iam_policy_document.ci_apply.statement : [
        for a in s.actions : can(regex("\\*|Boundary$|Policy$|PolicyVersion$|OpenIDConnect|PassRole", a))
        && !contains(["iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:AttachRolePolicy", "iam:DetachRolePolicy", "iam:UpdateAssumeRolePolicy", "iam:PutRolePermissionsBoundary"], a)
      ] if s.effect != "Deny"
    ]))
    error_message = "It must not take a boundary off, edit a managed policy or the OIDC provider, pass a role, or use a wildcard."
  }
  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.ci_apply.statement :
      s.effect == "Deny" && toset(s.resources) == toset(["arn:aws:iam::123456789012:role/platform-ci-apply"])
      && length(setsubtract(["iam:PutRolePolicy", "iam:AttachRolePolicy", "iam:UpdateAssumeRolePolicy", "iam:PutRolePermissionsBoundary"], s.actions)) == 0
    ])
    error_message = "It never changes its own policies, trust or boundary."
  }
}

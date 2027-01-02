# The role an approved apply of this configuration acts as (PT-381): a job in the GitHub
# environment below, which only the owner approves. It changes the budget and the platform's
# roles, who may assume them included, and nothing that would lift a limit: not itself, not
# the boundary, not the OIDC provider, not the state bucket or the account's defaults
# (account.tf). Those stay applied from the laptop (RUNBOOK.md, The AWS foundation).
locals {
  apply_environment = "foundation-apply"
  apply_role_arn    = "arn:aws:iam::${var.account_id}:role/platform-ci-apply"
  boundary_arn      = "arn:aws:iam::${var.account_id}:policy/platform-boundary"
  platform_roles    = "arn:aws:iam::${var.account_id}:role/platform-*"
}

# The most any other role here can ever do, whatever its own policies say: what today's roles
# use between them (ci.tf, pod-identity.tf and AWS's policies attached there), and nothing
# else. An approved apply may make a role and choose who assumes it, so this is what keeps
# that role from more than the roles here already have. A boundary grants nothing by itself.
# A role that needs a new service gets it here first, from the laptop.
data "aws_iam_policy_document" "boundary" {
  statement {
    sid       = "RunInTheRegion"
    actions   = ["ec2:*", "eks:*", "elasticloadbalancing:*", "autoscaling:*"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.region]
    }
  }

  statement {
    sid    = "Read"
    effect = "Allow"
    # What a plan, a run's checks, the nodes and the load balancer controller read. No secret
    # value and no object: those are below.
    actions = [
      "iam:Get*", "iam:List*", "budgets:Describe*", "budgets:List*", "budgets:View*",
      "s3:GetAccountPublicAccessBlock", "s3:GetBucket*", "s3:GetEncryptionConfiguration", "s3:GetLifecycleConfiguration",
      "s3:GetReplicationConfiguration", "s3:GetAccelerateConfiguration", "s3:List*",
      "secretsmanager:DescribeSecret", "secretsmanager:GetResourcePolicy", "secretsmanager:ListSecrets",
      "kms:Describe*", "kms:List*", "ecr:BatchCheckLayerAvailability", "ecr:BatchGet*", "ecr:Describe*", "ecr:Get*", "ecr:List*",
      "acm:DescribeCertificate", "acm:ListCertificates", "cognito-idp:DescribeUserPoolClient",
    ]
    resources = ["*"]
  }

  statement {
    sid = "LoadBalancerControllersFirewall"
    # The controller's documented policy (policies/aws-load-balancer-controller.json).
    actions = [
      "waf-regional:AssociateWebACL", "waf-regional:DisassociateWebACL", "waf-regional:GetWebACL*",
      "wafv2:AssociateWebACL", "wafv2:DisassociateWebACL", "wafv2:GetWebACL*",
      "shield:CreateProtection", "shield:DeleteProtection", "shield:DescribeProtection", "shield:GetSubscriptionState",
    ]
    resources = ["*"]
  }

  statement {
    sid       = "RunBackupBuckets"
    actions   = ["s3:*"]
    resources = ["arn:aws:s3:::${var.account_id}-platform-*-backups", "arn:aws:s3:::${var.account_id}-platform-*-backups/*"]
  }

  statement {
    sid       = "StateObjects"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.state.arn}/*"]
  }

  statement {
    sid = "RunSecrets"
    actions = [
      "secretsmanager:CreateSecret", "secretsmanager:TagResource", "secretsmanager:UntagResource",
      "secretsmanager:PutSecretValue", "secretsmanager:UpdateSecret", "secretsmanager:DeleteSecret",
      "secretsmanager:GetSecretValue",
    ]
    resources = ["arn:aws:secretsmanager:${var.region}:${var.account_id}:secret:*"]
  }

  statement {
    sid       = "BecomeTheSecretStore"
    actions   = ["sts:AssumeRole", "sts:TagSession"]
    resources = [local.secret_store_arn]
  }

  statement {
    sid       = "NodesPodIdentity"
    actions   = ["eks-auth:AssumeRoleForPodIdentity"]
    resources = ["*"]
  }

  statement {
    sid       = "PassTheRunsRoles"
    actions   = ["iam:PassRole"]
    resources = ["arn:aws:iam::${var.account_id}:role/platform-eks-*"]
  }

  statement {
    sid       = "ServiceLinkedRoles"
    actions   = ["iam:CreateServiceLinkedRole"]
    resources = ["arn:aws:iam::${var.account_id}:role/aws-service-role/*"]
  }

  statement {
    sid    = "NotTheAccountsDefaults"
    effect = "Deny"
    # account.tf's encryption by default is inside ec2:* above.
    actions   = ["ec2:DisableEbsEncryptionByDefault", "ec2:ModifyEbsDefaultKmsKeyId", "ec2:ResetEbsDefaultKmsKeyId"]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "boundary" {
  name        = "platform-boundary"
  description = "The most a platform role can do, whatever its policies say"
  policy      = data.aws_iam_policy_document.boundary.json
}

# Only a job in the environment: its token's `sub` names the environment instead of the
# branch. The environment admits main only and waits for the owner's approval. GitHub makes
# a missing environment with no protection, so it exists before this role does (RUNBOOK.md).
data "aws_iam_policy_document" "ci_apply_trust" {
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
      values   = ["${var.github_subject_prefix}:environment:${local.apply_environment}"]
    }
  }
}

resource "aws_iam_role" "ci_apply" {
  name                 = "platform-ci-apply"
  description          = "An approved apply of the foundation in ${var.github_repository}"
  assume_role_policy   = data.aws_iam_policy_document.ci_apply_trust.json
  max_session_duration = 3600
}

# To plan before it applies, as CI's own plan does.
resource "aws_iam_role_policy_attachment" "ci_apply_read" {
  role       = aws_iam_role.ci_apply.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

data "aws_iam_policy_document" "ci_apply" {
  statement {
    sid = "ChangeBoundedRoles"
    # Only while the role has the boundary, or is made with it. Taking the boundary off
    # (DeleteRolePermissionsBoundary) isn't here, and setting another doesn't match.
    actions = [
      "iam:CreateRole", "iam:DeleteRole", "iam:UpdateRole", "iam:UpdateRoleDescription", "iam:UpdateAssumeRolePolicy",
      "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:AttachRolePolicy", "iam:DetachRolePolicy",
      "iam:PutRolePermissionsBoundary",
    ]
    resources = [local.platform_roles]

    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [local.boundary_arn]
    }
  }

  statement {
    sid       = "TagRoles"
    actions   = ["iam:TagRole", "iam:UntagRole"] # IAM has no boundary condition for these
    resources = [local.platform_roles]
  }

  statement {
    sid    = "NeverItself"
    effect = "Deny"
    # It has no boundary, so the first statement doesn't reach it; this keeps that true if
    # it is ever given one. Reading itself stays allowed: the plan refreshes this role too.
    actions = [
      "iam:CreateRole", "iam:DeleteRole", "iam:UpdateRole", "iam:UpdateRoleDescription", "iam:UpdateAssumeRolePolicy",
      "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:AttachRolePolicy", "iam:DetachRolePolicy",
      "iam:PutRolePermissionsBoundary", "iam:DeleteRolePermissionsBoundary", "iam:TagRole", "iam:UntagRole",
    ]
    resources = [local.apply_role_arn]
  }

  statement {
    sid       = "Budget"
    actions   = ["budgets:ModifyBudget", "budgets:TagResource", "budgets:UntagResource"]
    resources = ["arn:aws:budgets::${var.account_id}:budget/platform monthly"]
  }

  statement {
    sid       = "FoundationState"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"] # the state and its lock file
    resources = ["${aws_s3_bucket.state.arn}/foundation/*"]
  }
}

resource "aws_iam_role_policy" "ci_apply" {
  name   = "foundation-apply"
  role   = aws_iam_role.ci_apply.id
  policy = data.aws_iam_policy_document.ci_apply.json
}

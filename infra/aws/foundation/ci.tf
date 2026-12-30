# The role CI acts as: it will build, test and destroy the EKS run (PT-155, PT-157) and plans
# this configuration on main. It can't create or change IAM roles or policies, so it can't
# widen its own access: an approved apply acts as a role of its own (ci-apply.tf).
resource "aws_iam_role" "ci" {
  name                 = "platform-ci"
  description          = "GitHub Actions in ${var.github_repository}, through OIDC"
  assume_role_policy   = data.aws_iam_policy_document.ci_trust.json
  max_session_duration = 7200                        # a run's create, install, checks and destroy
  permissions_boundary = aws_iam_policy.boundary.arn # ci-apply.tf
}

# Read everything, to plan this configuration and to check a run left nothing behind. The
# account holds only the platform, and secret values aren't readable with it.
resource "aws_iam_role_policy_attachment" "ci_read" {
  role       = aws_iam_role.ci.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

data "aws_iam_policy_document" "ci" {
  statement {
    sid = "EksRunInTheRegion"
    # EKS, the run's VPC, subnets, NAT, security groups and nodes, and the load balancers a
    # Service makes, which a teardown deletes if Kubernetes left them.
    actions   = ["eks:*", "ec2:*", "elasticloadbalancing:*"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.region]
    }
  }

  statement {
    sid = "PassOnlyTheEksRoles"
    # Hand the cluster and the nodes their roles below, and no other.
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.eks_cluster.arn, aws_iam_role.eks_nodes.arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["eks.amazonaws.com", "ec2.amazonaws.com"]
    }
  }

  statement {
    sid = "PassOnlyThePodRoles"
    # Associate the pods' roles (pod-identity.tf) with a run's ServiceAccounts.
    actions   = ["iam:PassRole"]
    resources = [for r in aws_iam_role.pods : r.arn]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["pods.eks.amazonaws.com"]
    }
  }

  statement {
    sid = "RunBackupBuckets"
    # A run's backup bucket, <account_id>-platform-<run_id>-backups, and its objects (a
    # destroy empties it). The state bucket's name doesn't match.
    actions   = ["s3:*"]
    resources = ["arn:aws:s3:::${var.account_id}-platform-*-backups", "arn:aws:s3:::${var.account_id}-platform-*-backups/*"]
  }

  statement {
    sid = "MakeRunSecrets"
    # A run's secrets are created with a run-id tag...
    actions   = ["secretsmanager:CreateSecret", "secretsmanager:TagResource"]
    resources = ["*"]

    condition {
      test     = "Null"
      variable = "aws:RequestTag/run-id"
      values   = ["false"]
    }
  }

  statement {
    sid = "ChangeRunSecrets"
    # ...and only secrets with one are written or deleted. Reading a value isn't granted.
    actions   = ["secretsmanager:PutSecretValue", "secretsmanager:UpdateSecret", "secretsmanager:DeleteSecret", "secretsmanager:UntagResource"]
    resources = ["*"]

    condition {
      test     = "Null"
      variable = "aws:ResourceTag/run-id"
      values   = ["false"]
    }
  }

  statement {
    sid = "ServiceLinkedRoles"
    # The first cluster, node group and load balancer each create their service's role.
    actions   = ["iam:CreateServiceLinkedRole"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "iam:AWSServiceName"
      values   = ["eks.amazonaws.com", "eks-nodegroup.amazonaws.com", "elasticloadbalancing.amazonaws.com", "autoscaling.amazonaws.com"]
    }
  }

  statement {
    sid = "StateObjects"
    # The state and its lock file. Read and write objects only: the bucket itself, its
    # versioning and its policy stay out of reach.
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.state.arn}/*"]
  }
}

resource "aws_iam_role_policy" "ci" {
  name   = "eks-run"
  role   = aws_iam_role.ci.id
  policy = data.aws_iam_policy_document.ci.json
}

# The cluster's and the nodes' roles, made here because CI can't make roles. CI may only
# pass them (above); AWS's managed policies are the minimum EKS documents for each.
data "aws_iam_policy_document" "assume" {
  for_each = toset(["eks", "ec2"])

  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["${each.key}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "eks_cluster" {
  name                 = "platform-eks-cluster"
  description          = "The EKS run's control plane"
  assume_role_policy   = data.aws_iam_policy_document.assume["eks"].json
  permissions_boundary = aws_iam_policy.boundary.arn # ci-apply.tf
}

resource "aws_iam_role_policy_attachment" "eks_cluster" {
  role       = aws_iam_role.eks_cluster.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonEKSClusterPolicy"
}

resource "aws_iam_role" "eks_nodes" {
  name                 = "platform-eks-nodes"
  description          = "The EKS run's nodes"
  assume_role_policy   = data.aws_iam_policy_document.assume["ec2"].json
  permissions_boundary = aws_iam_policy.boundary.arn # ci-apply.tf
}

resource "aws_iam_role_policy_attachment" "eks_nodes" {
  for_each = toset(["AmazonEKSWorkerNodePolicy", "AmazonEKS_CNI_Policy", "AmazonEC2ContainerRegistryReadOnly"])

  role       = aws_iam_role.eks_nodes.name
  policy_arn = "arn:aws:iam::aws:policy/${each.value}"
}

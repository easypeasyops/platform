# The roles the EKS run's pods act as through EKS Pod Identity (PT-155), made here because
# CI can't make roles. Each run's module only associates them with its ServiceAccounts. One
# role serves every run, so a policy reaches no further than the session tags Pod Identity
# puts on each session allow: the cluster (eks-cluster-name), the namespace and the
# ServiceAccount. A run's pods reach only that run's bucket and secrets.
locals {
  pod_roles = {
    ebs-csi      = "The EKS run's EBS CSI controller: volumes for PersistentVolumeClaims"
    secret-store = "The EKS run's ClusterSecretStores: each store reads only its own secrets"
    backups      = "The EKS run's databases and restore drills: the run's backup bucket"
    lbc          = "The EKS run's AWS Load Balancer Controller: the front door's NLB"
  }

  # The backup bucket a session may use: the one named after its own cluster, which the
  # module names <account_id>-<cluster>-backups (platform-<run_id> is the cluster).
  backup_bucket = "arn:aws:s3:::${var.account_id}-$${aws:PrincipalTag/eks-cluster-name}-backups"

  pod_policies = {
    secret-store = {
      Version = "2012-10-17"
      Statement = [{
        Sid      = "OwnStoresSecretsInOwnRun"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
        Resource = "arn:aws:secretsmanager:${var.region}:${var.account_id}:secret:*"
        Condition = {
          StringEquals = {
            # The module tags each secret with the store that reads it (one store per secret)
            # and the run's cluster; the session's tags are the store's ServiceAccount's.
            "aws:ResourceTag/secret-store"          = "$${aws:PrincipalTag/kubernetes-service-account}"
            "aws:ResourceTag/eks-cluster-name"      = "$${aws:PrincipalTag/eks-cluster-name}"
            "aws:PrincipalTag/kubernetes-namespace" = "secret-store"
          }
        }
      }]
    }
    backups = {
      Version = "2012-10-17"
      Statement = [
        {
          # Barman Cloud checks the bucket before it writes; a restore drill lists and reads
          # any database's backups, as on kind and GKE.
          Sid      = "ReadOwnRunsBucket"
          Effect   = "Allow"
          Action   = ["s3:ListBucket", "s3:GetBucketLocation", "s3:GetObject"]
          Resource = [local.backup_bucket, "${local.backup_bucket}/*"]
        },
        {
          # Writes only under <bucket>/<namespace>/, where Barman Cloud archives a namespace's
          # database (the chart's destinationPath).
          Sid      = "WriteOwnNamespacesPrefix"
          Effect   = "Allow"
          Action   = ["s3:PutObject", "s3:DeleteObject"]
          Resource = "${local.backup_bucket}/$${aws:PrincipalTag/kubernetes-namespace}/*"
        },
      ]
    }
  }
}

# Pod Identity's agent assumes the role for a pod and tags the session, in this account only.
data "aws_iam_policy_document" "pods" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]

    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [var.account_id]
    }
  }
}

resource "aws_iam_role" "pods" {
  for_each = local.pod_roles

  name               = "platform-eks-${each.key}"
  description        = each.value
  assume_role_policy = data.aws_iam_policy_document.pods.json
}

# The EBS CSI driver's documented policy: it makes, tags and deletes volumes only where
# its own ebs.csi.aws.com tags are, which volumes of other drivers don't carry.
resource "aws_iam_role_policy_attachment" "ebs_csi" {
  role       = aws_iam_role.pods["ebs-csi"].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy"
}

# The AWS Load Balancer Controller's documented policy, upstream's file as released
# (policies/aws-load-balancer-controller.json, from
# github.com/kubernetes-sigs/aws-load-balancer-controller/blob/v3.7.1/docs/install/iam_policy.json,
# sha256 0d028fc8a4e35db73618098b3f6b9bdd2941425fde8c0e054c4f89fc6d667bb8): replaced whole on
# a bump, never edited. It changes and deletes only load balancers, target groups and
# security groups that carry its own elbv2.k8s.aws/cluster tag.
resource "aws_iam_role_policy" "lbc" {
  name   = "aws-load-balancer-controller"
  role   = aws_iam_role.pods["lbc"].id
  policy = file("${path.module}/policies/aws-load-balancer-controller.json")
}

resource "aws_iam_role_policy" "pods" {
  for_each = local.pod_policies

  name   = each.key
  role   = aws_iam_role.pods[each.key].id
  policy = jsonencode(each.value)
}

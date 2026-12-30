# The roles the EKS run's pods act as through EKS Pod Identity (PT-155), made here because
# CI can't make roles. Each run's module only associates them with its ServiceAccounts. One
# role serves every run, so a policy reaches no further than the session tags Pod Identity
# puts on each session allow: the cluster (eks-cluster-name), the namespace and the
# ServiceAccount. A run's pods reach only that run's bucket and secrets.
locals {
  pod_roles = {
    ebs-csi       = "The EKS run's EBS CSI controller: volumes for PersistentVolumeClaims"
    secret-store  = "The EKS run's ClusterSecretStores: each store reads only its own secrets"
    secret-broker = "The EKS run's External Secrets controller: only becomes secret-store, for one store at a time"
    backups       = "The EKS run's databases and restore drills: the run's backup bucket"
    lbc           = "The EKS run's AWS Load Balancer Controller: the front door's NLB"
  }

  # The backup bucket a session may use: the one named after its own cluster, which the
  # module names <account_id>-<cluster>-backups (platform-<run_id> is the cluster).
  backup_bucket = "arn:aws:s3:::${var.account_id}-$${aws:PrincipalTag/eks-cluster-name}-backups"

  # External Secrets can't act as a store's own ServiceAccount under Pod Identity (its
  # serviceAccountRef is IRSA's; run pt157-1, PT-157). So its controller acts as
  # secret-broker, and each ClusterSecretStore has it become secret-store with a session tag
  # naming the store's reader (`role` and `sessionTags` in the store). Pod Identity's own tags
  # are transitive: the chained session still carries the controller's cluster, namespace
  # and ServiceAccount, which no store can change.
  secret_store_arn = "arn:aws:iam::${var.account_id}:role/platform-eks-secret-store"
  broker_arn       = "arn:aws:iam::${var.account_id}:role/platform-eks-secret-broker"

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
            # and the run's cluster: the store's session tag, and the cluster Pod Identity
            # tagged the controller's session with. Only External Secrets' controller chains.
            "aws:ResourceTag/secret-store"                = "$${aws:PrincipalTag/secret-store}"
            "aws:ResourceTag/eks-cluster-name"            = "$${aws:PrincipalTag/eks-cluster-name}"
            "aws:PrincipalTag/kubernetes-namespace"       = "external-secrets"
            "aws:PrincipalTag/kubernetes-service-account" = "external-secrets"
          }
        }
      }]
    }
    secret-broker = {
      Version = "2012-10-17"
      Statement = [{
        # Become secret-store, naming one store and nothing else; nothing else at all.
        # The keys a chained session carries: the store it names, and Pod Identity's
        # own, which are transitive, so they count as the request's (EKS run
        # 48452826781 was refused sts:TagSession with secret-store alone) and can't be
        # given new values: the cluster, namespace and ServiceAccount stay the controller's.
        Sid      = "BecomeSecretStoreForOneStore"
        Effect   = "Allow"
        Action   = ["sts:AssumeRole", "sts:TagSession"]
        Resource = local.secret_store_arn
        Condition = {
          Null                        = { "aws:RequestTag/secret-store" = "false" }
          "ForAllValues:StringEquals" = { "aws:TagKeys" = ["secret-store", "eks-cluster-arn", "eks-cluster-name", "kubernetes-namespace", "kubernetes-service-account", "kubernetes-pod-name", "kubernetes-pod-uid"] }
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

# secret-store is only ever the broker's next role (above), never a pod's own. By the
# broker's ARN as a condition: a role principal must exist when the trust is written.
data "aws_iam_policy_document" "secret_store" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.account_id}:root"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [local.broker_arn]
    }
  }
}

resource "aws_iam_role" "pods" {
  for_each = local.pod_roles

  name                 = "platform-eks-${each.key}"
  description          = each.value
  assume_role_policy   = each.key == "secret-store" ? data.aws_iam_policy_document.secret_store.json : data.aws_iam_policy_document.pods.json
  permissions_boundary = aws_iam_policy.boundary.arn # ci-apply.tf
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

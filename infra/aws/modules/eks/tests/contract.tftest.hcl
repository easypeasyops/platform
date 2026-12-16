# What the module hands to install and whom it lets reach what, offline (PT-155, as
# modules/gke's PT-138 tests): mocked providers, so a missing output or a secret tagged for
# the wrong store fails the PR in seconds rather than on a run. The outputs are the cluster
# contract's (DESIGN.md, "What create hands to install"), read by name by cluster.sh install
# (CLUSTER_OUTPUTS). Who reaches what is the pods' roles' conditions in the foundation
# (tests/pod-identity.tftest.hcl there) applied to the tags and associations made here.

mock_provider "aws" {
  source = "./tests/mocks"
}

mock_provider "random" {}

variables {
  account_id           = "123456789012"
  region               = "us-east-2"
  run_id               = "weekly-1"
  cluster_role_arn     = "arn:aws:iam::123456789012:role/platform-eks-cluster"
  node_role_arn        = "arn:aws:iam::123456789012:role/platform-eks-nodes"
  admin_principal_arns = ["arn:aws:iam::123456789012:role/platform-ci"]
  pod_role_arns = {
    ebs-csi       = "arn:aws:iam::123456789012:role/platform-eks-ebs-csi"
    secret-store  = "arn:aws:iam::123456789012:role/platform-eks-secret-store"
    secret-broker = "arn:aws:iam::123456789012:role/platform-eks-secret-broker"
    backups       = "arn:aws:iam::123456789012:role/platform-eks-backups"
    lbc           = "arn:aws:iam::123456789012:role/platform-eks-lbc"
  }
  backup_principals = [
    { namespace = "shortly-staging", service_account = "shortly-db" },
    { namespace = "restore-drill", service_account = "drill-shortly-staging" },
  ]
  secret_stores = {
    platform-reader = ["grafana-admin", "slack-bot-token"]
    shortly-reader  = ["shortly-api-key"]
  }
  generated_secrets = { grafana-admin = ["admin-user", "admin-password"] }
}

run "outputs" {
  assert {
    # ca_certificate is null under the mock (tests/mocks): only its presence is checked.
    condition = (
      toset(keys(output.kube_context)) == toset(["name", "endpoint", "ca_certificate", "get_credentials"])
      && output.kube_context.name == "arn:aws:eks:us-east-2:123456789012:cluster/platform-weekly-1"
      && output.kube_context.endpoint == "https://0123456789ABCDEF0123456789ABCDEF.gr7.us-east-2.eks.amazonaws.com"
      && output.kube_context.get_credentials == "aws eks update-kubeconfig --name platform-weekly-1 --region us-east-2"
    )
    error_message = "kube_context: the run evals get_credentials, which names the context the cluster's ARN, install's CONTEXT."
  }
  assert {
    condition     = output.api_server == { cidrs = ["10.244.0.0/16"], port = 443 }
    error_message = "api_server: the control plane's interfaces are in the VPC, on 443."
  }
  assert {
    condition     = output.pod_range == "10.244.0.0/16" && aws_vpc.this.cidr_block == output.pod_range
    error_message = "pod_range: kind's pod range, the VPC's, which apps trust as their proxy."
  }
  assert {
    condition     = output.bucket == { url = "s3://123456789012-platform-weekly-1-backups", endpoint = null, credentials = "inheritFromIAMRole" }
    error_message = "bucket: named <account>-<cluster>-backups, as the foundation's backups role matches."
  }
  assert {
    condition     = output.secret_store == { aws = { service = "SecretsManager", region = "us-east-2", role = "arn:aws:iam::123456789012:role/platform-eks-secret-store" } }
    error_message = "secret_store: the aws provider block, whole: Secrets Manager in the run's region."
  }
  assert {
    condition     = output.gateway_service.type == "LoadBalancer" && output.gateway_service.annotations["service.beta.kubernetes.io/aws-load-balancer-scheme"] == "internet-facing"
    error_message = "gateway_service: a LoadBalancer the controller serves with an internet-facing NLB."
  }
  assert {
    condition     = output.gateway_service.annotations["service.beta.kubernetes.io/aws-load-balancer-additional-resource-tags"] == "run-id=weekly-1"
    error_message = "gateway_service: what the controller makes for the front door carries the run's run-id, for the teardown and the reaper."
  }
  assert {
    condition     = output.load_balancer_controller.clusterName == "platform-weekly-1" && output.load_balancer_controller.region == "us-east-2" && output.load_balancer_controller.vpcId == aws_vpc.this.id
    error_message = "load_balancer_controller: the chart's clusterName, region and vpcId for this run."
  }
  assert {
    condition     = aws_eks_pod_identity_association.lbc.namespace == "kube-system" && aws_eks_pod_identity_association.lbc.service_account == "aws-load-balancer-controller" && aws_eks_pod_identity_association.lbc.role_arn == "arn:aws:iam::123456789012:role/platform-eks-lbc"
    error_message = "The controller's ServiceAccount acts as the foundation's lbc role."
  }
  assert {
    condition     = length(output.cluster_components) == 0
    error_message = "cluster_components: EKS has no metrics-server of its own; the platform's stays on."
  }
  assert {
    condition = output.identities == {
      pool = null
      secret_stores = {
        platform-reader = "arn:aws:iam::123456789012:role/platform-eks-secret-store"
        shortly-reader  = "arn:aws:iam::123456789012:role/platform-eks-secret-store"
      }
      backups = ["restore-drill/drill-shortly-staging", "shortly-staging/shortly-db"]
    }
    error_message = "identities: each store's and each backup ServiceAccount's role."
  }
}

run "cluster" {
  assert {
    condition     = aws_eks_cluster.this.version == "1.37" && aws_eks_cluster.this.upgrade_policy[0].support_type == "STANDARD"
    error_message = "Kubernetes 1.37 (GKE's minor), never billed for extended support."
  }
  assert {
    condition     = aws_eks_cluster.this.access_config[0].authentication_mode == "API" && !aws_eks_cluster.this.access_config[0].bootstrap_cluster_creator_admin_permissions
    error_message = "Access entries only, and admin only by name."
  }
  assert {
    condition     = jsondecode(aws_eks_addon.before_nodes["vpc-cni"].configuration_values).enableNetworkPolicy == "true"
    error_message = "NetworkPolicy is ignored unless the VPC CNI's agent is on."
  }
  assert {
    condition     = aws_eks_node_group.this.capacity_type == "ON_DEMAND" && aws_eks_node_group.this.scaling_config[0].desired_size == 2 && length(aws_eks_node_group.this.subnet_ids) == 1
    error_message = "Two on-demand nodes, in one zone."
  }
  assert {
    condition     = jsondecode(aws_eks_addon.ebs_csi.configuration_values) == { defaultStorageClass = { enabled = true }, controller = { extraVolumeTags = { run-id = "weekly-1" } }, node = { metadataSources = "kubernetes" } }
    error_message = "EBS CSI makes the default class, tags every volume with the run, and reads the node's zone from Kubernetes, not the metadata service."
  }
  assert {
    condition     = aws_launch_template.node.metadata_options[0].http_tokens == "required" && aws_launch_template.node.metadata_options[0].http_put_response_hop_limit == 1
    error_message = "IMDSv2 with hop limit 1: only Pod Identity hands a pod AWS credentials, never the node's role (PT-199)."
  }
}

run "secrets_reach_their_own_store_only" {
  # The secret-store role reads a secret only if its secret-store tag is the session's
  # ServiceAccount and its eks-cluster-name tag the session's cluster.
  assert {
    condition = alltrue([
      for secret, store in { grafana-admin = "platform-reader", slack-bot-token = "platform-reader", shortly-api-key = "shortly-reader" } :
      aws_secretsmanager_secret.this[secret].tags == tomap({ secret-store = store, eks-cluster-name = "platform-weekly-1" })
    ])
    error_message = "Each secret is tagged with its own store and the run's cluster, nothing else."
  }
  assert {
    condition     = toset(keys(aws_secretsmanager_secret.this)) == toset(["grafana-admin", "slack-bot-token", "shortly-api-key"])
    error_message = "One secret per secret a store lists, named by its remote key."
  }
  assert {
    condition     = alltrue([for s in aws_secretsmanager_secret.this : s.recovery_window_in_days == 0])
    error_message = "A destroyed secret goes at once, so the next run can make the same name."
  }
  assert {
    condition = (
      aws_eks_pod_identity_association.secret_broker.namespace == "external-secrets"
      && aws_eks_pod_identity_association.secret_broker.service_account == "external-secrets"
      && aws_eks_pod_identity_association.secret_broker.role_arn == var.pod_role_arns["secret-broker"]
    )
    error_message = "External Secrets' controller acts as the broker, which becomes secret-store for one store at a time."
  }
}

run "backups_reach_their_own_bucket" {
  assert {
    condition = alltrue([
      for k, a in aws_eks_pod_identity_association.backups :
      "${a.namespace}/${a.service_account}" == k && a.role_arn == var.pod_role_arns["backups"]
    ]) && length(aws_eks_pod_identity_association.backups) == 2
    error_message = "Each backup ServiceAccount, and only those, act as the backups role."
  }
}

run "generated_secrets" {
  assert {
    condition     = keys(aws_secretsmanager_secret_version.generated) == ["grafana-admin"]
    error_message = "Only the secrets in generated_secrets get a version."
  }
  assert {
    condition     = toset(keys(local.generated)) == toset(["grafana-admin/admin-user", "grafana-admin/admin-password"])
    error_message = "One random value per property of a generated secret."
  }
  # PT-141: the value goes through the write-only attribute, so nothing of it is in state.
  assert {
    condition     = aws_secretsmanager_secret_version.generated["grafana-admin"].secret_string == null && aws_secretsmanager_secret_version.generated["grafana-admin"].secret_string_wo_version == 1
    error_message = "A generated version keeps no value in state (secret_string_wo), and is written once."
  }
}

locals {
  name = "platform-${var.run_id}"

  # Pinned EKS add-ons. Those the node needs to become Ready go before it; the rest need a
  # node to schedule on.
  addons_before_nodes = {
    # NetworkPolicy is ignored unless the VPC CNI's policy agent is on (cluster contract,
    # NetworkPolicy is enforced).
    vpc-cni                = jsonencode({ enableNetworkPolicy = "true" })
    kube-proxy             = null
    eks-pod-identity-agent = null
  }
}

# The control plane, its network interfaces in both private subnets. Its public endpoint is
# checked only by access entries once reached: EKS has no IAM-checked DNS endpoint like
# GKE's (DESIGN.md, Cluster contract, "A gap EKS doesn't close").
resource "aws_eks_cluster" "this" {
  name     = local.name
  role_arn = var.cluster_role_arn
  version  = var.kubernetes_version

  vpc_config {
    subnet_ids              = aws_subnet.private[*].id
    endpoint_public_access  = true
    endpoint_private_access = true # the node reaches it inside the VPC
  }

  kubernetes_network_config {
    service_ipv4_cidr = "10.96.0.0/20" # as GKE's services range
  }

  # Access entries only, no aws-auth ConfigMap; whoever applies gets no implicit admin.
  access_config {
    authentication_mode                         = "API"
    bootstrap_cluster_creator_admin_permissions = false
  }

  # Every add-on is a pinned managed one below, not EKS's unmanaged defaults.
  bootstrap_self_managed_addons = false

  # Standard support only: a version in extended support costs six times as much.
  upgrade_policy {
    support_type = "STANDARD"
  }
}

resource "aws_eks_access_entry" "admin" {
  for_each = toset(var.admin_principal_arns)

  cluster_name  = aws_eks_cluster.this.name
  principal_arn = each.value
}

resource "aws_eks_access_policy_association" "admin" {
  for_each = aws_eks_access_entry.admin

  cluster_name  = aws_eks_cluster.this.name
  principal_arn = each.value.principal_arn
  policy_arn    = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"

  access_scope {
    type = "cluster"
  }
}

resource "aws_eks_addon" "before_nodes" {
  for_each = local.addons_before_nodes

  cluster_name                = aws_eks_cluster.this.name
  addon_name                  = each.key
  addon_version               = var.addon_versions[each.key]
  configuration_values        = each.value
  resolve_conflicts_on_create = "OVERWRITE"
}

# The node's disk and the tags EC2 puts on the instance and its volume: an instance a
# node group launches carries no tags of the provider's own.
resource "aws_launch_template" "node" {
  name = local.name

  block_device_mappings {
    device_name = "/dev/xvda"

    ebs {
      volume_size           = 50
      volume_type           = "gp3"
      encrypted             = true
      delete_on_termination = true
    }
  }

  metadata_options {
    # Hop limit 1: the metadata service answers the node and hostNetwork pods only, so a pod
    # gets AWS credentials through Pod Identity or not at all, never as the node (PT-199).
    # The EBS CSI node reads its zone from the Kubernetes node instead (metadataSources).
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  dynamic "tag_specifications" {
    for_each = ["instance", "volume"]

    content {
      resource_type = tag_specifications.value
      tags          = { Name = local.name, run-id = var.run_id }
    }
  }
}

# Two on-demand nodes in one zone, one architecture (cluster contract, nodes): the node drill
# (PT-301) drains one.
resource "aws_eks_node_group" "this" {
  cluster_name    = aws_eks_cluster.this.name
  node_group_name = "main"
  node_role_arn   = var.node_role_arn
  subnet_ids      = [aws_subnet.private[0].id]
  ami_type        = "AL2023_x86_64_STANDARD"
  capacity_type   = "ON_DEMAND"
  instance_types  = [var.instance_type]

  launch_template {
    id      = aws_launch_template.node.id
    version = aws_launch_template.node.latest_version
  }

  scaling_config {
    desired_size = 2 # one is drained by the node drill (PT-301); the other holds it all
    min_size     = 2
    max_size     = 2
  }

  # Without the CNI the node never becomes Ready; without NAT it can't pull images.
  depends_on = [aws_eks_addon.before_nodes, aws_route_table_association.private]
}

# EBS CSI as the default StorageClass's driver: gp3, WaitForFirstConsumer (the add-on's
# ebs-csi-default-sc), each volume tagged with the run (cluster contract, default
# StorageClass), acting as the foundation's ebs-csi role.
resource "aws_eks_addon" "ebs_csi" {
  cluster_name  = aws_eks_cluster.this.name
  addon_name    = "aws-ebs-csi-driver"
  addon_version = var.addon_versions["aws-ebs-csi-driver"]
  configuration_values = jsonencode({
    defaultStorageClass = { enabled = true }
    controller          = { extraVolumeTags = { run-id = var.run_id } }
    node                = { metadataSources = "kubernetes" } # no IMDS: hop limit 1
  })
  resolve_conflicts_on_create = "OVERWRITE"

  pod_identity_association {
    role_arn        = var.pod_role_arns["ebs-csi"]
    service_account = "ebs-csi-controller-sa"
  }

  depends_on = [aws_eks_node_group.this]
}

resource "aws_eks_addon" "coredns" {
  cluster_name                = aws_eks_cluster.this.name
  addon_name                  = "coredns"
  addon_version               = var.addon_versions.coredns
  resolve_conflicts_on_create = "OVERWRITE"

  depends_on = [aws_eks_node_group.this]
}

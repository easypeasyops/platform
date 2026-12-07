variable "account_id" {
  description = "The account the run builds in (the foundation's account_id): it names the backup bucket."
  type        = string
}

variable "region" {
  description = "The region of everything the run makes (the foundation's region)."
  type        = string
}

variable "run_id" {
  description = "Names everything the run makes, and the provider's default tag run-id carries it, so the reaper finds what a failed run left."
  type        = string

  validation {
    # The cluster is platform-<run_id>, and the bucket <account_id>-platform-<run_id>-backups,
    # at most 63 characters: 12 + 10 + 31 + 8.
    condition     = can(regex("^[a-z][a-z0-9-]{0,29}[a-z0-9]$", var.run_id))
    error_message = "A run ID is 2 to 31 lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "cluster_role_arn" {
  description = "The control plane's role (the foundation's eks_cluster_role_arn)."
  type        = string
}

variable "node_role_arn" {
  description = "The nodes' role (the foundation's eks_node_role_arn)."
  type        = string
}

variable "pod_role_arns" {
  description = "The pods' roles by use (the foundation's eks_pod_role_arns): ebs-csi, secret-store, backups."
  type        = map(string)
}

variable "admin_principal_arns" {
  description = "IAM roles given cluster admin through access entries: CI's role, and whoever applies from the laptop. No aws-auth ConfigMap."
  type        = list(string)
}

variable "kubernetes_version" {
  description = "The cluster contract's Kubernetes minor, the same as GKE's floor (min_master_version there)."
  type        = string
  default     = "1.37"
}

variable "instance_type" {
  description = "The one on-demand node's type. 4 vCPU and 16 GB, as GKE's e2-standard-4 (DESIGN.md, The GKE run). On-demand: the account's plan denies Spot (DESIGN.md, The AWS foundation)."
  type        = string
  default     = "m6a.xlarge"
}

variable "pod_range" {
  description = "The VPC's range, which the VPC CNI gives the pods their addresses from: kind's 10.244.0.0/16, which an app's values trust as its proxy (cluster contract, nodes)."
  type        = string
  default     = "10.244.0.0/16"
}

variable "addon_versions" {
  description = "The EKS add-ons, pinned: for Kubernetes 1.37 in us-east-2 on 2026-12-06 (aws eks describe-addon-versions)."
  type        = map(string)
  default = {
    vpc-cni                = "v1.23.3-eksbuild.2"
    kube-proxy             = "v1.37.0-eksbuild.39"
    eks-pod-identity-agent = "v1.5.0-eksbuild.3"
    coredns                = "v1.14.7-eksbuild.35"
    aws-ebs-csi-driver     = "v1.69.0-eksbuild.1"
  }
}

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
  description = "The pods' roles by use (the foundation's eks_pod_role_arns): ebs-csi, secret-store, secret-broker, backups, lbc."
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
  description = "Each of the two on-demand nodes' type. 4 vCPU and 16 GB, as GKE's e2-standard-4, so one holds everything while the node drill drains the other (DESIGN.md, The GKE run). On-demand: the account's plan denies Spot (DESIGN.md, The AWS foundation)."
  type        = string
  default     = "m6a.xlarge"
}

variable "pod_range" {
  description = "The VPC's range, which the VPC CNI gives the pods their addresses from: kind's 10.244.0.0/16, which an app's values trust as its proxy (cluster contract, nodes)."
  type        = string
  default     = "10.244.0.0/16"
}

variable "addon_versions" {
  description = "The EKS add-ons, pinned: for Kubernetes 1.37 in the project's region on 2026-12-06 (aws eks describe-addon-versions)."
  type        = map(string)
  default = {
    vpc-cni                = "v1.23.3-eksbuild.2"
    kube-proxy             = "v1.37.0-eksbuild.39"
    eks-pod-identity-agent = "v1.5.0-eksbuild.3"
    coredns                = "v1.14.7-eksbuild.35"
    aws-ebs-csi-driver     = "v1.69.0-eksbuild.1"
  }
}

variable "backup_principals" {
  description = "Who reads and writes the backup bucket: Kubernetes ServiceAccounts by namespace and name (a database's is its Cluster's name; a restore drill's copy is drill-<namespace> in restore-drill)."
  type = list(object({
    namespace       = string
    service_account = optional(string)
  }))
  default = []

  # GKE can grant a whole namespace; a Pod Identity association names one ServiceAccount.
  validation {
    condition     = alltrue([for p in var.backup_principals : p.service_account != null])
    error_message = "On EKS a backup principal names its ServiceAccount: Pod Identity associates one ServiceAccount, not a namespace."
  }
}

variable "secret_stores" {
  description = "Each ClusterSecretStore's Kubernetes ServiceAccount (in namespace secret-store) and the Secrets Manager secrets it may read: a store reaches only its own (cluster contract, secret backend)."
  type        = map(list(string))
  default     = {}

  # A secret is tagged with one store (access.tf's store_secrets): listed by two, merge()
  # would keep one silently and the other store's ExternalSecrets wait on a 403 (PT-145).
  validation {
    condition     = length(flatten(values(var.secret_stores))) == length(distinct(flatten(values(var.secret_stores))))
    error_message = "A secret is listed by more than one store: ${join(", ", [for s in distinct(flatten(values(var.secret_stores))) : s if length([for sa, secrets in var.secret_stores : sa if contains(secrets, s)]) > 1])}. A store reaches only its own secrets."
  }
}

variable "generated_secrets" {
  description = "Secrets of secret_stores whose values the run makes: secret name to the properties of its JSON value, each 24 random characters (as kind's generators). A secret not here stays empty, and an ExternalSecret reading it waits."
  type        = map(list(string))
  default     = {}

  validation {
    condition     = alltrue([for id, props in var.generated_secrets : length(props) > 0])
    error_message = "A generated secret names at least one property."
  }
}

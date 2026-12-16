variable "project_id" {
  description = "The project the run builds in (the foundation's project_id)."
  type        = string
}

variable "project_number" {
  description = "That project's number, which workload identity principals name (the foundation's project_number)."
  type        = string
}

variable "region" {
  description = "The region of the run's subnet, NAT and bucket (the foundation's region)."
  type        = string
}

variable "zone" {
  description = "The zone of the zonal cluster and of the node pool's two nodes, in region."
  type        = string
}

variable "regional_control_plane" {
  description = "A trial: a regional control plane (three replicas across region, reachable while GKE resizes it) instead of the zonal one, whose resize stalls the install for 5 to 9 minutes. The two nodes stay in zone. Its fee is outside GKE's free tier."
  type        = bool
  default     = false
}

variable "run_id" {
  description = "Names and labels everything the run makes (label run-id), so the reaper (PT-120) finds what a failed run left."
  type        = string

  validation {
    # The cluster's name is platform-<run_id>, at most 40 characters; a label value allows these.
    condition     = can(regex("^[a-z][a-z0-9-]{0,29}[a-z0-9]$", var.run_id))
    error_message = "A run ID is 2 to 31 lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "node_service_account" {
  description = "The account the nodes run as (the foundation's gke_node_service_account)."
  type        = string
}

variable "machine_type" {
  description = "Each of the two Spot nodes' type. e2-standard-4 (4 vCPU, 16 GB): the platform's ~5.3 GiB and 905m budgets (plus the clouds' second replicas, ~0.4 GiB and ~115m: PT-302), the apps and GKE's own pods, all on one while the node drill drains the other (DESIGN.md, The GKE run)."
  type        = string
  default     = "e2-standard-4"
}

variable "min_master_version" {
  description = "The cluster contract's Kubernetes floor: create fails if the release channel has nothing at or above it."
  type        = string
  default     = "1.37"
}

variable "pod_range" {
  description = "The pods' secondary range: kind's 10.244.0.0/16, which an app's values trust as its proxy (cluster contract, nodes)."
  type        = string
  default     = "10.244.0.0/16"
}

variable "backup_principals" {
  description = "Who reads and writes the backup bucket: Kubernetes service accounts by namespace and name (a database's is its Cluster's name), or a whole namespace when service_account is null (restore-drill, whose scratch Clusters are named per drill)."
  type = list(object({
    namespace       = string
    service_account = optional(string)
  }))
  default = []
}

variable "secret_stores" {
  description = "Each ClusterSecretStore's Kubernetes service account (in namespace secret-store) and the Secret Manager secrets it may read: a store reaches only its own (cluster contract, secret backend)."
  type        = map(list(string))
  default     = {}

  # A secret is made once and granted to one store (access.tf's store_secrets): listed by
  # two, merge() would keep one silently and the other store's ExternalSecrets wait on a
  # 403 (PT-145). A secret two stores must read is a design question, not a merge.
  validation {
    condition     = length(flatten(values(var.secret_stores))) == length(distinct(flatten(values(var.secret_stores))))
    error_message = "A secret is listed by more than one store: ${join(", ", [for s in distinct(flatten(values(var.secret_stores))) : s if length([for sa, secrets in var.secret_stores : sa if contains(secrets, s)]) > 1])}. A store reaches only its own secrets."
  }
}

variable "generated_secrets" {
  description = "Secrets of secret_stores whose values the run makes: secret ID to the properties of its JSON value, each 24 random characters (as kind's generators). A secret not here stays empty, and an ExternalSecret reading it waits."
  type        = map(list(string))
  default     = {}

  validation {
    condition     = alltrue([for id, props in var.generated_secrets : length(props) > 0])
    error_message = "A generated secret names at least one property."
  }
}

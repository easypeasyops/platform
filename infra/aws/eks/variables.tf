variable "state_bucket" {
  description = "The foundation's state bucket (<account_id>-tfstate), where this reads its outputs."
  type        = string
}

variable "region" {
  description = "The foundation's region, where its state is: platform.yaml's aws.region (TF_VAR_region, from scripts/cloud-run.sh eks env)."
  type        = string
}

variable "run_id" {
  description = "The run's ID: names everything it makes and tags it run-id (modules/eks)."
  type        = string
}

variable "backup_principals" {
  description = "Who uses the backup bucket (modules/eks): each app database the run deploys (namespace <app>-<env>, ServiceAccount its Cluster's name), and each one's restore-drill copy (drill-<namespace> in restore-drill). Pod Identity names ServiceAccounts, not a namespace as GKE's root does."
  type = list(object({
    namespace       = string
    service_account = optional(string)
  }))
  default = [
    { namespace = "dbcanary-ops", service_account = "dbcanary-db" },
    { namespace = "shortly-staging", service_account = "shortly-db" },
    { namespace = "restore-drill", service_account = "drill-dbcanary-ops" },
    { namespace = "restore-drill", service_account = "drill-shortly-staging" },
  ]
}

variable "secret_stores" {
  description = "Each ClusterSecretStore's ServiceAccount and the secrets it reads (modules/eks): the `platform` store's, by its remote keys in deploy/secrets/."
  type        = map(list(string))
  default = {
    store-reader = ["grafana-admin"]
  }
}

variable "generated_secrets" {
  description = "The secrets whose values the run makes (modules/eks), as deploy/secrets/generated.yaml does on kind: Grafana's admin password."
  type        = map(list(string))
  default = {
    grafana-admin = ["admin-password"]
  }
}

# Exactly what a create step hands to install (DESIGN.md, Cluster contract, "What create
# hands to install"): one output per item, named as there.

output "kube_context" {
  description = "The API endpoint and credentials: get_credentials writes the context `name`, which install takes as CONTEXT."
  value = {
    name            = "gke_${var.project_id}_${local.location}_${google_container_cluster.this.name}"
    endpoint        = "https://${one(google_container_cluster.this.control_plane_endpoints_config[0].dns_endpoint_config[*].endpoint)}" # the DNS endpoint (PT-142)
    ca_certificate  = one(google_container_cluster.this.master_auth[*].cluster_ca_certificate)                                          # one(): a mock has no master_auth (tests/)
    get_credentials = "gcloud container clusters get-credentials ${google_container_cluster.this.name} --location ${local.location} --project ${var.project_id} --dns-endpoint"
  }
}

output "api_server" {
  description = "The API server as the policy engine sees it, for networkPolicy.apiServerTo and apiServerPort: the control plane's private endpoint on 443. To be confirmed on the first run (cluster contract, network policy)."
  value = {
    cidrs = ["${google_container_cluster.this.private_cluster_config[0].private_endpoint}/32"]
    port  = 443
  }
}

output "pod_range" {
  description = "The pods' range, which an app may trust as its proxy."
  value       = var.pod_range
}

output "bucket" {
  description = "The backup bucket: its URL, endpoint (none for GCS) and credential mode (the service chart's database.cluster.backup)."
  value = {
    url         = "gs://${google_storage_bucket.backups.name}"
    endpoint    = null
    credentials = "workloadIdentity"
  }
}

output "identities" {
  description = "The workload identity pool, and the principal each ClusterSecretStore's service account and the backups act as: already bound here, nothing to annotate."
  value = {
    pool          = local.pool
    secret_stores = local.store_members
    backups       = local.backup_members
  }
}

output "secret_store" {
  description = "The secret backend External Secrets' stores use, as External Secrets' provider block keyed by its name: Secret Manager in this project, through workload identity on this cluster. The platform root adds each store's service account."
  value = {
    gcpsm = {
      projectID = var.project_id
      auth = {
        workloadIdentity = {
          clusterLocation  = local.location
          clusterName      = google_container_cluster.this.name
          clusterProjectID = var.project_id
        }
      }
    }
  }
}

output "gateway_service" {
  description = "The front door's Service: a LoadBalancer on a Google Cloud load balancer, no annotations."
  value = {
    type        = "LoadBalancer"
    annotations = {}
  }
}

output "load_balancer_controller" {
  description = "None: GKE's load balancers need no controller of the platform's."
  value       = null
}

output "cluster_components" {
  description = "Components the cluster already has, which the platform must not install."
  value       = ["metrics-server"]
}

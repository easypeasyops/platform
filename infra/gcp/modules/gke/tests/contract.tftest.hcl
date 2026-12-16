# What the module hands to install and whom it grants what, offline (PT-138): mocked
# providers, so an output install reads or a wrong grant fails the PR in seconds rather
# than on the weekly GKE run. The outputs are the cluster contract's (DESIGN.md, "What
# create hands to install"), read by name: cluster.sh install (CLUSTER_OUTPUTS) hands
# them to the platform root as cluster.<output>, and gke-e2e.yml reads kube_context and
# secret_store with jq.

mock_provider "google" {
  source = "./tests/mocks"
}

mock_provider "random" {}

variables {
  project_id           = "pt-test"
  project_number       = "123456789012"
  region               = "us-west1"
  zone                 = "us-west1-a"
  run_id               = "weekly-1"
  node_service_account = "gke-nodes@pt-test.iam.gserviceaccount.com"
  backup_principals = [
    { namespace = "shortly-staging", service_account = "shortly-db" },
    { namespace = "restore-drill" },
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
      && output.kube_context.name == "gke_pt-test_us-west1-a_platform-weekly-1"
      && output.kube_context.endpoint == "https://gke-0123456789abcdef-pt-test.us-west1-a.gke.goog"
      && output.kube_context.get_credentials == "gcloud container clusters get-credentials platform-weekly-1 --location us-west1-a --project pt-test --dns-endpoint"
    )
    error_message = "kube_context: gke-e2e.yml evals get_credentials and takes name as install's CONTEXT."
  }
  # PT-142: outside the VPC, the control plane is reachable only through IAM's DNS endpoint.
  assert {
    condition = (
      google_container_cluster.this.private_cluster_config[0].enable_private_endpoint
      && google_container_cluster.this.control_plane_endpoints_config[0].dns_endpoint_config[0].allow_external_traffic
      && length(google_container_cluster.this.master_authorized_networks_config) == 1
      && !google_container_cluster.this.master_authorized_networks_config[0].gcp_public_cidrs_access_enabled
      && length(google_container_cluster.this.master_authorized_networks_config[0].cidr_blocks) == 0
    )
    error_message = "The control plane has no public IP endpoint and takes outside traffic through its DNS endpoint only."
  }
  assert {
    condition     = output.api_server == { cidrs = ["172.16.0.2/32"], port = 443 }
    error_message = "api_server: every app's networkPolicy.apiServerTo (cidrs) and apiServerPort (port)."
  }
  assert {
    condition     = output.pod_range == "10.244.0.0/16"
    error_message = "pod_range: kind's pod range, which apps trust as their proxy."
  }
  assert {
    condition     = output.bucket == { url = "gs://pt-test-backups-weekly-1", endpoint = null, credentials = "workloadIdentity" }
    error_message = "bucket: every app's database.cluster.backup (url, endpoint, credentials)."
  }
  assert {
    condition     = output.secret_store == { gcpsm = { projectID = "pt-test", auth = { workloadIdentity = { clusterLocation = "us-west1-a", clusterName = "platform-weekly-1", clusterProjectID = "pt-test" } } } }
    error_message = "secret_store: the gcpsm provider block, whole: the platform root's secret-store child patches it into each store."
  }
  assert {
    condition     = output.gateway_service == { type = "LoadBalancer", annotations = {} }
    error_message = "gateway_service: a LoadBalancer with no annotations."
  }
  assert {
    condition     = output.cluster_components == ["metrics-server"]
    error_message = "cluster_components: GKE serves the resource metrics API itself."
  }
  assert {
    condition = output.identities == {
      pool = "pt-test.svc.id.goog"
      secret_stores = {
        platform-reader = "principal://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/pt-test.svc.id.goog/subject/ns/secret-store/sa/platform-reader"
        shortly-reader  = "principal://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/pt-test.svc.id.goog/subject/ns/secret-store/sa/shortly-reader"
      }
      backups = [
        "principal://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/pt-test.svc.id.goog/subject/ns/shortly-staging/sa/shortly-db",
        "principalSet://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/pt-test.svc.id.goog/namespace/restore-drill",
      ]
    }
    error_message = "identities: a named service account is a principal://, a whole namespace a principalSet://."
  }
}

run "backup_grants" {
  # Each backup principal gets both roles Barman Cloud needs on the run's bucket, no one else.
  assert {
    condition     = toset(keys(google_storage_bucket_iam_member.backups)) == toset(output.identities.backups)
    error_message = "objectUser goes to exactly the backup principals."
  }
  assert {
    condition     = toset(keys(google_storage_bucket_iam_member.backups_bucket)) == toset(output.identities.backups)
    error_message = "legacyBucketReader (storage.buckets.get) goes to exactly the backup principals."
  }
  assert {
    condition = alltrue(concat(
      [for m in google_storage_bucket_iam_member.backups : m.role == "roles/storage.objectUser" && m.bucket == "pt-test-backups-weekly-1"],
      [for m in google_storage_bucket_iam_member.backups_bucket : m.role == "roles/storage.legacyBucketReader" && m.bucket == "pt-test-backups-weekly-1"],
    ))
    error_message = "The backup grants are on the run's bucket, with their own roles."
  }
}

run "secret_grants" {
  # Each secret is made once and readable by the one store that lists it: a store reaches
  # only its own (cluster contract, secret backend).
  assert {
    condition     = toset(keys(google_secret_manager_secret.this)) == toset(["grafana-admin", "slack-bot-token", "shortly-api-key"])
    error_message = "One Secret Manager secret per secret a store lists."
  }
  assert {
    condition     = toset(keys(google_secret_manager_secret_iam_member.store)) == toset(keys(google_secret_manager_secret.this))
    error_message = "Every secret has its one accessor grant."
  }
  assert {
    condition = alltrue([
      for secret, store in { grafana-admin = "platform-reader", slack-bot-token = "platform-reader", shortly-api-key = "shortly-reader" } :
      google_secret_manager_secret_iam_member.store[secret].member == output.identities.secret_stores[store]
      && google_secret_manager_secret_iam_member.store[secret].secret_id == google_secret_manager_secret.this[secret].id
      && google_secret_manager_secret_iam_member.store[secret].role == "roles/secretmanager.secretAccessor"
    ])
    error_message = "A secret is readable by its own store's service account only."
  }
}

run "generated_secrets" {
  # Only the generated secret gets a version: its JSON has each property, 24 characters.
  assert {
    condition     = keys(google_secret_manager_secret_version.generated) == ["grafana-admin"]
    error_message = "Only the secrets in generated_secrets get a version."
  }
  assert {
    condition     = google_secret_manager_secret_version.generated["grafana-admin"].secret == google_secret_manager_secret.this["grafana-admin"].id
    error_message = "A generated version belongs to its own secret."
  }
  assert {
    condition     = toset(keys(local.generated)) == toset(["grafana-admin/admin-user", "grafana-admin/admin-password"])
    error_message = "One random value per property of a generated secret."
  }
  # PT-141: the value goes through the write-only attribute, so nothing of it is in state.
  assert {
    condition     = google_secret_manager_secret_version.generated["grafana-admin"].secret_data == null
    error_message = "A generated version keeps no value in state: secret_data_wo, not secret_data."
  }
  assert {
    condition     = google_secret_manager_secret_version.generated["grafana-admin"].secret_data_wo_version == "1"
    error_message = "A generated version is written once."
  }
}

# The trial: the control plane in the region, the two nodes still in the zone, and what
# install and the hooks are handed names the region.
run "regional_control_plane" {
  variables {
    regional_control_plane = true
  }
  assert {
    condition = (
      google_container_cluster.this.location == "us-west1"
      && google_container_node_pool.spot.location == "us-west1"
      && google_container_node_pool.spot.node_locations == toset(["us-west1-a"])
      && google_container_node_pool.spot.node_count == 2
    )
    error_message = "A regional control plane keeps the two nodes, in the zone."
  }
  assert {
    condition = (
      output.kube_context.name == "gke_pt-test_us-west1_platform-weekly-1"
      && output.kube_context.get_credentials == "gcloud container clusters get-credentials platform-weekly-1 --location us-west1 --project pt-test --dns-endpoint"
      && output.secret_store.gcpsm.auth.workloadIdentity.clusterLocation == "us-west1"
    )
    error_message = "The context, get_credentials and the secret store name the cluster's location: the region."
  }
}

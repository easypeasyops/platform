locals {
  name   = "platform-${var.run_id}"
  labels = { run-id = var.run_id }
  pool   = "${var.project_id}.svc.id.goog" # GKE's workload identity pool
  # Where the control plane is: the zone, or the region (regional_control_plane).
  location = var.regional_control_plane ? var.region : var.zone
}

# GKE Standard, zonal: Autopilot refuses the privileged pods node-exporter and the log
# collector need, and one zonal cluster's management fee is within GKE's free tier.
resource "google_container_cluster" "this" {
  name     = local.name
  location = local.location

  network         = google_compute_network.this.id
  subnetwork      = google_compute_subnetwork.this.id
  networking_mode = "VPC_NATIVE"
  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "services"
  }

  # Dataplane V2 (Cilium) enforces NetworkPolicy, the boundary for the databases, Redis and
  # the drills (cluster contract, network policy), without Calico's extra pods on the node.
  datapath_provider = "ADVANCED_DATAPATH"

  release_channel {
    channel = "REGULAR"
  }
  min_master_version = var.min_master_version

  workload_identity_config {
    workload_pool = local.pool
  }

  # Private nodes, and no public IP endpoint (PT-142): the control plane is reached from
  # outside only through its DNS endpoint, where Google IAM checks every request before the
  # API server sees it, so GitHub's runners need no fixed address. The private IP endpoint
  # stays: the nodes and the control plane's webhook calls use it (api_server).
  private_cluster_config {
    enable_private_nodes    = true
    enable_private_endpoint = true
  }
  control_plane_endpoints_config {
    dns_endpoint_config {
      allow_external_traffic = true
    }
  }
  # GKE refuses a private endpoint without authorized networks (run 46996013113). None are
  # added: the private IP endpoint stays open only to the cluster's own ranges, and Google
  # Cloud's public addresses stay out. The DNS endpoint isn't subject to them.
  master_authorized_networks_config {
    gcp_public_cidrs_access_enabled = false
  }

  addons_config {
    # LoadBalancer Services need only the cloud controller; this addon is GKE's Ingress.
    http_load_balancing {
      disabled = true
    }
  }
  # Envoy Gateway ships and owns the Gateway API CRDs: GKE's must stay off.
  gateway_api_config {
    channel = "CHANNEL_DISABLED"
  }

  # Google's logging and monitoring of the system only: the platform has its own.
  logging_config {
    enable_components = ["SYSTEM_COMPONENTS"]
  }
  monitoring_config {
    enable_components = ["SYSTEM_COMPONENTS"]
    managed_prometheus {
      enabled = false
    }
  }

  resource_labels = local.labels

  # No default node pool (no initial_node_count or node_config): only the one below.
  deletion_protection = false # made to be destroyed at the end of the run
}

resource "google_container_node_pool" "spot" {
  name     = "spot"
  cluster  = google_container_cluster.this.id
  location = local.location
  # A regional cluster's pool has node_count nodes in each of its zones: only var.zone.
  node_locations = var.regional_control_plane ? [var.zone] : null
  # Two nodes, one architecture (cluster contract, nodes): the node drill drains one and
  # the apps and the platform go on on the other (PT-301), so each holds them all.
  node_count = 2

  management {
    auto_repair  = true
    auto_upgrade = true
  }

  node_config {
    machine_type    = var.machine_type
    spot            = true
    disk_type       = "pd-balanced"
    disk_size_gb    = 50
    image_type      = "COS_CONTAINERD"
    service_account = var.node_service_account
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"] # IAM decides
    tags            = [local.name]
    resource_labels = local.labels

    workload_metadata_config {
      mode = "GKE_METADATA" # pods get their Kubernetes service account's identity, not the node's
    }
    shielded_instance_config {
      enable_secure_boot = true
    }
  }
}

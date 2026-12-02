# The mocked google provider of both test files: the cluster's attributes the outputs
# read, which the mock would otherwise make up. master_auth, a block the module doesn't
# set, can't be mocked: kube_context's ca_certificate is null in the tests.
override_resource {
  target = google_container_cluster.this
  values = {
    endpoint = "203.0.113.10"
    private_cluster_config = {
      private_endpoint = "172.16.0.2"
    }
  }
}

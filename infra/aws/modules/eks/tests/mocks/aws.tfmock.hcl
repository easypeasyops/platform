# The mocked aws provider of both test files: the cluster's attributes the outputs read,
# which the mock would otherwise make up. certificate_authority, a block the module doesn't
# set, can't be mocked: kube_context's ca_certificate is null in the tests.
override_resource {
  target = aws_eks_cluster.this
  values = {
    arn      = "arn:aws:eks:us-east-2:123456789012:cluster/platform-weekly-1"
    endpoint = "https://0123456789ABCDEF0123456789ABCDEF.gr7.us-east-2.eks.amazonaws.com"
  }
}

# The node group checks the template's ID's form.
override_resource {
  target = aws_launch_template.node
  values = {
    id = "lt-0123456789abcdef0"
  }
}

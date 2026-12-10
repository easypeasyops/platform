# The cluster contract's create-step outputs, as modules/eks gives them, for install.
output "kube_context" {
  description = "The API endpoint and credentials, and the context install takes as CONTEXT."
  value       = module.eks.kube_context
}

output "api_server" {
  description = "The API server as the policy engine sees it."
  value       = module.eks.api_server
}

output "pod_range" {
  description = "The pods' range."
  value       = module.eks.pod_range
}

output "bucket" {
  description = "The backup bucket's URL, endpoint and credential mode."
  value       = module.eks.bucket
}

output "identities" {
  description = "The roles the secret stores' and the backups' ServiceAccounts are associated with."
  value       = module.eks.identities
}

output "secret_store" {
  description = "The secret backend and where it is."
  value       = module.eks.secret_store
}

output "gateway_service" {
  description = "The front door Service's type and annotations."
  value       = module.eks.gateway_service
}

output "load_balancer_controller" {
  description = "The platform's load balancer controller's values for this cluster."
  value       = module.eks.load_balancer_controller
}

output "cluster_components" {
  description = "Components the cluster already has."
  value       = module.eks.cluster_components
}

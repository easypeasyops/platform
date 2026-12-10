# Exactly what a create step hands to install (DESIGN.md, Cluster contract, "What create
# hands to install"): one output per item, named as there and as modules/gke's.

output "kube_context" {
  description = "The API endpoint and credentials: get_credentials writes the context `name` (the cluster's ARN, update-kubeconfig's default), which install takes as CONTEXT."
  value = {
    name            = aws_eks_cluster.this.arn
    endpoint        = aws_eks_cluster.this.endpoint
    ca_certificate  = one(aws_eks_cluster.this.certificate_authority[*].data) # one(): a mock has none (tests/)
    get_credentials = "aws eks update-kubeconfig --name ${aws_eks_cluster.this.name} --region ${var.region}"
  }
}

output "api_server" {
  description = "The API server as the policy engine sees it, for networkPolicy.apiServerTo and apiServerPort: the control plane's network interfaces, somewhere in the VPC, on 443. To be confirmed on the first run (cluster contract, network policy)."
  value = {
    cidrs = [aws_vpc.this.cidr_block]
    port  = 443
  }
}

output "pod_range" {
  description = "The pods' range, which an app may trust as its proxy: the VPC's, which the VPC CNI gives pods addresses from."
  value       = var.pod_range
}

output "bucket" {
  description = "The backup bucket: its URL, endpoint (none for S3 in the region) and credential mode, Barman Cloud's inheritFromIAMRole through Pod Identity (the service chart takes it from PT-157)."
  value = {
    url         = "s3://${aws_s3_bucket.backups.bucket}"
    endpoint    = null
    credentials = "inheritFromIAMRole"
  }
}

output "identities" {
  description = "What each ClusterSecretStore's reader and the backups act as: the foundation's secret-store role, which External Secrets' controller becomes for a store (its session tag naming the reader), and the backups' ServiceAccounts associated here; nothing to annotate. EKS Pod Identity has no pool."
  value = {
    pool          = null
    secret_stores = { for sa in keys(var.secret_stores) : sa => var.pod_role_arns["secret-store"] }
    backups       = keys(aws_eks_pod_identity_association.backups)
  }
}

output "secret_store" {
  description = "The secret backend External Secrets' stores use, as External Secrets' provider block keyed by its name: Secrets Manager in this region, as the secret-store role its controller becomes (Pod Identity, then role chaining)."
  value = {
    aws = {
      service = "SecretsManager"
      region  = var.region
      role    = var.pod_role_arns["secret-store"]
    }
  }
}

output "gateway_service" {
  description = "The front door's Service: a LoadBalancer the AWS Load Balancer Controller serves with an internet-facing NLB to the pods' addresses."
  value = {
    type = "LoadBalancer"
    annotations = {
      "service.beta.kubernetes.io/aws-load-balancer-type"            = "external"
      "service.beta.kubernetes.io/aws-load-balancer-nlb-target-type" = "ip"
      "service.beta.kubernetes.io/aws-load-balancer-scheme"          = "internet-facing"
      # On the NLB, its target groups and the security groups the controller makes, which
      # Terraform doesn't know: the teardown and the reaper find them by it (PT-158).
      "service.beta.kubernetes.io/aws-load-balancer-additional-resource-tags" = "run-id=${var.run_id}"
    }
  }
}

output "load_balancer_controller" {
  description = "The values the platform's AWS Load Balancer Controller takes on this cluster, which has no LoadBalancer implementation of its own: its name, region and VPC (the node's metadata is out of the pods' reach)."
  value = {
    clusterName = aws_eks_cluster.this.name
    region      = var.region
    vpcId       = aws_vpc.this.id
  }
}

output "cluster_components" {
  description = "Components the cluster already has, which the platform must not install: none, as EKS serves no resource metrics API itself."
  value       = []
}

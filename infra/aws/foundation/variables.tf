variable "account_id" {
  description = "The AWS account the platform's EKS runs use, made by hand and holding nothing else (RUNBOOK.md, The AWS foundation)."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "An AWS account ID is 12 digits."
  }
}

variable "region" {
  description = "Where the state bucket lives and the EKS module builds: platform.yaml's aws.region (TF_VAR_region). The project's plan denies EKS and EC2 in any other region."
  type        = string
}

variable "budget_usd" {
  description = "The account's monthly budget in US dollars: alerts at 50%, 90% and 100%, and on a forecast above it."
  type        = number
  default     = 10
}

variable "budget_email" {
  description = "Where the budget's alerts go."
  type        = string
}

variable "github_repository" {
  description = "The repository whose workflows, from main, may assume the CI role (owner/name)."
  type        = string
  default     = "easypeasyops/platform"
}

variable "github_subject_prefix" {
  description = "How that repository's OIDC tokens begin their sub claim: GitHub's immutable subject, with the owner's and the repository's IDs (gh api repos/<owner>/<name>/actions/oidc/customization/sub --jq .sub_claim_prefix)."
  type        = string
  default     = "repo:easypeasyops@348970405/platform@1436120298"
}

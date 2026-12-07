variable "account_id" {
  description = "The AWS account the platform's EKS runs use, made by hand and holding nothing else (RUNBOOK.md, The AWS foundation)."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "An AWS account ID is 12 digits."
  }
}

variable "region" {
  description = "Where the state bucket lives and the EKS module builds. The Free plan's service control policies deny EKS and EC2 in us-east-1 and us-west-2."
  type        = string
  default     = "us-east-2"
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

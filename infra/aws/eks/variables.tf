variable "state_bucket" {
  description = "The foundation's state bucket (<account_id>-tfstate), where this reads its outputs."
  type        = string
}

variable "run_id" {
  description = "The run's ID: names everything it makes and tags it run-id (modules/eks)."
  type        = string
}

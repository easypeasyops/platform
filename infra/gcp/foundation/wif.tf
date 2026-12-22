# GitHub Actions authenticates as the CI service account (ci.tf) with its OIDC token, so no
# key is ever stored. The provider admits a token only from this repository (by ID, which a
# deleted and re-created repository of the same name doesn't keep): from main and one of the
# listed workflows, or from a pull request into main and terraform-plan.yml only (PT-342: it
# plans a foundation PR). Another branch is refused, and a fork's PR gets no OIDC token. The
# PR's workflow file is the PR's own copy, so whoever can push a branch here can act as the
# CI service account (ci.tf: it can write) from a PR that edits it.
locals {
  ci_workflow_refs = [
    for workflow in var.ci_workflows :
    "${var.github_repository}/.github/workflows/${workflow}@refs/heads/main"
  ]
}

resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
  description               = "OIDC tokens from ${var.github_repository}'s workflows"

  depends_on = [google_project_service.this]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "platform"
  display_name                       = var.github_repository

  attribute_mapping = {
    "google.subject"          = "assertion.sub" # repo:<owner>/<repo>:ref:refs/heads/main
    "attribute.repository_id" = "assertion.repository_id"
    "attribute.workflow_ref"  = "assertion.workflow_ref"
  }
  attribute_condition = join(" && ", [
    "assertion.repository_id == '${var.github_repository_id}'",
    "(assertion.ref == 'refs/heads/main' && assertion.workflow_ref in ${jsonencode(local.ci_workflow_refs)} || assertion.event_name == 'pull_request' && assertion.base_ref == 'main' && assertion.workflow_ref.startsWith('${var.github_repository}/.github/workflows/terraform-plan.yml@refs/pull/'))",
  ])

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

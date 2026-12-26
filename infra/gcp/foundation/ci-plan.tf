# The identity a pull request's plan acts as (terraform-plan.yml, PT-342): read only, so a
# PR's own workflow and .tf files can't write with it. Its own pool, because the CI account's
# binding (ci.tf) admits every token of the `github` pool (wif.tf), which stays main only.
resource "google_iam_workload_identity_pool" "github_pr" {
  workload_identity_pool_id = "github-pr"
  display_name              = "GitHub pull requests"
  description               = "OIDC tokens from ${var.github_repository}'s pull requests, for terraform-plan.yml"

  depends_on = [google_project_service.this]
}

# A pull request into main in this repository, from a file named terraform-plan.yml: the PR's
# own copy, so this limits the name, not the content, which is why the account only reads.
# A fork's PR gets no token.
resource "google_iam_workload_identity_pool_provider" "github_pr" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github_pr.workload_identity_pool_id
  workload_identity_pool_provider_id = "plan"
  display_name                       = var.github_repository

  attribute_mapping = {
    "google.subject"          = "assertion.sub" # repo:<owner>/<repo>:pull_request
    "attribute.repository_id" = "assertion.repository_id"
  }
  attribute_condition = join(" && ", [
    "assertion.repository_id == '${var.github_repository_id}'",
    "assertion.event_name == 'pull_request'",
    "assertion.base_ref == 'main'",
    "assertion.workflow_ref.startsWith('${var.github_repository}/.github/workflows/terraform-plan.yml@refs/pull/')",
  ])

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account" "ci_plan" {
  account_id   = "platform-ci-plan"
  display_name = "Platform CI plan"
  description  = "A pull request's terraform plan in ${var.github_repository}, read only"

  depends_on = [google_project_service.this]
}

resource "google_service_account_iam_member" "ci_plan_github" {
  service_account_id = google_service_account.ci_plan.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_pr.name}/attribute.repository_id/${var.github_repository_id}"
}

locals {
  # What main's plan reads with (ci.tf's "plan:" roles), and nothing that writes.
  ci_plan_roles = {
    "roles/viewer"                            = "plan: read the project, its APIs, buckets, datasets and service accounts; no secret values"
    "roles/iam.securityReviewer"              = "plan: read the IAM policies this configuration sets"
    "roles/iam.workloadIdentityPoolViewer"    = "plan: read the pools and providers"
    "roles/serviceusage.serviceUsageConsumer" = "bill its API calls to this project (the provider's user_project_override)"
  }
}

resource "google_project_iam_member" "ci_plan" {
  for_each = local.ci_plan_roles

  project = var.project_id
  role    = each.key
  member  = google_service_account.ci_plan.member
}

# The budget and its billing-account IAM, as CI's own grant (budget.tf).
resource "google_billing_account_iam_member" "ci_plan_billing_viewer" {
  billing_account_id = var.billing_account
  role               = "roles/billing.viewer"
  member             = google_service_account.ci_plan.member
}

# The state: read its objects and the bucket, never write them. The plan runs with
# -lock=false, so it writes no lock object.
resource "google_storage_bucket_iam_member" "ci_plan_state" {
  for_each = toset(["roles/storage.objectViewer", "roles/storage.legacyBucketReader"])

  bucket = google_storage_bucket.state.name
  role   = each.value
  member = google_service_account.ci_plan.member
}
# PT-342 demo: this comment changes nothing; it only starts a pull request plan.

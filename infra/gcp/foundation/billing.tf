# Where Cloud Billing exports the detailed usage cost, one row per resource and hour with
# its labels, so a GKE run's cost is read by its run-id label (PT-143, scripts/gke-run-cost.sh).
# The export itself is turned on in the console (RUNBOOK.md, The GCP foundation): no API
# sets it. A multi-region, as the export's setup recommends. Destroying the foundation
# deletes the tables too: the billing account's own reports keep the costs.
resource "google_bigquery_dataset" "billing_export" {
  dataset_id    = "billing_export"
  friendly_name = "Cloud Billing export"
  description   = "Detailed usage cost, exported by Cloud Billing (RUNBOOK.md, The GCP foundation)"
  location      = "US"

  delete_contents_on_destroy = true

  depends_on = [google_project_service.this]
}

# CI reads this dataset and no other: the cost query in gke-run-cost.yml, and the plan's
# read of the dataset and its IAM. Running the query is jobUser on the project (ci.tf).
# Non-authoritative, so the export's own writer, which the console adds, stays.
resource "google_bigquery_dataset_iam_member" "ci_billing_export" {
  dataset_id = google_bigquery_dataset.billing_export.dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = google_service_account.ci.member
}

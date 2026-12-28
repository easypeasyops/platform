#!/usr/bin/env bash
# What a GKE run cost (PT-143), from Cloud Billing's detailed usage cost export in the gcloud
# project's dataset billing_export (infra/gcp/foundation/billing.tf):
#
#   scripts/gke-run-cost.sh [<run_id>]      # that run, or the latest one in the export
#
# The run's cost by service, before and after credits, in two parts: what carries its
# run-id label (the cluster, its node and disks, the backup bucket, the secrets), and what
# is billed with no label in the hours its labelled usage spans (Cloud NAT, the load
# balancer Kubernetes made, the network): the project holds only runs, one at a
# time, and the databases' copy (DESIGN.md, The GKE run). The export lags about a day, so a run shows up the day
# after. Without the dataset, the export's table or the run in it yet, it says so and exits 0.
set -euo pipefail

project="$(gcloud config get-value project 2>/dev/null)"
bq=(bq --project_id="$project" --quiet)

if ! "${bq[@]}" show --format=none billing_export; then
  echo "No dataset billing_export in ${project:-the gcloud project}: the foundation isn't applied (RUNBOOK.md, The GCP foundation)."
  exit 0
fi
if ! "${bq[@]}" ls --max_results=1000 billing_export | grep -q gcp_billing_export_resource_v1_; then
  echo "No detailed usage cost export in billing_export yet: it is turned on in the console, and lags about a day (RUNBOOK.md, The GCP foundation)."
  exit 0
fi

# shellcheck disable=SC2016 # the backticks are BigQuery's table quotes
labelled="$("${bq[@]}" query --nouse_legacy_sql --format=csv --parameter="run::${1:-}" '
SELECT COUNT(*) FROM `billing_export.gcp_billing_export_resource_v1_*`, UNNEST(labels) AS l
WHERE l.key = "run-id" AND (@run = "" OR l.value = @run)' | tail -n 1)"
if [[ $labelled == 0 ]]; then
  echo "No ${1:-run} with a run-id label in billing_export yet: the export lags about a day (RUNBOOK.md, The GCP foundation)."
  exit 0
fi

# shellcheck disable=SC2016 # the backticks are BigQuery's table quotes
"${bq[@]}" query --nouse_legacy_sql --format=pretty --parameter="run::${1:-}" '
DECLARE run STRING DEFAULT NULLIF(@run, "");
DECLARE first_hour, last_hour TIMESTAMP;

SET run = IFNULL(run, (
  SELECT l.value FROM `billing_export.gcp_billing_export_resource_v1_*`, UNNEST(labels) AS l
  WHERE l.key = "run-id" ORDER BY usage_start_time DESC LIMIT 1));
SET (first_hour, last_hour) = (
  SELECT AS STRUCT MIN(usage_start_time), MAX(usage_end_time)
  FROM `billing_export.gcp_billing_export_resource_v1_*`, UNNEST(labels) AS l
  WHERE l.key = "run-id" AND l.value = run);

WITH usage AS (
  SELECT
    service.description AS service,
    (SELECT value FROM UNNEST(labels) WHERE key = "run-id") AS run_id,
    cost,
    (SELECT IFNULL(SUM(amount), 0) FROM UNNEST(credits)) AS credits,
    currency
  FROM `billing_export.gcp_billing_export_resource_v1_*`
  WHERE usage_start_time >= first_hour AND usage_end_time <= last_hour)
SELECT
  run,
  service,
  IF(run_id IS NULL, "no label, in its hours", "its run-id label") AS attributed,
  ROUND(SUM(cost), 4) AS cost,
  ROUND(SUM(cost + credits), 4) AS after_credits,
  ANY_VALUE(currency) AS currency
FROM usage
WHERE IFNULL(run_id, run) = run
GROUP BY service, attributed
ORDER BY 3, 4 DESC'

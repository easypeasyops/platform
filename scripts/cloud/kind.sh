# shellcheck shell=bash
# kind's hooks (PT-170): only what `scripts/cloud-run.sh kind drill s3://cnpg-backups` needs,
# for the nightly's restore drill against SeaweedFS (its alert-drill and slack-drill, a PR's
# on kind, need none: PT-349). A kind cluster is made and deleted by
# scripts/cluster.sh, not by Terraform, so the other steps have nothing to do here.

# shellcheck disable=SC2034 # read by scripts/cloud-run.sh
CLOUD=kind

# cloud_bucket_has s3://<bucket>/<path>: anything under it, in SeaweedFS's filer (the
# container beside the kind node, scripts/lib/bucket.sh; RUNBOOK, The backup bucket).
cloud_bucket_has() {
  local path=${1#s3://} out
  out=$(docker exec shortly-backups sh -c "echo 'fs.ls /buckets/$path' | weed shell" 2>/dev/null) || return 1
  grep -qv -e '^>' -e '^$' <<<"$out"
}

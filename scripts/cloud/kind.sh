# shellcheck shell=bash
# kind's hooks (PT-170): only what `scripts/cloud-run.sh kind drill s3://cnpg-backups` needs,
# for the nightly's restore drill against SeaweedFS. A kind cluster is made and deleted by
# scripts/cluster.sh, not by Terraform, so the other steps have nothing to do here.

# shellcheck disable=SC2034 # read by scripts/cloud-run.sh
CLOUD=kind

# cloud_bucket_has s3://<bucket>/<path>: anything under it, in SeaweedFS's filer
# (deploy/platform/backups; RUNBOOK, Backups: `weed shell`).
cloud_bucket_has() {
  local path=${1#s3://} out
  out=$(kubectl -n backups exec seaweedfs-0 -- sh -c "echo 'fs.ls /buckets/$path' | weed shell" 2>/dev/null) || return 1
  grep -qv -e '^>' -e '^$' <<<"$out"
}

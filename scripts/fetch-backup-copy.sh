#!/usr/bin/env bash
# Fill this laptop's empty backup bucket from the databases' copy off the laptop (PT-350;
# docs/RUNBOOK.md, Restore onto a new laptop), so `scripts/cluster.sh up` brings the databases
# back from it as it does after a rebuild.
#
#   scripts/fetch-backup-copy.sh   # after `cluster.sh create`, before `up`: the RUNBOOK's steps
#
# As the owner, with gcloud signed in and set to the platform's project: it reads the copy with
# their login, so it needs no key from the lost laptop. It refuses a bucket it sees holding
# backups (weed shell can't tell an empty one from a failed call, so it never overwrites a
# file either); --resume carries on a fetch that was cut short. Prints no secret, and puts
# none in an argument.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CLUSTER=shortly # as scripts/cluster.sh
# shellcheck source=scripts/lib/bucket.sh
source "$ROOT/scripts/lib/bucket.sh"

die() { echo "fetch-backup-copy: $*" >&2; exit 1; }

project=$(gcloud config get-value project 2>/dev/null)
[[ -n "$project" ]] || die "no gcloud project: gcloud config set project <project_id>"
held=$(bucket_weed "fs.ls /buckets/cnpg-backups") \
  || die "the bucket $BUCKET_CONTAINER isn't running: scripts/cluster.sh create"
[[ -z "$held" || "${1:-}" == --resume ]] \
  || die "the bucket already holds backups ($(paste -sd ' ' - <<<"$held")); --resume only if an earlier fetch was cut short"

# The remotes, as deploy/backup-copy/copy.yaml has them. Docker takes the values from this
# environment, by the variables' names.
image=$(sed -nE 's/^ *image: (docker\.io\/rclone[^ ]+).*/\1/p' "$ROOT/deploy/backup-copy/copy.yaml")
read -r RCLONE_CONFIG_LOCAL_ACCESS_KEY_ID RCLONE_CONFIG_LOCAL_SECRET_ACCESS_KEY \
  < <(bucket_sh 'cat /data/identity/keys')
export RCLONE_CONFIG_LOCAL_ACCESS_KEY_ID RCLONE_CONFIG_LOCAL_SECRET_ACCESS_KEY
RCLONE_CONFIG_COPY_ACCESS_TOKEN=$(gcloud auth print-access-token) # good for an hour
export RCLONE_CONFIG_COPY_ACCESS_TOKEN
export RCLONE_CONFIG_COPY_TYPE="google cloud storage"
export RCLONE_CONFIG_COPY_BUCKET_POLICY_ONLY=true
export RCLONE_CONFIG_LOCAL_TYPE=s3
export RCLONE_CONFIG_LOCAL_PROVIDER=SeaweedFS
export RCLONE_CONFIG_LOCAL_ENDPOINT=http://$BUCKET_CONTAINER:8333
env=()
for name in "${!RCLONE_CONFIG_@}"; do
  env+=(-e "$name")
done
# --immutable: whatever the bucket holds is never overwritten.
docker run --rm --network kind "${env[@]}" "$image" \
  copy "copy:$project-backup-copy" local:cnpg-backups --immutable --checksum --fast-list \
  --stats 30s --stats-one-line --stats-log-level NOTICE
echo "fetch-backup-copy: the bucket holds the copy; scripts/cluster.sh up restores the databases from it"

#!/usr/bin/env bash
# Make the two keys of the databases' copy off the laptop (PT-350; docs/RUNBOOK.md, The backup
# copy), the copy job's (it adds files, and can't read one) and the restore drill's (it reads
# them), and save them in macOS Keychain. The next `scripts/cluster.sh up` copies them into the
# platform's store and turns the copy on.
#
#   scripts/load-backup-copy.sh
#
# As the owner, with gcloud signed in and set to the platform's project, whose foundation is
# applied. Run again, it makes new keys and replaces Keychain's; the old ones work until they
# are deleted in GCP (RUNBOOK). They never expire. It prints no value: each key goes from a
# file in a folder only this user can read, gone when the script ends, through pipes.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/lib/app-env.sh
source "$ROOT/scripts/lib/app-env.sh"

die() { echo "load-backup-copy: $*" >&2; exit 1; }

command -v security >/dev/null || die "needs macOS Keychain (security)"
project=$(gcloud config get-value project 2>/dev/null)
[[ -n "$project" ]] || die "no gcloud project: gcloud config set project <project_id>"

dir=$(mktemp -d "${TMPDIR:-/tmp}/backup-copy.XXXXXX")
trap 'rm -rf "$dir"' EXIT
for role in writer reader; do
  gcloud iam service-accounts keys create "$dir/$role" \
    --iam-account "backup-copy-$role@$project.iam.gserviceaccount.com" >/dev/null
done
echo "bucket=$project-backup-copy" >"$dir/env" # infra/gcp/foundation/backup-copy.tf's name
for role in writer reader; do
  jq -er --arg role "$role" 'select(.private_key) | "\($role)=\(tojson)"' "$dir/$role" >>"$dir/env" \
    || die "gcloud's $role key isn't a service account key; Keychain is unchanged"
done
app_env_to_keychain backup-copy "$dir/env"
echo "load-backup-copy: both keys saved in Keychain ($APP_ENV_KEYCHAIN_SERVICE.backup-copy.*)"
echo "load-backup-copy: scripts/cluster.sh up copies them into the store and turns the copy on"

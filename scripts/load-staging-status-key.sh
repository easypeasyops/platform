#!/usr/bin/env bash
# Copy the staging-status GitHub App's private key into the platform's secret store, for the
# poster in the cluster (deploy/platform/staging-status/, PT-353; docs/RUNBOOK.md, Staging's
# deploy status): the Secret `staging-status` in namespace secret-store, key `private-key`.
#
#   scripts/load-staging-status-key.sh              # from macOS Keychain, where
#                                                   # scripts/staging-status.py load-key put it
#   scripts/load-staging-status-key.sh <file.pem>   # from the file GitHub gave (no Keychain)
#
# For kind (Mac or Linux): on GKE and EKS the store is the cloud's secret manager, which this
# doesn't write. CONTEXT picks another cluster than the laptop's. The key goes through pipes
# only: never an argument, a file or output.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/lib/platform.sh
source "$ROOT/scripts/lib/platform.sh"
CONTEXT=${CONTEXT:-kind-shortly}
SERVICE=$PLATFORM_PREFIX-staging-status-key # base64, in pieces .0, .1, ... (staging-status.py)

die() { echo "load-staging-status-key: $*" >&2; exit 1; }

from_keychain() {
  local i=0 piece b64=
  while piece=$(security find-generic-password -s "$SERVICE.$i" -w 2>/dev/null); do
    b64+=$piece
    i=$((i + 1))
  done
  printf %s "$b64" | base64 -d
}

if [[ $# -gt 0 ]]; then
  from="$1"
  [[ -f $1 ]] || die "no such file: $1"
  key=$(<"$1")
else
  command -v security >/dev/null || die "no macOS Keychain here: give the key's .pem file"
  from="Keychain's $SERVICE.* (scripts/staging-status.py load-key <file.pem> puts it there)"
  key=$(from_keychain)
fi
[[ $key == "-----BEGIN "*"PRIVATE KEY-----"* ]] || die "no PEM private key in $from"

printf '%s\n' "$key" \
  | kubectl --context "$CONTEXT" -n secret-store create secret generic staging-status \
    --from-file=private-key=/dev/stdin --dry-run=client -o yaml \
  | kubectl --context "$CONTEXT" apply --server-side --field-manager=staging-status-key -f - >/dev/null
echo "load-staging-status-key: the key is in secret-store/staging-status on $CONTEXT"

#!/usr/bin/env bash
# Copy the staging-status GitHub App's private key into the platform's secret store, for the
# poster in the cluster (deploy/platform/staging-status/, PT-353; docs/RUNBOOK.md, Staging's
# deploy status): the Secret `staging-status` in namespace secret-store, key `private-key`.
#
#   scripts/load-staging-status-key.sh keychain <file.pem>   # the file GitHub gave, into
#                                                            # macOS Keychain; no cluster
#   scripts/load-staging-status-key.sh              # from Keychain into the store
#   scripts/load-staging-status-key.sh <file.pem>   # from the file into the store (no Keychain)
#
# For kind (Mac or Linux): on GKE and EKS the store is the cloud's secret manager, which this
# doesn't write. CONTEXT picks another cluster than the laptop's. The key goes through pipes
# only: never an argument, a file or output.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/lib/platform.sh
source "$ROOT/scripts/lib/platform.sh"
CONTEXT=${CONTEXT:-kind-shortly}
# base64, in pieces .0, .1, ...: security -i reads lines of under 4 KB, and the key is near
# that (scripts/lib/app-env.sh does the same).
SERVICE=$PLATFORM_PREFIX-staging-status-key
PIECE=3000

die() { echo "load-staging-status-key: $*" >&2; exit 1; }

from_keychain() {
  local i=0 piece b64=
  while piece=$(security find-generic-password -s "$SERVICE.$i" -w 2>/dev/null); do
    b64+=$piece
    i=$((i + 1))
  done
  printf %s "$b64" | base64 -d
}

# Save the .pem file $1, replacing the pieces Keychain held.
to_keychain() {
  local b64 n i
  b64=$(base64 <"$1" | tr -d '\n')
  n=$(((${#b64} + PIECE - 1) / PIECE))
  for ((i = 0; i < n; i++)); do
    printf 'add-generic-password -U -a %s -s %s -w %s\n' "$USER" "$SERVICE.$i" "${b64:i*PIECE:PIECE}"
  done | security -i >/dev/null
  # A shorter key needs fewer pieces: drop the old ones past its end.
  i=$n
  while security delete-generic-password -s "$SERVICE.$i" >/dev/null 2>&1; do
    i=$((i + 1))
  done
  echo "load-staging-status-key: $n pieces in Keychain $SERVICE.*; delete $1 now"
}

if [[ ${1:-} == keychain ]]; then
  [[ $# -eq 2 && -f $2 ]] || die "usage: $0 keychain <file.pem>"
  command -v security >/dev/null || die "no macOS Keychain here"
  [[ $(<"$2") == "-----BEGIN "*"PRIVATE KEY-----"* ]] || die "no PEM private key in $2"
  to_keychain "$2"
  exit 0
fi

if [[ $# -gt 0 ]]; then
  from="$1"
  [[ -f $1 ]] || die "no such file: $1"
  key=$(<"$1")
else
  command -v security >/dev/null || die "no macOS Keychain here: give the key's .pem file"
  from="Keychain's $SERVICE.* ($0 keychain <file.pem> puts it there)"
  key=$(from_keychain)
fi
[[ $key == "-----BEGIN "*"PRIVATE KEY-----"* ]] || die "no PEM private key in $from"

printf '%s\n' "$key" \
  | kubectl --context "$CONTEXT" -n secret-store create secret generic staging-status \
    --from-file=private-key=/dev/stdin --dry-run=client -o yaml \
  | kubectl --context "$CONTEXT" apply --server-side --field-manager=staging-status-key -f - >/dev/null
echo "load-staging-status-key: the key is in secret-store/staging-status on $CONTEXT"

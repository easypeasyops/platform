#!/usr/bin/env bash
# Load an app's keys into the platform's secret store: the Secret <app> in namespace
# secret-store, which the app's own ClusterSecretStore (deploy/secrets/app-stores.yaml) hands
# to its namespaces, where the service chart's `secretEnv` copies it into <release>-env.
#
#   scripts/load-app-env.sh <app> <its .env file>
#
# From a dotenv file (KEY=value lines; # comments and blank lines skipped; quotes are kept
# as part of the value, so write none). Every key in the file replaces what the Secret held:
# a key removed from the file is removed from the store. Prints key names, never values.
# The app's pods read their env at start: restart them to pick up a changed key
# (kubectl -n <app>-<env> rollout restart deployment).
#
# It also saves the keys in macOS Keychain (scripts/lib/app-env.sh), so every
# `scripts/cluster.sh up` copies them into a new cluster's store (PT-196). Not with
# KEYCHAIN=0 (scripts/kind-e2e.sh's placeholders), nor without Keychain (Linux, CI).
set -euo pipefail

STORE_NS=secret-store
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STORES="$ROOT/deploy/secrets/app-stores.yaml"
# shellcheck source=scripts/lib/app-env.sh
source "$ROOT/scripts/lib/app-env.sh"

die() { echo "load-app-env: $*" >&2; exit 1; }

[[ $# -eq 2 ]] || die "usage: $0 <app> <dotenv file>"
app=$1 file=$2
[[ -f $file ]] || die "no such file: $file"
grep -qE "^  name: ${app}-reader$" "$STORES" || die "$app has no store in ${STORES#"$PWD"/}"

# Server-side apply: no last-applied-configuration annotation, which would hold a copy of
# every value; this script's field manager owns the keys, so dropped keys go.
kubectl -n "$STORE_NS" create secret generic "$app" --from-env-file="$file" \
    --dry-run=client -o yaml \
  | kubectl apply --server-side --field-manager=load-app-env --force-conflicts -f - >/dev/null

# shellcheck disable=SC2016 # a go-template, not shell
keys=$(kubectl -n "$STORE_NS" get secret "$app" -o go-template='{{range $k, $v := .data}}{{$k}} {{end}}')
echo "$STORE_NS/$app holds: $keys"

if [[ ${KEYCHAIN:-1} != 0 ]] && command -v security >/dev/null; then
  app_env_to_keychain "$app" "$file"
  echo "saved in Keychain ($APP_ENV_KEYCHAIN_SERVICE.$app.*): every scripts/cluster.sh up copies them into the store"
fi

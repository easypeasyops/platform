#!/usr/bin/env bash
# The nightly's rebuild drill (PT-206): what `scripts/cluster.sh down`, then `up`, must keep
# on kind, proven on a real rebuild. Each of these was lost once and found by hand on the
# laptop: the databases' rows (PT-186, PT-205), an app's keys (PT-196), the admin logins
# (PT-204). The nightly's restore-drill job runs it around its own down and up
# (.github/workflows/nightly-app-e2e.yml), with tests/fake-keychain as the runner's Keychain:
#
#   scripts/rebuild-drill.sh keys              # before the first up: an app's keys in Keychain
#   scripts/rebuild-drill.sh before <marker>   # a row <marker> in dbcanary's database, and the
#                                               # WAL that holds it archived in the bucket
#   scripts/rebuild-drill.sh after <marker>    # after down and up: the row is back, WAL
#                                               # archiving goes on, and the store's admin
#                                               # logins and app keys are Keychain's
#
# A failed check exits non-zero with what it found, and the database's state.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CLUSTER=shortly
# pass, die, kube
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"
# GRAFANA_STORE_SECRET, GRAFANA_KEYCHAIN_SERVICE, ARGOCD_KEYCHAIN_SERVICE, admin_from_keychain
# shellcheck source=scripts/lib/admin-logins.sh
source "$ROOT/scripts/lib/admin-logins.sh"
# app_env_to_keychain, app_env_from_keychain
# shellcheck source=scripts/lib/app-env.sh
source "$ROOT/scripts/lib/app-env.sh"

NS=dbcanary-ops DB=dbcanary-db # apps/dbcanary: the database the nightly brings up
WAIT=300
# The first app with a store (deploy/secrets/app-stores.yaml): the one whose keys are drilled.
KEYS_APP=$(sed -nE 's/^  name: (.+)-reader$/\1/p' "$ROOT/deploy/secrets/app-stores.yaml" | head -1)

diagnostics() {
  [[ $? -ne 0 ]] || return 0
  echo "--- $NS/$DB ---"
  kubectl -n "$NS" get cluster "$DB" -o jsonpath='{.status.phase}{"\n"}{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}' || true
  kubectl -n "$NS" get cluster "$DB" -o jsonpath='bootstrap: {.spec.bootstrap}{"\n"}' || true
  echo "--- cnpg-backups ---"
  docker exec "$CLUSTER-backups" sh -c "echo 'fs.ls /buckets/cnpg-backups' | weed shell" 2>/dev/null || true
}
trap diagnostics EXIT

# sql <statement>: its result, as postgres in the app's database, on the primary.
sql() {
  local primary db
  primary=$(kube -n "$NS" get cluster "$DB" -o jsonpath='{.status.currentPrimary}')
  db=$(kube -n "$NS" get cluster "$DB" -o jsonpath='{.spec.bootstrap.initdb.database}')
  kube -n "$NS" exec "$primary" -c postgres -- psql -d "$db" -XtA -v ON_ERROR_STOP=1 -c "$1"
}

# Close the current WAL segment and wait until the bucket has it.
archived() {
  local seg last end=$((SECONDS + WAIT))
  seg=$(sql "SELECT pg_walfile_name(pg_switch_wal())")
  while :; do
    last=$(sql "SELECT coalesce(last_archived_wal, '') FROM pg_stat_archiver")
    [[ "$last" < "$seg" ]] || break
    ((SECONDS < end)) || die "$NS/$DB: WAL $seg not archived after ${WAIT}s (last archived: '${last:-none}')"
    sleep 5
  done
  pass "$NS/$DB: WAL $seg archived"
}

marker() {
  [[ "${1:-}" =~ ^[A-Za-z0-9-]+$ ]] || die "the marker: letters, digits and - only ('${1:-}')"
}

keys() {
  local env
  [[ -n "$KEYS_APP" ]] || die "no app with a store in deploy/secrets/app-stores.yaml"
  env=$(mktemp)
  printf 'REBUILD_DRILL_KEY=%s\n' "$(admin_generate)" >"$env"
  app_env_to_keychain "$KEYS_APP" "$env"
  rm -f "$env"
  pass "$KEYS_APP's keys in Keychain"
}

before() {
  marker "$1"
  sql "CREATE TABLE IF NOT EXISTS rebuild_drill (marker text PRIMARY KEY, at timestamptz NOT NULL DEFAULT now())" >/dev/null
  sql "INSERT INTO rebuild_drill (marker) VALUES ('$1')" >/dev/null
  pass "$NS/$DB: row $1 written"
  archived
}

after() {
  local end=$((SECONDS + WAIT)) found password hash file want have
  marker "$1"
  until found=$(sql "SELECT count(*) FROM rebuild_drill WHERE marker = '$1'" 2>&1); do
    [[ $found != *'"rebuild_drill" does not exist'* ]] \
      || die "$NS/$DB after up: no table rebuild_drill: the database started empty, not from the bucket"
    ((SECONDS < end)) || die "$NS/$DB after up: couldn't read the row back: $found"
    sleep 10
  done
  [[ $found == 1 ]] || die "$NS/$DB after up: row $1 not there: the database didn't come back from the bucket"
  pass "$NS/$DB: row $1 read back after up"
  until [[ "$(kube -n "$NS" get cluster "$DB" -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}')" == True ]]; do
    ((SECONDS < end)) || die "$NS/$DB after up: WAL isn't archiving (condition ContinuousArchiving)"
    sleep 10
  done
  archived

  # The values stay in variables: compared, never printed.
  password=$(admin_from_keychain "$GRAFANA_KEYCHAIN_SERVICE")
  [[ -n "$password" && "$password" == "$(kube -n secret-store get secret "$GRAFANA_STORE_SECRET" \
    -o go-template='{{index .data "admin-password" | base64decode}}')" ]] \
    || die "grafana after up: secret-store/$GRAFANA_STORE_SECRET isn't Keychain's password"
  pass "grafana: the admin password is Keychain's"
  password=$(admin_from_keychain "$ARGOCD_KEYCHAIN_SERVICE")
  hash=$(kube -n argocd get secret argocd-secret -o go-template='{{index .data "admin.password" | base64decode}}')
  file=$(mktemp)
  printf 'admin:%s\n' "$hash" >"$file"
  printf '%s\n' "$password" | htpasswd -vi "$file" admin >/dev/null 2>&1 && found=1 || found=0
  rm -f "$file"
  ((found)) || die "argocd after up: argocd/argocd-secret's admin password isn't Keychain's"
  pass "argocd: the admin password is Keychain's"
  want=$(app_env_from_keychain "$KEYS_APP" | kubectl create secret generic x --from-env-file=/dev/stdin \
    --dry-run=client -o json | jq -S .data)
  have=$(kube -n secret-store get secret "$KEYS_APP" -o json | jq -S .data)
  [[ "$want" == "$have" ]] || die "app keys after up: secret-store/$KEYS_APP isn't Keychain's"
  pass "app keys: secret-store/$KEYS_APP is Keychain's"
}

case "${1:-}" in
  keys) keys ;;
  before) before "${2:-}" ;;
  after) after "${2:-}" ;;
  *) echo "usage: $0 keys | before <marker> | after <marker>" >&2; exit 2 ;;
esac

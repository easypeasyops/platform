# shellcheck shell=bash
# An app's keys: kept in macOS Keychain as well as the store, so every `scripts/cluster.sh up`
# puts them back into a new cluster's store (PT-196), as scripts/lib/slack.sh does Slack's
# token. Sourced by scripts/load-app-env.sh (saves them) and scripts/cluster.sh (copies them);
# both need ROOT set.
#
# The item is the app's dotenv file, base64 (no spaces, quotes or newlines, which security -i
# would split on), in pieces: security -i reads lines of under 4 KB (a 4000-character value
# fails), and a GitHub App key alone is near that. Pieces <service>.<app>.0, .1, ... in the
# login keychain. Values only ever go through pipes, never an argument, a file or output.
# shellcheck source=scripts/lib/platform.sh
source "$(dirname "${BASH_SOURCE[0]}")/platform.sh"
APP_ENV_KEYCHAIN_SERVICE=$PLATFORM_PREFIX-app-env
APP_ENV_PIECE=3000

# Save the dotenv file $2 as app $1's keys, replacing what Keychain held for it.
app_env_to_keychain() {
  local app=$1 file=$2 b64 n i
  b64=$(base64 <"$file" | tr -d '\n')
  n=$(((${#b64} + APP_ENV_PIECE - 1) / APP_ENV_PIECE))
  for ((i = 0; i < n; i++)); do
    printf 'add-generic-password -U -a %s -s %s -w %s\n' "$USER" \
      "$APP_ENV_KEYCHAIN_SERVICE.$app.$i" "${b64:i*APP_ENV_PIECE:APP_ENV_PIECE}"
  done | security -i >/dev/null
  # A shorter file needs fewer pieces: drop the old ones past its end.
  while security delete-generic-password -s "$APP_ENV_KEYCHAIN_SERVICE.$app.$n" >/dev/null 2>&1; do
    n=$((n + 1))
  done
}

# Print app $1's dotenv from Keychain.
app_env_from_keychain() {
  local app=$1 i=0 piece b64=
  while piece=$(security find-generic-password -s "$APP_ENV_KEYCHAIN_SERVICE.$app.$i" -w 2>/dev/null); do
    b64+=$piece
    i=$((i + 1))
  done
  printf %s "$b64" | base64 -d
}

# Copy every app's keys that Keychain has into the store Secret <app>, in the cluster of kube
# context $1. The apps are those with a store (deploy/secrets/app-stores.yaml). Nothing to do
# where there is no Keychain (Linux, CI): the store keeps what was loaded by hand. Applied
# server-side under load-app-env's field manager, as that script does. The keys of the
# databases' copy (scripts/load-backup-copy.sh, PT-350) and the tools' OAuth apps
# (scripts/load-github-login.sh, PT-382) are kept and copied the same way, and so is the
# GitHub App Grafana reads GitHub with (scripts/load-grafana-github-app.sh, PT-397).
app_envs_to_store() {
  local context=$1 app
  command -v security >/dev/null || return 0
  # shellcheck disable=SC2013 # app names are single words
  for app in $(sed -nE 's/^  name: (.+)-reader$/\1/p' "$ROOT/deploy/secrets/app-stores.yaml" | sort -u) backup-copy grafana-github-app argocd-github-login grafana-github-login; do
    security find-generic-password -s "$APP_ENV_KEYCHAIN_SERVICE.$app.0" >/dev/null 2>&1 || continue
    # Before Argo CD makes the namespace, as slack_token_to_store does.
    kubectl --context "$context" create namespace secret-store --dry-run=client -o yaml \
      | kubectl --context "$context" label --local -f - -o yaml \
        pod-security.kubernetes.io/enforce=restricted \
      | kubectl --context "$context" apply --server-side --field-manager=load-app-env -f - >/dev/null
    app_env_from_keychain "$app" \
      | kubectl --context "$context" -n secret-store create secret generic "$app" \
        --from-env-file=/dev/stdin --dry-run=client -o yaml \
      | kubectl --context "$context" apply --server-side --field-manager=load-app-env \
        --force-conflicts -f - >/dev/null
    echo "app keys: $app's copied from Keychain into secret-store/$app"
  done
}

# "found" where the store has the keys of the databases' copy, else nothing.
backup_copy_in_store() {
  kubectl --context "$1" -n secret-store get secret backup-copy --ignore-not-found \
    -o go-template='{{if index .data "writer"}}found{{end}}'
}

# "found" for each tool whose OAuth app the store has: "foundfound" where it has both.
github_login_in_store() {
  local tool
  for tool in argocd grafana; do
    kubectl --context "$1" -n secret-store get secret "$tool-github-login" --ignore-not-found \
      -o go-template='{{if and (index .data "client-id") (index .data "client-secret")}}found{{end}}' || return 1
  done
}

# "found" where the store has the GitHub App Grafana's GitHub data source signs in as
# (PT-397): its ID, its installation's ID and its private key, all three.
grafana_github_in_store() {
  kubectl --context "$1" -n secret-store get secret grafana-github-app --ignore-not-found \
    -o go-template='{{if and (index .data "app-id") (index .data "installation-id") (index .data "private-key-b64")}}found{{end}}'
}

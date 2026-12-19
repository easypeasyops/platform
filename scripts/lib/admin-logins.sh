# shellcheck shell=bash
# The laptop cluster's admin logins, Grafana's and Argo CD's, and Grafana's viewer (PT-345):
# kept in macOS Keychain, so a rebuilt cluster (`down`, then `up`) keeps the same passwords
# (PT-204), as scripts/lib/slack.sh does Slack's token. Sourced by scripts/cluster.sh,
# whose `create` calls admin_logins: kind only, since a cloud's create step makes its own grafana-admin.
# A password Keychain doesn't have yet is taken from the cluster when it has one, so the
# first `up` changes no login. Values only go through pipes and variables, never an
# argument, a file or output.
# shellcheck source=scripts/lib/platform.sh
source "$(dirname "${BASH_SOURCE[0]}")/platform.sh"
GRAFANA_KEYCHAIN_SERVICE=$PLATFORM_PREFIX-grafana-admin
ARGOCD_KEYCHAIN_SERVICE=$PLATFORM_PREFIX-argocd-admin
GRAFANA_STORE_SECRET=grafana-admin # in namespace secret-store, key admin-password
# Grafana's read-only login `viewer` (PT-345): not an admin login, kept the same way.
VIEWER_KEYCHAIN_SERVICE=$PLATFORM_PREFIX-grafana-viewer
VIEWER_STORE_SECRET=grafana-viewer # in namespace secret-store, key password

# Keychain's password for service $1, or nothing.
admin_from_keychain() { security find-generic-password -s "$1" -w 2>/dev/null || true; }

# Save the password on stdin under service $1. security -i reads the command from stdin
# (the value isn't in any process's arguments) and splits it on spaces and quotes.
admin_to_keychain() {
  local service=$1 password
  read -r password
  [[ "$password" =~ ^[A-Za-z0-9_-]+$ ]] \
    || { echo "admin logins: not saved in Keychain ($service): letters, digits, - and _ only" >&2; return 1; }
  printf 'add-generic-password -U -a %s -s %s -w %s\n' "$USER" "$service" "$password" | security -i >/dev/null
}

admin_generate() {
  python3 -c 'import secrets, string
print("".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(24)))'
}

# Namespace $2 in the cluster of kube context $1, before Argo CD makes it; same label as its
# managedNamespaceMetadata, as slack_token_to_store does.
admin_namespace() {
  kubectl --context "$1" create namespace "$2" --dry-run=client -o yaml \
    | kubectl --context "$1" label --local -f - -o yaml pod-security.kubernetes.io/enforce=restricted \
    | kubectl --context "$1" apply --server-side --field-manager=admin-logins -f - >/dev/null
}

# Grafana: the store's grafana-admin, which the monitoring ExternalSecret copies. A store that
# has one keeps it (immutable: RUNBOOK, Rotate a generated secret).
admin_grafana() {
  local context=$1 stored kept=
  stored=$(kubectl --context "$context" -n secret-store get secret "$GRAFANA_STORE_SECRET" --ignore-not-found \
    -o go-template='{{with .data}}{{index . "admin-password" | base64decode}}{{end}}')
  if command -v security >/dev/null; then kept=$(admin_from_keychain "$GRAFANA_KEYCHAIN_SERVICE"); fi
  if [[ -n "$stored" ]]; then
    if [[ -z "$kept" ]] && command -v security >/dev/null; then
      printf '%s\n' "$stored" | admin_to_keychain "$GRAFANA_KEYCHAIN_SERVICE"
      echo "grafana: the store's admin password saved in Keychain ($GRAFANA_KEYCHAIN_SERVICE)"
    elif [[ -n "$kept" && "$kept" != "$stored" ]]; then
      echo "WARNING: grafana: secret-store/$GRAFANA_STORE_SECRET isn't Keychain's password; it stays until" >&2
      echo "  it is deleted (RUNBOOK, Rotate a generated secret) or the cluster is rebuilt" >&2
    fi
    return 0
  fi
  local from="from Keychain, $GRAFANA_KEYCHAIN_SERVICE"
  if [[ -z "$kept" ]]; then
    kept=$(admin_generate) from="new"
    if command -v security >/dev/null; then
      printf '%s\n' "$kept" | admin_to_keychain "$GRAFANA_KEYCHAIN_SERVICE"
      from="new, saved in Keychain as $GRAFANA_KEYCHAIN_SERVICE"
    fi
  fi
  admin_namespace "$context" secret-store
  printf %s "$kept" \
    | kubectl --context "$context" -n secret-store create secret generic "$GRAFANA_STORE_SECRET" \
      --from-file=admin-password=/dev/stdin --dry-run=client -o json \
    | jq '.immutable = true | .metadata.labels = {"app.kubernetes.io/part-of": "platform"}' \
    | kubectl --context "$context" apply --server-side --field-manager=admin-logins -f - >/dev/null
  echo "grafana: admin password ($from) in secret-store/$GRAFANA_STORE_SECRET"
}

# Argo CD: the password's bcrypt hash in argocd-secret, before Argo CD installs, so its server
# makes no argocd-initial-admin-secret. Without Keychain (Linux, CI) it still makes one.
# Written only when the hash there isn't this password's: a new one logs everyone out.
admin_argocd() {
  local context=$1 password hash current file from
  command -v security >/dev/null || return 0
  password=$(admin_from_keychain "$ARGOCD_KEYCHAIN_SERVICE")
  if [[ -z "$password" ]]; then
    password=$(kubectl --context "$context" -n argocd get secret argocd-initial-admin-secret --ignore-not-found \
      -o go-template='{{with .data}}{{index . "password" | base64decode}}{{end}}')
    from="argocd-initial-admin-secret's"
    [[ -n "$password" ]] || password=$(admin_generate) from="a new"
    printf '%s\n' "$password" | admin_to_keychain "$ARGOCD_KEYCHAIN_SERVICE"
    echo "argocd: $from admin password saved in Keychain ($ARGOCD_KEYCHAIN_SERVICE)"
  fi
  current=$(kubectl --context "$context" -n argocd get secret argocd-secret --ignore-not-found \
    -o go-template='{{with .data}}{{with index . "admin.password"}}{{base64decode .}}{{end}}{{end}}')
  if [[ -n "$current" ]]; then
    file=$(mktemp) # the hash only, never the password
    printf 'admin:%s\n' "$current" >"$file"
    if printf '%s\n' "$password" | htpasswd -vi "$file" admin >/dev/null 2>&1; then
      rm -f "$file"
      return 0
    fi
    rm -f "$file"
  fi
  hash=$(printf '%s\n' "$password" | htpasswd -niBC 10 admin | cut -d: -f2-)
  admin_namespace "$context" argocd
  kubectl --context "$context" -n argocd create secret generic argocd-secret \
    --from-literal=admin.passwordMtime="$(date -u +%Y-%m-%dT%H:%M:%SZ)" --dry-run=client -o json \
    | H="$hash" jq '.data["admin.password"] = (env.H | @base64)
        | .metadata.labels = {"app.kubernetes.io/part-of": "argocd"}' \
    | kubectl --context "$context" apply --server-side --field-manager=admin-logins --force-conflicts -f - >/dev/null
  echo "argocd: admin password (from Keychain, $ARGOCD_KEYCHAIN_SERVICE) in argocd/argocd-secret"
}

# Grafana's viewer: the store's grafana-viewer, which the monitoring ExternalSecret copies
# (deploy/secrets/grafana-viewer.yaml), and cluster.sh's platform() turns the viewer on only
# where it exists (grafana_viewer_in_store). As admin_grafana: a store that has one keeps it,
# and Keychain gets it if it has none; else Keychain's, or a new one saved there.
admin_grafana_viewer() {
  local context=$1 stored kept=
  stored=$(kubectl --context "$context" -n secret-store get secret "$VIEWER_STORE_SECRET" --ignore-not-found \
    -o go-template='{{with .data}}{{index . "password" | base64decode}}{{end}}')
  if command -v security >/dev/null; then kept=$(admin_from_keychain "$VIEWER_KEYCHAIN_SERVICE"); fi
  if [[ -n "$stored" ]]; then
    if [[ -z "$kept" ]] && command -v security >/dev/null; then
      printf '%s\n' "$stored" | admin_to_keychain "$VIEWER_KEYCHAIN_SERVICE"
      echo "grafana: the store's viewer password saved in Keychain ($VIEWER_KEYCHAIN_SERVICE)"
    elif [[ -n "$kept" && "$kept" != "$stored" ]]; then
      echo "WARNING: grafana: secret-store/$VIEWER_STORE_SECRET isn't Keychain's password; it stays until" >&2
      echo "  it is deleted (RUNBOOK, Rotate a generated secret) or the cluster is rebuilt" >&2
    fi
    return 0
  fi
  if [[ -z "$kept" ]]; then
    kept=$(admin_generate)
    if command -v security >/dev/null; then printf '%s\n' "$kept" | admin_to_keychain "$VIEWER_KEYCHAIN_SERVICE"; fi
  fi
  admin_namespace "$context" secret-store
  printf %s "$kept" \
    | kubectl --context "$context" -n secret-store create secret generic "$VIEWER_STORE_SECRET" \
      --from-file=password=/dev/stdin --dry-run=client -o json \
    | jq '.immutable = true | .metadata.labels = {"app.kubernetes.io/part-of": "platform"}' \
    | kubectl --context "$context" apply --server-side --field-manager=admin-logins -f - >/dev/null
  echo "grafana: viewer password (Keychain's $VIEWER_KEYCHAIN_SERVICE) in secret-store/$VIEWER_STORE_SECRET"
}

# "found" where the store has the viewer's password, else nothing.
grafana_viewer_in_store() {
  kubectl --context "$1" -n secret-store get secret "$VIEWER_STORE_SECRET" --ignore-not-found \
    -o go-template='{{if index .data "password"}}found{{end}}'
}

admin_logins() {
  admin_grafana "$1"
  admin_grafana_viewer "$1"
  admin_argocd "$1"
}

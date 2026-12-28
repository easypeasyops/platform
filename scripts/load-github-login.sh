#!/usr/bin/env bash
# Save one tool's GitHub OAuth app (its client ID and a client secret) in macOS Keychain
# (PT-382; docs/RUNBOOK.md, Signing in to the tools). The next `scripts/cluster.sh up` copies
# them into the platform's store and, once it has both tools', turns the GitHub login on.
#
#   scripts/load-github-login.sh argocd
#   scripts/load-github-login.sh grafana
#
# It asks for both; the secret isn't shown. Run again to replace them. Neither is ever in an
# argument, a file or output.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/lib/app-env.sh
source "$ROOT/scripts/lib/app-env.sh"

die() { echo "load-github-login: $*" >&2; exit 1; }

tool=${1:-}
[[ $# == 1 && ($tool == argocd || $tool == grafana) ]] || die "usage: load-github-login.sh argocd|grafana"
command -v security >/dev/null || die "needs macOS Keychain (security)"

read -rp "$tool's OAuth app, Client ID: " id
read -rsp "$tool's OAuth app, client secret (not shown): " secret
echo
# One line each, as the store's dotenv takes them, and never the secret as the ID, which the
# browser shows: GitHub's client IDs are 20 characters, its secrets 40.
# The number in the app's page address isn't one: GitHub answers the sign-in with a 404.
[[ $id =~ ^[A-Za-z0-9._-]{1,39}$ && ! $id =~ ^[0-9]+$ ]] \
  || die "that isn't a client ID (the app's page shows it, as Client ID; not the number in the page's address); Keychain is unchanged"
[[ $secret =~ ^[A-Za-z0-9_-]{40,}$ ]] || die "that isn't a client secret; Keychain is unchanged"

app_env_to_keychain "$tool-github-login" <(printf 'client-id=%s\nclient-secret=%s\n' "$id" "$secret")
echo "load-github-login: saved in Keychain ($APP_ENV_KEYCHAIN_SERVICE.$tool-github-login.*)"
echo "load-github-login: scripts/cluster.sh up copies it into the store; with both tools' there, the login is on"

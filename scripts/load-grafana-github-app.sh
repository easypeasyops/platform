#!/usr/bin/env bash
# Save the GitHub App that Grafana's GitHub data source signs in as (its App ID, its
# installation's ID and its private key) in macOS Keychain (PT-397; docs/RUNBOOK.md, GitHub
# in Grafana). The next `scripts/cluster.sh up` copies them into the platform's store and
# turns the data source on.
#
#   scripts/load-grafana-github-app.sh <file.pem>
#
# It asks for the two IDs. Run again to replace them. The key is never in an argument or
# output.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/lib/app-env.sh
source "$ROOT/scripts/lib/app-env.sh"

die() { echo "load-grafana-github-app: $*" >&2; exit 1; }

[[ $# == 1 ]] || die "usage: load-grafana-github-app.sh <file.pem>"
[[ -f $1 ]] || die "no such file: $1"
command -v security >/dev/null || die "needs macOS Keychain (security)"
[[ $(<"$1") == "-----BEGIN "*"PRIVATE KEY-----"* ]] || die "no PEM private key in $1; Keychain is unchanged"

read -rp "The GitHub App's App ID: " id
read -rp "Its installation ID on the org (the number ending the installation page's address): " installation
[[ $id =~ ^[0-9]+$ ]] || die "that isn't an App ID (a number); Keychain is unchanged"
[[ $installation =~ ^[0-9]+$ ]] || die "that isn't an installation ID (a number); Keychain is unchanged"

# One line each, as the store's dotenv takes them: the key as base64.
app_env_to_keychain grafana-github-app \
  <(printf 'app-id=%s\ninstallation-id=%s\nprivate-key-b64=%s\n' "$id" "$installation" "$(base64 <"$1" | tr -d '\n')")
echo "load-grafana-github-app: saved in Keychain ($APP_ENV_KEYCHAIN_SERVICE.grafana-github-app.*)"
echo "load-grafana-github-app: scripts/cluster.sh up copies it into the store and turns the data source on"

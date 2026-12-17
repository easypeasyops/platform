#!/usr/bin/env bash
# A new app's first deploy on a cloud run (PT-305): new-app.py makes a throwaway app as a
# new app's first two steps do (create, staging), Argo CD deploys it from the env file
# new-app.py wrote, and it must be Synced, Healthy and answering through the front door.
# The nightly's new-app job does the same on kind (PT-209); the onboarding e2e proves the
# GitHub and Slack side (PT-291). On the current kube context, from the run's checkout:
#
#   GH_TOKEN=<a read token> scripts/cloud-new-app.sh
#
# --local, so nothing on GitHub changes: no repo, push, tag or PR. Without a repo of its
# own, two things can't be the app's own:
#   - its image. A cloud node can't be handed a local build, and the admission policies
#     admit only ghcr.io/<org>/<repo>/<app> released by <repo>'s release.yml at an <app>/v*
#     tag. So the app is named app-template, in the repo app-template: its image is the
#     template's newest app-template/v* release.
#   - where its values are read. Argo CD reads them from the app's repo; here they go inline
#     (valuesObject), the files the env file lists merged in its order, under the cluster's
#     own values. The rest of its Application is the apps ApplicationSet's, as the cluster
#     has it, filled in for the env file.
# The app reads no keys, so it gets no store. The teardown's drain deletes its namespace
# with every app's.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# kube, e2e_diagnostics, pass, die, platform_config
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"

APP=app-template ENV=staging NS=app-template-staging
ORG=$(platform_config github.org)
CHECKOUT=${RUNNER_TEMP:-$(mktemp -d)}/$APP # the app's local repo
ENV_FILE=$ROOT/apps/$APP/envs/$ENV.yaml    # what new-app.py staging writes

diagnostics() {
  [[ $? -ne 0 ]] || return 0
  echo "--- argocd/$NS ---"
  kubectl -n argocd get application "$NS" -o json | jq '.status | {sync: .sync.status,
    health: .health.status, conditions, operation: .operationState.message}' || true
  e2e_diagnostics "$NS" "$APP" || true
  # A failed app goes, its Application first (no finalizer: its objects stay, and Argo CD
  # can't sync them back into a namespace being deleted), so it can't hold up a later drill
  # (PT-316).
  if [[ -n $APPLIED ]]; then
    kubectl -n argocd delete application "$NS" --ignore-not-found --wait=false >/dev/null || true
    kubectl delete namespace "$NS" --ignore-not-found --wait=false >/dev/null || true
  fi
}
APPLIED="" # its Application, once applied
trap diagnostics EXIT

# until_ok <seconds> <what> <command...>: the command, every 10 s until it succeeds.
until_ok() {
  local end=$((SECONDS + $1)) what=$2
  shift 2
  until "$@" >/dev/null 2>&1; do
    ((SECONDS < end)) || die "$what"
    sleep 10
  done
}

# ------------------------------------------------------------------ new-app.py
[[ ! -e "$ENV_FILE" ]] || die "apps/$APP/envs/$ENV.yaml exists: the platform runs $APP, no throwaway"
uv run --script "$ROOT/scripts/new-app.py" create "$APP" --lang python --local --dir "$CHECKOUT"
uv run --script "$ROOT/scripts/new-app.py" staging "$APP" --local --dir "$CHECKOUT"

tag=$(gh release list -R "$ORG/$APP" --json tagName --jq "[.[].tagName | select(startswith(\"$APP/v\"))][0] // empty")
[[ -n "$tag" ]] || die "$ORG/$APP has no $APP/v* release: no image the policies admit"
digest=$(gh release view "$tag" -R "$ORG/$APP" --json body --jq .body | grep -oE 'sha256:[0-9a-f]{64}' | head -1)
[[ -n "$digest" ]] || die "$tag's notes have no image digest"

# ------------------------------------------------------------------ its Application
appset=$(kube -n argocd get applicationset apps -o json)
# The cluster's values, which the platform chart writes into the template patch as JSON:
# one line, or with appValues one per `if eq "<app>-<env>"` branch and, when the cluster
# has values of its own, an `else` (apps.yaml).
# The line Argo CD would take for $NS: its own branch, else the `else`, else the bare line.
over=$(jq -r .spec.templatePatch <<<"$appset" | awk -v key="$NS" '
  /\{\{-? *(if|else if) eq / { cond = 1; pick = !taken && index($0, "\"" key "\"") > 0; next }
  /\{\{-? *else *-?\}\}/ { pick = !taken; next }
  /\{\{-? *end *-?\}\}/ { cond = 0; next }
  sub(/^ *valuesObject: /, "") && !taken && (!cond || pick) { print; taken = 1 }')
over=${over:-'{}'} over=${over//'{{ .app }}'/$APP} over=${over//'{{ .env }}'/$ENV}
jq -e 'type == "object"' <<<"$over" >/dev/null 2>&1 ||
  die "the apps ApplicationSet's valuesObject for $NS isn't one JSON object: $over"
files=()
while read -r f; do files+=("$CHECKOUT/$f"); done < <(yq -r '.values.files[]' "$ENV_FILE")
# shellcheck disable=SC2016 # yq's own $f
values=$(yq -o json ea '. as $f ireduce ({}; . * $f)' "${files[@]}" \
  | jq --arg d "$digest" --argjson over "$over" '.image.digest = $d | . * $over')

application=$(jq --arg app "$APP" --arg env "$ENV" --argjson values "$values" \
  --arg chart "oci://ghcr.io/$ORG/charts/service" --arg digest "$(yq -r .chart.digest "$ENV_FILE")" \
  --arg platform "https://github.com/$ORG/$(platform_config github.repo).git" \
  --arg revision "$(git -C "$ROOT" rev-parse HEAD)" '
  .spec.template
  | walk(if type == "string" then gsub("\\{\\{ \\.app \\}\\}"; $app) | gsub("\\{\\{ \\.env \\}\\}"; $env) else . end)
  | if tostring | test("\\{\\{") then error("a template field this script can'\''t fill: \(tostring)") else . end
  | {apiVersion: "argoproj.io/v1alpha1", kind: "Application",
     metadata: (.metadata + {namespace: "argocd"}),
     spec: (.spec + {sources: [
       {repoURL: $chart, targetRevision: $digest, path: ".",
        helm: {releaseName: $app, valuesObject: $values}},
       {repoURL: $platform, targetRevision: $revision, path: "deploy/app-namespace"}]})}' <<<"$appset")

kube apply -f "$ROOT/apps/$APP/project.yaml" >/dev/null
kube apply -f - <<<"$application" >/dev/null
APPLIED=1
echo "Application $NS: service chart $(yq -r .chart.version "$ENV_FILE"), image $tag ($digest)"

# ------------------------------------------------------------------ the checks
synced_healthy() {
  [[ "$(kube -n argocd get application "$NS" \
    -o jsonpath='{.status.sync.status}/{.status.health.status}')" == Synced/Healthy ]]
}
until_ok 480 "$NS isn't Synced and Healthy after 480s" synced_healthy
pass "Application $NS: Synced, Healthy"

ip=$(kube -n gateway get gateway front-door -o jsonpath='{.status.addresses[0].value}')
host=$(yq -r '.gateway.hostnames[0]' "$CHECKOUT/apps/$APP/deploy/envs/$ENV.yaml")
answers() { [[ "$(curl -s -o /dev/null -m 10 -w '%{http_code}' -H "Host: $host" "http://$ip/")" == 200 ]]; }
until_ok 120 "http://$host/ through the front door at $ip: no 200 after 120s" answers
pass "http://$host/ through the front door at $ip: 200 $(curl -s -m 10 -H "Host: $host" "http://$ip/" | head -c 200)"

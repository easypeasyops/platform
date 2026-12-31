#!/usr/bin/env bash
# Local Kubernetes for shortly: one kind cluster, two namespaces (staging, prod), each with
# its own database — the shape of real environments, on a laptop.
#
#   scripts/cluster.sh up              # idempotent: create, then install
#   scripts/cluster.sh create          # the kind cluster, its load balancer and its front
#                                       # door, nothing on it
#   scripts/cluster.sh install         # the platform and the apps, on the current kube
#                                       # context: any cluster, not only kind
#   CONTEXT=<name> scripts/cluster.sh install # on that context (it becomes the current one)
#   MONITORING=0 scripts/cluster.sh up # skip kube-prometheus-stack, node-exporter, VictoriaLogs and the log collector (saves ~1 GB of RAM)
#   POLICIES=0 scripts/cluster.sh up   # skip Kyverno and the admission policies
#   BACKUPS=0 scripts/cluster.sh up    # skip the backup bucket (the databases can't archive)
#   TRACES=1 scripts/cluster.sh up     # add the traces path: an OpenTelemetry collector,
#                                       # Tempo and its Grafana data source (PT-174). Off
#                                       # by default: the laptop has no memory for it (CI
#                                       # and the cloud run turn it on)
#   SLACK=0 scripts/cluster.sh up      # alerts stay in Alertmanager. With Slack on (the
#                                       # default, with monitoring), no bot token in Keychain
#                                       # or the store is an error: `up` brings up the rest,
#                                       # then exits non-zero (RUNBOOK, Slack alerts)
#   ARGOCD_APPS=0 scripts/cluster.sh up # don't let Argo CD manage the app (CI: the e2e
#                                       # deploys with deploy.sh instead)
#   APPS="dbcanary" scripts/cluster.sh up # Argo CD deploys only these apps, not every
#                                       # folder in apps/ (kind only; the nightly's restore
#                                       # drill, PT-170). Unset: all of them
#   PLATFORM_REVISION=<sha> scripts/cluster.sh up # the platform from that commit, not main
#   FRONT_DOOR=0 scripts/cluster.sh up  # no forwarders on the laptop's ports 8080 and 8090
#                                       # (create's knob)
#   PROFILE=<name> scripts/cluster.sh install # the cluster's values over kind's, from
#                                       # deploy/profiles/<name>/ (gke: a create step's
#                                       # cluster; DESIGN, Profiles). Unset: kind's alone
#   CLUSTER_OUTPUTS=<file> scripts/cluster.sh install # what the cluster's create step
#                                       # handed over (`terraform output -json`), as the
#                                       # root's `cluster` values (DESIGN, Cluster contract).
#                                       # Unset on kind
#   STAGING_REPLICAS=1 scripts/cluster.sh install # shortly-staging's app replicas over the
#                                       # profile's appValues, as a root parameter: nothing
#                                       # committed (a cloud run's dispatch, PT-316). Unset: the profile's
#   WAIT_SCALE=2 scripts/cluster.sh install # every Argo CD wait twice as long: a new
#                                       # cloud control plane that is still growing (the
#                                       # GKE run). Unset: 1
#   ARGOCD_HELM=1 scripts/cluster.sh install # re-install Argo CD with Helm though it
#                                       # manages itself: when a change broke it (RUNBOOK,
#                                       # Argo CD broke itself)
#   scripts/cluster.sh wake            # after the laptop slept: restart the CronJob
#                                       # scheduler, so the cleanup CronJob runs on time
#   scripts/cluster.sh down            # keeps the backup bucket's volume, and its backups
#   scripts/cluster.sh down --purge-backups # and deletes them
#
# What runs where:
#   - Argo CD: bootstrapped here once (no Helm release, PT-147); then its own `argocd` Application (in the
#     platform chart) owns it, from the same pin and values file, like the rest.
#   - The platform (Envoy Gateway and the Gateway, Argo Rollouts, metrics-server,
#     kube-prometheus-stack, node-exporter, VictoriaLogs and its log collector, Kyverno and its policies, the backup bucket, the tool routes):
#     Argo CD, from deploy/argocd/platform/ (app-of-apps). A merged change to it reaches the
#     cluster within a minute; this script only applies the root and waits for it.
#   - The platform's secrets: External Secrets, from the secret store (deploy/secrets/),
#     where each is generated once (platform plan 4.1). Nothing here makes them.
#   - The apps: Argo CD, from this repo's apps root (deploy/argocd/apps-root.yaml): its
#     ApplicationSet generates one Application per apps/<app>/envs/<env>.yaml, rendering
#     the service chart with values from the app's repo (shortly: <org>/links).
#     Each Application creates its namespace (restricted Pod Security) and applies its
#     baseline (deploy/app-namespace/: default-deny); the app's database comes with it (the
#     service chart's database.cluster, CloudNativePG). Nothing here makes either, except
#     on kind a database whose backups are in the bucket: `up` creates it from them first
#     (bucket_restore_databases, PT-186), and Argo CD adopts it.
set -euo pipefail

CLUSTER=shortly
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# ENVS: the environments, whose old Applications take_over_apps() hands over
# shellcheck source=scripts/lib/namespaces.sh
source "$ROOT/scripts/lib/namespaces.sh"
# Slack's bot token, copied from Keychain into the store by platform()
# shellcheck source=scripts/lib/slack.sh
source "$ROOT/scripts/lib/slack.sh"
# The apps' keys, copied from Keychain into the store by platform() (PT-196)
# shellcheck source=scripts/lib/app-env.sh
source "$ROOT/scripts/lib/app-env.sh"
# The backup bucket outside the cluster: create starts it, down keeps its volume (PT-45)
# shellcheck source=scripts/lib/bucket.sh
source "$ROOT/scripts/lib/bucket.sh"
# Grafana's and Argo CD's admin passwords, kept in Keychain across rebuilds: create (PT-204)
# shellcheck source=scripts/lib/admin-logins.sh
source "$ROOT/scripts/lib/admin-logins.sh"
# One run at a time: up, create, install, wake and down take it (PT-308)
# shellcheck source=scripts/lib/cluster-lock.sh
source "$ROOT/scripts/lib/cluster-lock.sh"
# The org and repo the cluster pulls from and admits (platform.yaml, PT-275)
# shellcheck source=scripts/lib/platform-config.sh
source "$ROOT/scripts/lib/platform-config.sh"
GITHUB_ORG=$(platform_config github.org)
PLATFORM_REPO_URL="https://github.com/$GITHUB_ORG/$(platform_config github.repo).git"
# The GitHub team that is admin in Argo CD and Grafana (PT-382)
GITHUB_ADMIN_TEAM=$(platform_config github.adminTeam)
# The GitHub App that posts staging's status (PT-353)
STAGING_APP=$(platform_config stagingStatus.app)
STAGING_APP_ID=$(platform_config stagingStatus.appId)
STAGING_INSTALLATION_ID=$(platform_config stagingStatus.installationId)
# Argo CD: deploys the platform and the app from git. Pinned by version and digest beside
# the platform's other chart pins (deploy/argocd/platform/values.yaml, charts.argocd, which
# Renovate bumps): the tag says what it is, the digest that it can't change.
read -r ARGOCD_CHART ARGOCD_VERSION ARGOCD_DIGEST < <(awk '
  /^charts:/ { charts = 1 }
  charts && /^  argocd:/ { pin = 1; next }
  pin && $1 == "repo:" { repo = $2 }
  pin && $1 == "version:" { version = $2 }
  pin && $1 == "digest:" { print repo, version, $2; exit }' "$ROOT/deploy/argocd/platform/values.yaml")
# The front door: one tiny socat container per port, beside the kind node, forwarding the
# laptop's 127.0.0.1:<host> to the Gateway's load balancer (below), as a cloud's DNS name
# points at its load balancer's address. On macOS the kind network can't be reached from
# the laptop, and cloud-provider-kind publishes a load balancer only on random host ports:
# these give it fixed ones. They reach it by its container's name, which cloud-provider-kind
# derives from the Service (kindccm- and a hash of cluster/namespace/name) and Docker's DNS
# resolves on each connection, so they outlive a new load balancer with a new address.
# A port-forward dies with its terminal, the laptop's sleep or the pod it pinned; these
# restart with Docker and outlive every release.
FRONT_DOOR_IMAGE=docker.io/alpine/socat:1.8.1.3@sha256:22d77becaeeea8ef56b8c4bb2312323acafe85354be6a85714ff5050e3537842
FRONT_DOOR_SERVICE=envoy-gateway-system/front-door # the proxies' Service (deploy/kind/gateway/gateway.yaml)
FRONT_DOOR_PORTS=("8080:80" "8090:8081") # host:Service port, users (http) and dev tools (tools)
# The cluster's LoadBalancer implementation, as a cloud has one: kubernetes-sigs'
# cloud-provider-kind, a container beside the node that gives each LoadBalancer Service an
# address on the kind network, served by an Envoy container of its own (kindccm-*). It
# drives Docker through the socket, as kind does. Its Gateway API and Ingress controllers
# are off: Envoy Gateway is the platform's, and owns the Gateway API CRDs.
LOAD_BALANCER=$CLUSTER-cloud-provider-kind
LOAD_BALANCER_IMAGE=registry.k8s.io/cloud-provider-kind/cloud-controller-manager:v0.12.0@sha256:1b97632e5dfec8f83c7e970cf18cedb9e6b707e272011d712cabf6ab59d323c9
# Releases scripts/cluster.sh installs (or used to) with Helm, now Argo CD's
# (namespace/release): their Helm records are removed once Argo CD has adopted the
# resources. Argo CD's own (argocd/argocd) is there only after ARGOCD_HELM=1, or on a
# cluster bootstrapped before PT-147.
HELM_RELEASES=(monitoring/monitoring kyverno/kyverno envoy-gateway-system/eg argo-rollouts/argo-rollouts argocd/argocd)

on() { [[ "${!1:-1}" != 0 ]]; } # on MONITORING: the knob is unset or anything but 0
bool() { if on "$1"; then echo true; else echo false; fi; }
SLACK_MISSING=0 # set by platform(): Slack on, but no bot token anywhere
STAGING_OFF=0 # set by platform(): monitoring on, but no staging-status App key in the store

up() {
  create
  CONTEXT="kind-$CLUSTER" install
}

# What only kind needs: the cluster itself, its LoadBalancer implementation, the
# forwarders to the laptop's ports, the backup bucket beside it (with its keys in the
# store), as a cloud's create step makes its bucket, the admin logins from Keychain, as
# a cloud's makes Grafana's, and the staging-status App's key. Nothing else on the cluster.
create() {
  if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
    kind create cluster --config "$ROOT/deploy/kind/cluster.yaml" --wait 120s
  fi
  kubectl config use-context "kind-$CLUSTER" >/dev/null
  load_balancer
  if on FRONT_DOOR; then front_door; fi
  if on BACKUPS; then bucket_up "kind-$CLUSTER"; fi
  admin_logins "kind-$CLUSTER"
  staging_key_restore "kind-$CLUSTER" # after admin_logins, which makes the namespace
}

# The platform and the apps, on any cluster: the kube context CONTEXT, or the current one.
# Nothing here names kind.
install() {
  CONTEXT=${CONTEXT:-$(kubectl config current-context)}
  kubectl config use-context "$CONTEXT" >/dev/null
  trap 'applications_report; startup_report' EXIT # on success and on failure
  # Before any pod that names one, Argo CD's first; the `priority-classes` child keeps them
  # from git between installs.
  apply_retry "priority classes" -f "$ROOT/deploy/platform/priority-classes/priority-classes.yaml"
  # The platform's CRDs are created while Argo CD installs, and waited for before the first
  # Application: Argo CD's controller reads a cluster only once an Application targets it
  # (v3.2, controller/cache/cache.go: isClusterHasApps, getSyncedCluster). On GKE the CRDs
  # took 141 s and Argo CD's install 67 s, one after the other (PT-148, run 47031145630).
  # Only before Argo CD is installed: on a cluster that has it, its controller is already
  # watching and nothing here would help.
  local crds="" t
  if ! kubectl -n argocd get statefulset argocd-application-controller >/dev/null 2>&1; then
    precreate_crds &
    crds=$!
  fi
  install_argocd
  if [[ -n "$crds" ]]; then
    t=$SECONDS
    wait "$crds" # its failure fails the install
    echo "crds: the install waited $((SECONDS - t))s for them after Argo CD was ready"
  fi
  # Where the platform chart renders the apps' ApplicationSet (apps_in_chart), the apps root
  # brings only the apps' AppProjects, and before the platform: the ApplicationSet refuses
  # to generate an Application whose project doesn't exist yet.
  if apps_in_chart; then
    apply_retry "apps: project" -f "$APPS_ROOT/apps-project.yaml"
    kubectl create -f "$APPS_ROOT/apps-root.yaml" --dry-run=client -o json \
      | jq '.spec.source.directory.include = "*/project.yaml"' \
      | apply_retry "apps: root" --server-side --field-manager=cluster-sh --force-conflicts -f -
  fi
  platform
  argocd_first_sync_report # before refresh_argocd_api_list, which may restart the controller
  refresh_argocd_api_list
  take_over_from_helm

  echo "cluster ready"

  # Last: from here on, git decides what runs. Each app's Application creates its namespace
  # (apps/applicationset.yaml). With ARGOCD_APPS=0 nothing does: whatever deploys the app
  # makes it (links' e2e does, as the ApplicationSet would).
  if on ARGOCD_APPS; then
    # A rebuilt cluster's databases come back from the bucket before their Applications
    # create them empty (PT-186). Only where cluster.sh runs the bucket (kind): elsewhere
    # it returns at once.
    if on BACKUPS; then
      # shellcheck disable=SC2046 # one env file per word, as app_env_files lists them
      bucket_restore_databases $(app_env_files)
    fi
    take_over_apps
    if [[ -n "${APPS:-}" ]]; then
      apps_only
    elif ! apps_in_chart; then
      apply_retry "apps: root" -f "$APPS_ROOT/apps-project.yaml" -f "$APPS_ROOT/apps-root.yaml"
    fi
    for f in $(app_env_files); do # one Application per file: <app>-<env>
      # An environment that is off (enabled: false, PT-126) with a database shows Suspended:
      # the hibernated Cluster's health.
      wait_synced "$(basename "$(dirname "$(dirname "$f")")")-$(basename "$f" .yaml)" 300 \
        "$(grep -qx 'enabled: false' "$f" && echo Synced/Suspended)"
    done
    kubectl -n argocd get applications
    check_canary_analysis
  fi

  if ((STAGING_OFF)); then staging_poster_off; fi
  # Last of all, so everything else is up: Slack on without its token is an error.
  if ((SLACK_MISSING)); then
    slack_token_missing
    exit 1
  fi
}

# The env files of the apps Argo CD deploys here: APPS's, else every app's.
app_env_files() {
  local app
  if [[ -z "${APPS:-}" ]]; then
    ls "$ROOT"/apps/*/envs/*.yaml
    return
  fi
  for app in $APPS; do ls "$ROOT/apps/$app"/envs/*.yaml; done
}

# APPS set: what the apps root would apply, without it (it would sync git's whole list back),
# its ApplicationSet reading only these apps' env files.
apps_only() {
  local app paths=()
  [[ -z "${CLUSTER_OUTPUTS:-}" ]] || { echo "APPS is for kind: a create step's cluster deploys every app" >&2; return 1; }
  for app in $APPS; do
    [[ -f "$ROOT/apps/$app/project.yaml" ]] || { echo "APPS: no apps/$app/project.yaml" >&2; return 1; }
    paths+=("apps/$app/envs/*.yaml")
  done
  kubectl apply -f "$APPS_ROOT/apps-project.yaml" >/dev/null
  for app in $APPS; do kubectl apply -f "$ROOT/apps/$app/project.yaml" >/dev/null; done
  # The generator's one files entry, apps/*/envs/*.yaml, becomes one entry per app.
  grep -q '^          - path: apps/\*/envs/\*\.yaml$' "$ROOT/apps/applicationset.yaml" \
    || { echo "apps/applicationset.yaml: no 'path: apps/*/envs/*.yaml' entry to narrow" >&2; return 1; }
  awk -v paths="${paths[*]}" '
    $0 == "          - path: apps/*/envs/*.yaml" {
      n = split(paths, p, " "); for (i = 1; i <= n; i++) print "          - path: " p[i]; next
    }
    { print }' "$ROOT/apps/applicationset.yaml" | kubectl apply -f - >/dev/null
  echo "Argo CD deploys only: $APPS"
}

# Whether the platform chart renders the apps' ApplicationSet (components.apps), so the
# cluster's own values (CLUSTER_OUTPUTS: its bucket, its API server) reach every app: where
# a create step handed outputs and Argo CD deploys the apps. Elsewhere (kind, the laptop)
# the apps root applies apps/applicationset.yaml, as before (PT-119).
apps_in_chart() { [[ -n "${CLUSTER_OUTPUTS:-}" ]] && on ARGOCD_APPS; }

# The platform root's Helm parameters (a JSON list, as the Application takes them): what git
# can't know, the node's architecture, which commit to deploy, and which components this
# cluster wants; and platform.yaml's org and this repo's URL, which the chart pulls from and
# admits (PT-275). components.slack is the first argument (platform() decides it). components.argocd:
# Argo CD manages its own install from here on (PT-109).
root_params() {
  local arch params
  arch=$(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}')
  params=$(printf '[{"name":"arch","value":"%s"},{"name":"revision","value":"%s"},{"name":"components.monitoring","value":"%s"},{"name":"components.slack","value":"%s"},{"name":"components.policies","value":"%s"},{"name":"components.backups","value":"%s"},{"name":"components.argocd","value":"true"}]' \
    "$arch" "${PLATFORM_REVISION:-main}" "$(bool MONITORING)" "$1" "$(bool POLICIES)" "$(bool BACKUPS)")
  # Strings whatever they look like (forceString; --set-string in precreate_crds).
  params=$(jq -c --arg org "$GITHUB_ORG" --arg url "$PLATFORM_REPO_URL" \
    '. + [{name: "org", value: $org, forceString: true}, {name: "repoURL", value: $url, forceString: true}]' <<<"$params")
  if apps_in_chart; then params=${params%]}',{"name":"components.apps","value":"true"}]'; fi
  # Off unless asked for, unlike the others, and then left out: the laptop's root keeps the
  # parameters it had.
  if [[ "${TRACES:-0}" != 0 ]]; then params=${params%]}',{"name":"components.traces","value":"true"}]'; fi
  # The second argument (platform() decides it from the store, PT-345); left out when false.
  if [[ "${2:-false}" == true ]]; then params=${params%]}',{"name":"components.grafanaViewer","value":"true"}]'; fi
  # The third (platform() decides it from the store too, PT-353). One `if` line, as below.
  if [[ "${3:-false}" == true ]]; then params=${params%]}',{"name":"components.stagingStatus","value":"true"},{"name":"stagingStatus.app","value":"'"$STAGING_APP"'","forceString":true},{"name":"stagingStatus.appId","value":"'"$STAGING_APP_ID"'","forceString":true},{"name":"stagingStatus.installationId","value":"'"$STAGING_INSTALLATION_ID"'","forceString":true}]'; fi
  # The fourth, the same way (PT-350).
  if [[ "${4:-false}" == true ]]; then params=${params%]}',{"name":"components.backupCopy","value":"true"}]'; fi
  # The fifth, the same way (PT-382).
  if [[ "${5:-false}" == true ]]; then params=${params%]}',{"name":"components.githubLogin","value":"true"},{"name":"githubLogin.adminTeam","value":"'"$GITHUB_ADMIN_TEAM"'","forceString":true}]'; fi
  # The sixth, the same way (PT-397).
  if [[ "${6:-false}" == true ]]; then params=${params%]}',{"name":"components.grafanaGithub","value":"true"}]'; fi
  # Not forceString: --set, so the service chart gets an integer. A parameter beats the
  # profile's value file, and Helm merges it into the profile's appValues (PT-316). One
  # `if` line: gen_bootstrap_expected.py reads it as optional.
  if [[ -n "${STAGING_REPLICAS:-}" ]]; then params=${params%]}',{"name":"appValues.shortly-staging.replicaCount","value":"'"$STAGING_REPLICAS"'"}]'; fi
  echo "$params"
}

# Create the platform's CRDs before Argo CD's application controller first reads the
# cluster, so it finds them already there (PT-144). The controller handles each CRD event it sees one at a time,
# holding its cache lock: a full discovery and a reload of the API server's whole OpenAPI
# document (15 MB with the platform's CRDs) per event (gitops-engine v3.5.6,
# pkg/cache/cluster.go, watchEvents; argoproj/argo-cd#21079). Created as Argo CD synced, the
# ~100 CRDs made 316 events (each is added, has its names accepted, is established), worked
# through back to back at about 1 s each; every comparison waited on that lock for its live
# state (up to 7.7 s), and the CRDs showed OutOfSync or Progressing for minutes after the
# API server had them: about 4 minutes of a kind e2e's root sync, more on GKE (diagnostic
# runs 46798313711 and 46805290345). Created here, they are in the controller's first list:
# no events.
# What gets created is what Argo CD will apply: the root chart rendered as the root
# Application renders it (root_params, its value files), then each child that deploys a
# chart rendered with its own release name, namespace and value files (the profile's over
# them, where there is one), keeping only the CRDs. Applied server-side as Argo CD's own
# field manager, so its first sync of an identical CRD changes nothing and makes no event.
# Only CRDs not there yet; install runs this beside Argo CD's install, and only before
# Argo CD is installed. Argo CD's own CRDs come with its install. Without yq
# (scripts/install-prereqs.sh), or if a chart won't render, Argo CD creates those CRDs as
# before, minutes slower.
apply_retry() {
  # kubectl apply with the arguments after $1, tried again up to 3 times when the API server
  # didn't answer kubectl (PT-236): on a new EKS control plane the read of /openapi/v2 that
  # kubectl's validation does first timed out (CRD batches, runs 48477485409, 48900122890;
  # Argo CD's bootstrap, run 49922792110, PT-315), with the server fine. Any other error
  # fails at once. $1 names the apply in the retry line. With -f -, stdin is read once and
  # given to each try. Its output is kubectl's stderr only (warnings, errors).
  local what=$1 out try input=""
  shift
  if [[ " $* " == *" -f - "* ]]; then input=$(cat); fi
  for try in 1 2 3 4; do
    if out=$(kubectl apply "$@" 2>&1 >/dev/null <<<"$input"); then
      if [[ -n "$out" ]]; then echo "$out" >&2; fi
      return 0
    fi
    if ((try == 4)) || ! grep -qE 'openapi/v2|Client\.Timeout|i/o timeout|TLS handshake timeout|connection refused|connection reset' <<<"$out"; then
      echo "$out" >&2
      return 1
    fi
    echo "$what try $try: the API server didn't answer, again in $((try * 5)) s: $(head -1 <<<"$out")" >&2
    sleep $((try * 5))
  done
}

precreate_crds() {
  local tmp root_args=() p kube_version children=0 pids=() pid made t=$SECONDS phases=() i pending
  if ! command -v yq >/dev/null; then
    echo "crds: not created ahead (no yq): Argo CD creates them as it syncs, minutes slower"
    return 0
  fi
  tmp=$(mktemp -d)
  root_args=(--values "$ROOT/apps/front-door-probes.yaml")
  if [[ -n "${PROFILE:-}" ]]; then
    root_args+=(--values "$ROOT/deploy/profiles/$PROFILE/platform.yaml" --set "profile=$PROFILE")
  fi
  if [[ -n "${CLUSTER_OUTPUTS:-}" ]]; then
    jq '{cluster: with_entries(.value = .value.value)}' "$CLUSTER_OUTPUTS" >"$tmp/cluster.json"
    root_args+=(--values "$tmp/cluster.json")
  fi
  while read -r flag p; do root_args+=("$flag" "$p"); done < <(root_params false \
    | jq -r '.[] | (if .forceString then "--set-string" else "--set" end) + " " + .name + "=" + .value')
  helm template platform "$ROOT/deploy/argocd/platform" --namespace argocd "${root_args[@]}" >"$tmp/root.yaml"
  phases+=("root $((SECONDS - t))s"); t=$SECONDS
  kube_version=$(kubectl version -o json | jq -r .serverVersion.gitVersion | grep -oE '^v[0-9]+\.[0-9]+\.[0-9]+')
  phases+=("version $((SECONDS - t))s"); t=$SECONDS
  # One line per child: name, release, namespace, chart@digest, version (the comment after
  # the digest), then its value files.
  while read -r name release ns chart version files; do
    local args=(--namespace "$ns" --include-crds --kube-version "$kube_version")
    for p in $files; do [[ -f "$ROOT/${p#\$values/}" ]] && args+=(--values "$ROOT/${p#\$values/}"); done
    yq -N -o=json "select(.metadata.name == \"$name\") | .spec.sources[0].helm.valuesObject // {}" "$tmp/root.yaml" >"$tmp/$name.values.json"
    args+=(--values "$tmp/$name.values.json")
    ( helm template "$release" "$chart" --version "$version" "${args[@]}" 2>"$tmp/$name.err" \
        | yq -N -o=json -I=0 'select(.kind == "CustomResourceDefinition")' >"$tmp/$name.crds" \
        || echo "crds: $name's chart didn't render, Argo CD creates its CRDs: $(head -c 300 "$tmp/$name.err")" ) &
    pids+=("$!")
    children=$((children + 1))
  done < <(yq -N -r 'select(.kind == "Application" and .metadata.name != "argocd" and .spec.sources[0].helm != null)
    | .metadata.name + " " + .spec.sources[0].helm.releaseName + " " + .spec.destination.namespace + " "
      + .spec.sources[0].repoURL + "@" + .spec.sources[0].targetRevision + " "
      + (.spec.sources[0].targetRevision | line_comment) + " " + (.spec.sources[0].helm.valueFiles | join(" "))' "$tmp/root.yaml")
  for pid in "${pids[@]}"; do wait "$pid" || true; done
  phases+=("charts $((SECONDS - t))s"); t=$SECONDS
  # The ones not on the cluster yet, as one List.
  made=$(cat "$tmp"/*.crds | EXISTING="$(kubectl get crd -o name)" python3 -c '
import json, os, sys
have = {line.split("/", 1)[1] for line in os.environ["EXISTING"].split()}
items, seen = [], set()
for line in sys.stdin:
    crd = json.loads(line)
    name = crd["metadata"]["name"]
    if name not in have and name not in seen:
        seen.add(name)
        items.append(crd)
json.dump({"apiVersion": "v1", "kind": "List", "items": items}, open(sys.argv[1], "w"))
print(" ".join(sorted(seen)))' "$tmp/crds.json")
  phases+=("list $((SECONDS - t))s"); t=$SECONDS
  if [[ -n "$made" ]]; then
    # In 8 batches side by side: kubectl applies a List one object at a time, and on a new
    # GKE control plane each CRD took about 1 s, 106 s for the 101 (PT-148, run
    # 47000018332; kind: 10 s). A failed batch fails the install, as the one apply did,
    # unless the API server only didn't answer (apply_retry).
    pids=()
    for i in 0 1 2 3 4 5 6 7; do
      jq --argjson i "$i" '.items |= [to_entries[] | select(.key % 8 == $i) | .value]' \
        "$tmp/crds.json" >"$tmp/batch$i.json"
      jq -e '.items | length > 0' "$tmp/batch$i.json" >/dev/null || continue
      apply_retry "crds: batch$i.json" --server-side --field-manager=argocd-controller -f "$tmp/batch$i.json" &
      pids+=("$!")
    done
    for pid in "${pids[@]}"; do wait "$pid"; done
    phases+=("apply $((SECONDS - t))s"); t=$SECONDS
    # Established, from one list every 2 s: `kubectl wait` on 101 CRDs reads them one after
    # another, 46 s on GKE and 19 s on kind once they were long established. jq, not a
    # jsonpath filter: kubectl's fails on a CRD just applied, which has no conditions yet.
    for _ in $(seq 1 60); do
      pending=$(kubectl get crd -o json \
        | jq -r '.items[] | "\(.metadata.name)=\(first(.status.conditions[]? | select(.type == "Established") | .status) // "")"' \
        | awk -F= -v made=" $made " 'index(made, " " $1 " ") && $2 != "True"' | wc -l | tr -d ' ')
      ((pending == 0)) && break
      sleep 2
    done
    ((pending == 0)) || { echo "crds: $pending of the platform's CRDs not Established after 120 s" >&2; return 1; }
    phases+=("established $((SECONDS - t))s"); t=$SECONDS
  fi
  # Each phase's seconds (PT-148): on GKE this took 2m21s against kind's 23 s.
  echo "crds: $(wc -w <<<"$made" | tr -d ' ') of the platform's CRDs created ahead of Argo CD, from $children charts (${phases[*]})"
  rm -rf "$tmp"
}

# Wait for an Application to be Synced AND Healthy. Healthy alone comes first when Argo CD
# adopts resources that already run, before its first sync has applied git (seen on the
# first takeover: OutOfSync/Healthy). On timeout, say what is out of sync, and fail.
# wait_synced <application> <timeout> [<another state that will do>]
wait_synced() {
  local app=$1 timeout=$(($2 * ${WAIT_SCALE:-1})) state="" t0=$SECONDS last=$SECONDS refreshing=""
  # A fresh comparison first. Right after its spec changes (the root at a new revision, a
  # child the root just rewrote), an Application still shows its last comparison, often
  # Synced/Healthy, for a few seconds: this wait used to pass on that and report "platform
  # ready" before Argo CD had looked at the new commit. So ask Argo CD to refresh: until it
  # has (it removes the annotation when done), the Application isn't ready, against the
  # same timeout (PT-330: a refresh not consumed in 30 s used to fall through to the stale
  # state). An Application that doesn't exist yet has no stale state: skip. So does one the
  # caller knows is fresh (NO_REFRESH).
  if [[ -z "${NO_REFRESH:-}" ]] && kubectl -n argocd annotate application "$app" \
    argocd.argoproj.io/refresh=normal --overwrite >/dev/null 2>&1; then
    refreshing=1
  fi
  while ((SECONDS - t0 < timeout)); do
    if [[ -n "$refreshing" && -z "$(kubectl -n argocd get application "$app" \
      -o jsonpath='{.metadata.annotations.argocd\.argoproj\.io/refresh}' 2>/dev/null)" ]]; then
      refreshing=""
    fi
    state=$(kubectl -n argocd get application "$app" \
      -o jsonpath='{.status.sync.status}/{.status.health.status}' 2>/dev/null || true)
    [[ -z "$refreshing" && ("$state" == Synced/Healthy || (-n "${3:-}" && "$state" == "$3")) ]] && return 0
    [[ "$app" != platform ]] || health_changes $((SECONDS - t0))
    if ((SECONDS - last >= 30)); then # progress, so a slow sync shows where it is
      last=$SECONDS
      # Each Application's state, its sync operation (phase, retries), and for one that
      # isn't synced or healthy, what holds it back. Then, for each sync still running, its
      # message: why a retry is retrying (PT-169: monitoring's took 3 retries on kind).
      echo "  ... $app is ${state:-not there yet}${refreshing:+ (refresh not consumed yet)} after $((SECONDS - t0))s; $(kubectl -n argocd get applications \
        -o jsonpath='{range .items[*]}{.metadata.name}={.status.sync.status}/{.status.health.status} (op {.status.operationState.phase} #{.status.operationState.retryCount}){range .status.resources[?(@.status=="OutOfSync")]} [OutOfSync {.kind}/{.name}]{end}{range .status.resources[?(@.health.status=="Degraded")]} [Degraded {.kind}/{.name}: {.health.message}]{end}{range .status.resources[?(@.health.status=="Progressing")]} [Progressing {.kind}/{.name}]{end} {end}{range .items[?(@.status.operationState.phase=="Running")]} [{.metadata.name} sync: {.status.operationState.message}]{end}' 2>/dev/null)"
      # The API server's own view, to compare with Argo CD's (whose health can lag).
      echo "      API server: $(kubectl get crd -o jsonpath='{range .items[*]}{.status.conditions[?(@.type=="Established")].status}{"\n"}{end}' 2>/dev/null | grep -vc True || true) CRDs not yet Established"
      argocd_load
    fi
    if [[ -n "$refreshing" ]]; then sleep 1; else sleep 3; fi
  done
  [[ -z "$refreshing" ]] || echo "FAIL: Argo CD didn't consume the refresh of $app in ${timeout}s: its state below may be from before the new commit" >&2
  echo "FAIL: Argo CD application $app is ${state:-missing} after ${timeout}s:" >&2
  kubectl -n argocd get application "$app" -o jsonpath='{range .status.resources[?(@.status!="Synced")]}  out of sync: {.kind}/{.name}{"\n"}{end}{range .status.resources[?(@.health.status!="Healthy")]}  {.health.status}: {.kind}/{.name} {.health.message}{"\n"}{end}{range .status.conditions[*]}  {.type}: {.message}{"\n"}{end}{.status.operationState.message}{"\n"}' >&2 || true
  # The API server's view of each resource Argo CD calls unhealthy: conditions there that
  # Argo CD doesn't show mean its cached copy is stale (argocd-values.yaml).
  local kind ns name
  while IFS='|' read -r kind ns name; do
    echo "  API server, ${kind%.}/$name: $(kubectl get "${kind%.}" "$name" ${ns:+-n "$ns"} \
      -o jsonpath='{range .status.conditions[*]}{.type}={.status} {end}' 2>&1)" >&2
  done < <(kubectl -n argocd get application "$app" -o jsonpath='{range .status.resources[?(@.health.status!="Healthy")]}{.kind}.{.group}|{.namespace}|{.name}{"\n"}{end}' 2>/dev/null)
  return 1
}

# Each Application's health change since the last poll, for the root's wait (PT-169): the
# root waits on every child, and a child that turned Progressing between two 30 s progress
# lines (Argo CD's own Application, about 26 s late on kind) left no trace of why. A line per
# Application whose health, non-Healthy resources or condition types changed: seconds into
# the wait, its health, each non-Healthy resource with its message, then its conditions'
# messages (a failed health check shows there). Keeps the last poll in HEALTH_SEEN; never
# fails the wait.
# health_changes <seconds into the wait>
HEALTH_SEEN=""
health_changes() {
  local now
  now=$(kubectl -n argocd get applications -o json 2>/dev/null | jq -r '.items[]
    | .metadata.name + " " + (.status.health.status // "none")
      + ([.status.resources[]? | select((.health.status // "Healthy") != "Healthy")
        | " [" + .health.status + " " + .kind + "/" + .name
          + (if .health.message then ": " + (.health.message | .[0:120]) else "" end) + "]"] | join(""))
      + ([.status.conditions[]? | " (" + .type + ")"] | join(""))
      + "\t" + ([.status.conditions[]? | .type + ": " + ((.message // "") | .[0:400])] | join("; "))' 2>/dev/null) || return 0
  awk -F'\t' -v t="$1" 'NR == FNR { seen[$1] = 1; next }
    $1 != "" && !($1 in seen) { print "  +" t "s " $1 ($2 == "" ? "" : " -- " $2) }' \
    <(printf '%s\n' "$HEALTH_SEEN") <(printf '%s\n' "$now")
  HEALTH_SEEN=$now
}

# What holds an Application Argo CD hasn't compared yet (PT-169: on kind, monitoring's first
# sync started 40 to 70 s after it was created): each one's conditions (a comparison error),
# then the repo server's work so far, from its metrics. Chart pulls (OCI) and git fetches:
# count and seconds; waits on its lock; manifest requests started and done; CPU seconds of
# the repo server and the application controller, against the wall clock (starved or busy).
# Never fails the wait. The metrics come through the API server's service proxy, which EKS's
# control plane can't reach on these ports: each read hung about 2 minutes and the wait ran
# out of its 300 s inside them, with every Application Healthy (#823). 5 s each, then blank.
argocd_load() {
  local apps metrics
  apps=$(kubectl -n argocd get applications -o json 2>/dev/null | jq -r '[.items[]
    | select(.status.sync.status == null or (.status.conditions // [] | length) > 0)
    | .metadata.name + (if .status.sync.status == null then " (not compared)" else "" end)
      + ([.status.conditions[]? | " " + .type + ": " + (.message | .[0:160])] | join(";"))]
    | join(", ")' 2>/dev/null || true)
  metrics=$(kubectl get --request-timeout=5s --raw "/api/v1/namespaces/argocd/services/argocd-repo-server-metrics:8084/proxy/metrics" 2>/dev/null || true)
  echo "      Argo CD: ${apps:-every Application compared, no conditions}; repo server: $(awk '
    /^argocd_oci_request_duration_seconds_count/ { oc += $NF } /^argocd_oci_request_duration_seconds_sum/ { os += $NF }
    /^argocd_git_request_duration_seconds_count/ { gc += $NF } /^argocd_git_request_duration_seconds_sum/ { gs += $NF }
    /^argocd_repo_parallelism_wait_duration_seconds_count/ { wc += $NF } /^argocd_repo_parallelism_wait_duration_seconds_sum/ { ws += $NF }
    /^argocd_repo_pending_request_total/ { p += $NF }
    /^grpc_server_started_total.*GenerateManifest/ { gm += $NF } /^grpc_server_handled_total.*GenerateManifest/ { gd += $NF }
    /^process_cpu_seconds_total/ { cpu = $NF }
    END { printf "%d pending, oci %d in %.0fs, git %d in %.0fs, lock waits %d in %.0fs, manifests %d started %d done, cpu %.0fs", p, oc, os, gc, gs, wc, ws, gm, gd, cpu }' <<<"$metrics"); controller cpu $(kubectl get --request-timeout=5s --raw "/api/v1/namespaces/argocd/services/argocd-application-controller-metrics:8082/proxy/metrics" 2>/dev/null | awk '/^process_cpu_seconds_total/ { printf "%.0fs", $NF }' || true)"
}

# Where the platform's sync time went, per Application (PT-169): seconds from the root
# Application's creation to the child's creation, its first sync's end (the first entry of
# its history) and its last move to Healthy, with its wave and how many syncs it took.
# Slowest to Healthy first. Only for a root created in the last hour: on a cluster that was
# already up, these times say nothing about this start-up. Printed when `up` ends, failed
# or not; never fails it.
applications_report() {
  echo "== platform Applications, seconds after the root's creation (slowest to Healthy first)"
  kubectl -n argocd get applications -o json 2>/dev/null | python3 -c '
import json, sys, time
from datetime import datetime

def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None

text = sys.stdin.read()
if not text.strip():
    sys.exit(print("  (no Applications: Argo CD is not up)"))
apps = {a["metadata"]["name"]: a for a in json.loads(text)["items"]
        if a["metadata"]["name"] == "platform"
        or a["metadata"].get("labels", {}).get("app.kubernetes.io/part-of") == "platform"}
root = apps.get("platform")
if not root:
    sys.exit(print("  (no root Application)"))
t0 = ts(root["metadata"]["creationTimestamp"])
if time.time() - t0 > 3600:
    sys.exit(print("  (the root is older than an hour: not this start-up)"))
rel = lambda s: None if ts(s) is None else ts(s) - t0
rows = []
for name, a in apps.items():
    st, history = a.get("status", {}), a.get("status", {}).get("history") or []
    health, sync = st.get("health", {}), st.get("sync", {})
    healthy = rel(health.get("lastTransitionTime")) if health.get("status") == "Healthy" else None
    state = "%s/%s" % (sync.get("status", "?"), health.get("status", "?"))
    rows.append((healthy, a["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0"),
                 rel(a["metadata"]["creationTimestamp"]), rel(history[0].get("deployedAt")) if history else None,
                 len(history), name + " " + state))
f = lambda v: "    -" if v is None else f"{v:5.0f}"
print("   wave  created  synced  healthy  syncs  application")
for healthy, wave, created, synced, syncs, name in sorted(rows, key=lambda r: -(r[0] if r[0] is not None else 1e9)):
    print(f"  {wave:>5}    {f(created)}   {f(synced)}    {f(healthy)}  {syncs:5}  {name}")
' || true
}

# Where a start-up's time went, per pod: seconds from the pod's creation to scheduled,
# initialized, its containers started and Ready, and the seconds its image pulls took
# (kubelet's Pulled events; pulls overlap, so they don't add up to wall time). Slowest
# first, then the node's CPU requests and use: on CI's 4-CPU node, a pod that waits for CPU
# shows as a late "sched". Printed when `up` ends, failed or not; never fails it.
startup_report() {
  echo "== start-up, seconds after each pod's creation, pods of the last hour (slowest to Ready first)"
  python3 - <<'EOF' || true
import json, re, subprocess, time
from datetime import datetime

def get(*args):
    return json.loads(subprocess.run(["kubectl", "get", *args, "-o", "json"], capture_output=True,
                                     text=True, check=True).stdout)["items"]

def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()

def secs(d):  # kubelet's durations: 850ms, 3.2s, 1m2.5s
    m = re.fullmatch(r"(?:(\d+)m(?!s))?([\d.]+)(ms|s)", d)
    return 0.0 if not m else int(m[1] or 0) * 60 + float(m[2]) / (1000 if m[3] == "ms" else 1)

pulls, size = {}, 0
for e in get("events", "-A", "--field-selector", "reason=Pulled"):
    m = re.search(r" in ([\dmsh.]+) .*Image size: (\d+) bytes", e.get("message", ""))
    if m:
        key = f"{e['involvedObject'].get('namespace')}/{e['involvedObject']['name']}"
        pulls[key] = pulls.get(key, 0.0) + secs(m[1])
        size += int(m[2])

rows, cpu = [], 0
for p in get("pods", "-A"):
    if p["status"].get("phase") in ("Succeeded", "Failed"):
        continue
    for c in p["spec"]["containers"]:
        r = c.get("resources", {}).get("requests", {}).get("cpu", "0")
        cpu += int(r[:-1]) if r.endswith("m") else int(float(r) * 1000)
    t0, cond = ts(p["metadata"]["creationTimestamp"]), {}
    if time.time() - t0 > 3600:  # not from this start-up (the laptop's long-running pods)
        continue
    for c in p["status"].get("conditions", []):
        if c["status"] == "True" and c.get("lastTransitionTime"):
            cond[c["type"]] = ts(c["lastTransitionTime"]) - t0
    started = [ts(s["state"]["running"]["startedAt"]) - t0
               for s in p["status"].get("containerStatuses", []) if "running" in s.get("state", {})]
    name = f"{p['metadata']['namespace']}/{p['metadata']['name']}"
    rows.append((cond.get("Ready", 1e9), cond.get("PodScheduled"), cond.get("Initialized"),
                 pulls.get(name), max(started) if started else None, name))

f = lambda v: "    -" if v is None or v >= 1e9 else f"{v:5.0f}"
print("  sched  init  pull  start  ready  pod")
for ready, sched, init, pull, start, name in sorted(rows, key=lambda r: -r[0])[:15]:
    print(f"  {f(sched)} {f(init)} {f(pull)}  {f(start)}  {f(ready)}  {name}")
print(f"  {len(pulls)} pods pulled {size / 1e9:.1f} GB in {sum(pulls.values()):.0f} s of pulls")
node = get("nodes")[0]["status"]["allocatable"]["cpu"]
alloc = int(node[:-1]) if node.endswith("m") else int(node) * 1000
print(f"== node: CPU requested {cpu}m of {alloc}m allocatable ({100 * cpu // alloc}%)")
EOF
  kubectl top node 2>/dev/null || echo "  (no kubectl top: metrics-server not serving yet)"
}

# "found" where the store has the staging-status App's key (scripts/load-staging-status-key.sh).
staging_key_in_store() {
  kubectl --context "$1" -n secret-store get secret staging-status --ignore-not-found \
    -o go-template='{{if index .data "private-key"}}found{{end}}'
}

# The staging-status App's key from Keychain into the store of kube context $1, so a rebuilt
# cluster posts staging's status with no step by hand (PT-402). A store that has one keeps it.
# A key that can't be loaded only warns: nothing else needs it, and `install` then says the
# poster is off. A failed lookup stops here (set -e).
staging_key_restore() {
  local found
  command -v security >/dev/null || return 0
  found=$(staging_key_in_store "$1")
  [[ -z "$found" ]] || return 0
  security find-generic-password -s "$PLATFORM_PREFIX-staging-status-key.0" >/dev/null 2>&1 || return 0
  CONTEXT=$1 "$ROOT/scripts/load-staging-status-key.sh" \
    || echo "WARNING: Keychain's staging-status key wasn't loaded into the store (above)" >&2
}

# What `install` says, before its closing reports, where the store has no key: without the poster, no prod chart pin's
# check goes green.
staging_poster_off() {
  echo "staging status poster: off, no App key in the store, so prod chart pins wait. On kind: scripts/load-staging-status-key.sh keychain <file.pem> (without Keychain: <file.pem> alone), then scripts/cluster.sh up (RUNBOOK, Staging's deploy status)"
}

# Apply the platform's root Application and wait until every child is Synced and Healthy.
# Its Helm parameters are root_params: the node's architecture, which commit to
# deploy, which components this cluster wants, and platform.yaml's org and repo URL.
platform() {
  local revision found slack=false viewer=false staging=false copy=false login=false github=false params children
  revision=${PLATFORM_REVISION:-main}
  # Slack (on unless SLACK=0; part of monitoring) only where the store has the bot token
  # (RUNBOOK, Slack alerts): without it the monitoring Application would wait for good on an
  # ExternalSecret that can't sync. Where Keychain has the token (scripts/load-slack.sh), it
  # goes into the store first, so a new cluster comes up with Slack. Where neither has it,
  # the rest comes up without Slack and `up` fails at the end (SLACK_MISSING): a new cluster
  # needs to be up before the token can be loaded. A failed lookup stops here (set -e).
  if on MONITORING && on SLACK; then
    slack_token_to_store "$CONTEXT"
    found=$(slack_token_in_store "$CONTEXT")
    if [[ -n "$found" ]]; then slack=true; else SLACK_MISSING=1; fi
  fi
  # The apps' keys loaded with scripts/load-app-env.sh, back from Keychain before Argo CD
  # deploys the apps, so a rebuilt cluster's apps start with no step by hand.
  app_envs_to_store "$CONTEXT"
  # Grafana's read-only login (PT-345) only where the store has its password: kind's, from
  # create (admin_logins). Elsewhere it stays off, for the same reason as Slack.
  if on MONITORING && [[ -n "$(grafana_viewer_in_store "$CONTEXT")" ]]; then viewer=true; fi
  # Staging's deploy status (PT-353), the same way: kind's key, from create
  # (staging_key_restore), or one a person loaded. Without it, `install` says so.
  if on MONITORING; then
    found=$(staging_key_in_store "$CONTEXT")
    if [[ -n "$found" ]]; then staging=true; else STAGING_OFF=1; fi
  fi
  # The databases' copy off the laptop (PT-350) only where the store has its keys, for the
  # same reason: kind's, from Keychain above.
  if on BACKUPS && [[ -n "$(backup_copy_in_store "$CONTEXT")" ]]; then copy=true; fi
  # Signing in through GitHub (PT-382) only where the store has both tools' OAuth apps.
  # A failed lookup stops here: read as "no keys", it would turn the login off.
  found=$(github_login_in_store "$CONTEXT")
  if [[ "$found" == foundfound ]]; then login=true; fi
  # Grafana's GitHub data source (PT-397) only where the store has its GitHub App's key.
  # A failed lookup stops here too: read as "no key", it would take the data source away.
  found=$(grafana_github_in_store "$CONTEXT")
  if on MONITORING && [[ -n "$found" ]]; then github=true; fi
  params=$(root_params "$slack" "$viewer" "$staging" "$copy" "$login" "$github")
  # A profile: the root's parameter `profile` (each child adds its overlay) and the
  # profile's own values for the root, which must exist.
  if [[ -n "${PROFILE:-}" && ! -f "$ROOT/deploy/profiles/$PROFILE/platform.yaml" ]]; then
    echo "PROFILE=$PROFILE: no deploy/profiles/$PROFILE/platform.yaml" >&2
    exit 2
  fi
  # The project, to bootstrap: the root's platform-project child keeps it in sync from git
  # after that (wave -2).
  apply_retry "platform: project" -f "$ROOT/deploy/argocd/platform-project.yaml"
  # The bootstrap, with what git can't know already set: it renders the root Application
  # from git (deploy/argocd/root/, PT-188), so a change to the root lands when it merges.
  # One apply with the values already set: applying the file as it is, then patching,
  # would first sync main on the wrong architecture.
  # Rendered from the file alone (create, not apply: no live object merged in), and applied
  # server-side: a client-side apply diffs against the last-applied annotation, which an
  # earlier version of this function filled with server fields, so every re-run asked to
  # delete metadata.resourceVersion and was refused.
  kubectl create -f "$ROOT/deploy/argocd/platform-bootstrap.yaml" --dry-run=client -o json \
    | REVISION="$revision" PARAMS="$params" PROFILE="${PROFILE:-}" REPO_URL="$PLATFORM_REPO_URL" \
      CLUSTER_OUTPUTS="${CLUSTER_OUTPUTS:-}" python3 -c '
import json, os, sys
app = json.load(sys.stdin)
app["spec"]["source"]["repoURL"] = os.environ["REPO_URL"]
app["spec"]["source"]["targetRevision"] = os.environ["REVISION"]
values = {"revision": os.environ["REVISION"], "repoURL": os.environ["REPO_URL"],
          "parameters": json.loads(os.environ["PARAMS"])}
if os.environ["PROFILE"]:
    values["parameters"].append({"name": "profile", "value": os.environ["PROFILE"]})
    values["profile"] = os.environ["PROFILE"]
# The create step outputs (terraform output -json: name -> {value, ...}) as the root values "cluster".
if os.environ["CLUSTER_OUTPUTS"]:
    with open(os.environ["CLUSTER_OUTPUTS"]) as f:
        outputs = json.load(f)
    values["cluster"] = {k: o["value"] for k, o in outputs.items()}
app["spec"]["source"]["helm"]["valuesObject"] = values
json.dump(app, sys.stdout)' \
    | apply_retry "platform: bootstrap" --server-side --field-manager=cluster-sh --force-conflicts -f -
  echo "platform: syncing deploy/argocd/platform at $revision ($(jq -r '.[] | select(.name == "arch") | .value' <<<"$params")) through Argo CD"
  # The root as this run's values render it, before the root's own wait: on a re-run that
  # changes them, the root's last comparison would otherwise pass for the new one.
  # Synced is what this wait is for. Its health is the root's, so Progressing will do: the
  # root's own wait below gives the platform's tree 900 s. Waiting for Healthy here held
  # that tree to 300 s when this wait caught the root mid-sync (EKS run 49169044230: the
  # root Healthy at 234 s, the bootstrap still showing Progressing at 300 s).
  wait_synced platform-bootstrap 300 Synced/Progressing || exit 1
  # The root is Healthy once every wave is: Argo CD reports each child's health
  # (argocd-cm, deploy/kind/argocd-values.yaml) and syncs wave 1 only after wave 0.
  # 15 minutes: on a fresh cluster Argo CD shows Envoy Gateway's CRDs OutOfSync, then not
  # Established, for up to about 10 minutes after the API server has established them (its
  # cached copy lags; argocd-values.yaml). When that tail falls inside this wait, 600 s
  # wasn't enough (links #170, 2026-11-17; 555 s at the pin before).
  wait_synced platform 900 || exit 1
  children=$(kubectl -n argocd get applications -l app.kubernetes.io/part-of=platform -o name)
  # Side by side: each wait asks for a refresh, waits for it, then polls every 3 s. One
  # after another, those add up even when every child is already Synced/Healthy (21
  # children took 80 s after the root on links #171); side by side, the whole takes the
  # slowest child's time.
  # After a fresh bootstrap, every child was created by this `up` and has no comparison from
  # before it to refresh away, so they skip the refresh: it redoes a child's server-side diff
  # (ServerSideDiff=true: a dry-run apply of each resource), and 23 of them at once took
  # 41 s with every child already Synced/Healthy (PT-169, CI run 48251758873).
  local pids=() failed=0 pid
  for app in $children; do
    NO_REFRESH=${ARGOCD_BOOTSTRAPPED:+1} wait_synced "${app#*/}" 300 &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do wait "$pid" || failed=1; done
  ((failed == 0)) || exit 1
  kubectl -n argocd get applications -l app.kubernetes.io/part-of=platform
  # Argo CD's health says the pods run; these say they do their job.
  kubectl -n gateway wait gateway/front-door --for=condition=Programmed --timeout=180s >/dev/null
  if on POLICIES; then
    # A policy only protects once Kyverno has compiled it and registered its webhook.
    for kind in imagevalidatingpolicy validatingpolicy; do
      kubectl wait "$kind" --all --for=jsonpath='{.status.conditionStatus.ready}'=true \
        --timeout=120s >/dev/null
    done
  fi
  echo "platform ready: $(echo "$children" | wc -l | tr -d ' ') Applications Synced and Healthy"
}

# Rebuild Argo CD's list of the cluster's API types once every CRD is in. Helm renders each
# chart against that list (.Capabilities.APIVersions), not against the API server: the
# service chart renders a canary's analysis steps, its ServiceMonitor and its PodMonitor
# only where it has monitoring.coreos.com/v1. The application controller builds the list
# on start, then only adds a CRD its CRD watch sees Added; a CRD created while that watch
# re-lists (it does when a CRD's storage changes) enters its resource cache but never the
# list, until the next full resync hours later (gitops-engine v3.5.6, pkg/cache/cluster.go;
# related: argoproj/argo-cd#30381, deploy/kind/argocd-values.yaml). On a fresh cluster about
# 100 CRDs arrive at once, and ServiceMonitor sometimes fell in that gap: shortly's prod
# Rollout came out with plain 60 s pauses, no analysis, and its canaries checked nothing
# (links' kind e2e, runs 45891449949 and 46725349702). A restart lists everything again.
# Only when a CRD is newer than the controller: on a cluster that had them all, nothing.
# Then a hard refresh of the apps' Applications (the ApplicationSets'), so no render made
# with the old list is kept: an Application that changed syncs (auto-sync).
refresh_argocd_api_list() {
  local controller=argocd-application-controller newest started apps app pending crds
  # Every CRD Established, from one list every 2 s, as precreate_crds checks: `kubectl wait
  # crd --all` reads them one after another, and took about 2 minutes on GKE (PT-147).
  for _ in $(seq 1 60); do
    crds=$(kubectl get crd -o json)
    pending=$(jq '[.items[] | select((first(.status.conditions[]? | select(.type == "Established") | .status) // "") != "True")] | length' <<<"$crds")
    ((pending == 0)) && break
    sleep 2
  done
  ((pending == 0)) || { echo "argocd: $pending CRDs not Established after 120 s" >&2; return 1; }
  newest=$(jq -r '.items[].metadata.creationTimestamp' <<<"$crds" | sort | tail -1)
  started=$(kubectl -n argocd get pod "$controller-0" -o jsonpath='{.status.startTime}')
  # RFC 3339 times in UTC sort as strings. Started in the same second: restart, to be sure.
  [[ "$started" > "$newest" ]] && return 0
  kubectl -n argocd rollout restart statefulset "$controller" >/dev/null
  kubectl -n argocd rollout status statefulset "$controller" --timeout=180s >/dev/null
  apps=$(kubectl -n argocd get applications \
    -o jsonpath='{range .items[?(@.metadata.ownerReferences[0].kind=="ApplicationSet")]}{.metadata.name}{"\n"}{end}')
  for app in $apps; do
    kubectl -n argocd annotate application "$app" argocd.argoproj.io/refresh=hard --overwrite >/dev/null
  done
  # Argo CD removes the annotation once it has refreshed: wait for that (2 minutes: the
  # restarted controller first lists every resource again).
  for _ in $(seq 1 60); do
    pending=$(kubectl -n argocd get applications \
      -o jsonpath='{range .items[*]}{.metadata.annotations.argocd\.argoproj\.io/refresh}{end}')
    [[ -z "$pending" ]] && break
    sleep 2
  done
  echo "argocd: application controller restarted after the last CRD ($newest), so its API list has every one;" \
    "$(echo "$apps" | grep -c . || true) app Applications hard-refreshed"
}

# Every canary that should run analysis does (scripts/check-canary-analysis.py): the
# service chart falls back to plain pauses, quietly, when Argo CD's API list lacks the
# ServiceMonitor kind (refresh_argocd_api_list). Where uv isn't installed (a CI runner
# without it), say so and go on.
check_canary_analysis() {
  if ! command -v uv >/dev/null; then
    echo "canary analysis: not checked (no uv)"
    return 0
  fi
  uv run --script "$ROOT/scripts/check-canary-analysis.py"
}

# A cluster built before the platform moved under Argo CD has Helm releases for the same
# resources, and Argo CD has its own after an ARGOCD_HELM=1 install. Once Argo CD manages them, the Helm records only mislead (helm list would show
# releases nobody upgrades): remove them. The resources stay; Argo CD owns them now.
# A fresh cluster has none (install_argocd): nothing to do, and no scan of the whole cluster.
take_over_from_helm() {
  local entry ns release found=0
  for entry in "${HELM_RELEASES[@]}"; do
    ns=${entry%/*} release=${entry#*/}
    if kubectl -n "$ns" get secret -l "owner=helm,name=$release" -o name 2>/dev/null | grep -q .; then
      kubectl -n "$ns" delete secret -l "owner=helm,name=$release" >/dev/null
      echo "helm release $ns/$release handed over to Argo CD (its Helm records removed)"
      found=1
    fi
  done
  if ((found)); then drop_helm_field_ownership; fi
}

# After a fresh bootstrap (install_argocd), what the `argocd` Application's own syncs changed
# since: the objects Argo CD's field manager wrote again, and the pods started since (a
# rollout, or the Redis Job its PreSync hook runs again). Nothing, if the bootstrap applied
# exactly what Argo CD would (PT-147).
argocd_first_sync_report() {
  [[ -n "${ARGOCD_BOOTSTRAPPED:-}" ]] || return 0
  local selector=app.kubernetes.io/part-of=argocd
  { kubectl -n argocd get deployment,statefulset,service,configmap,secret,serviceaccount,role,rolebinding,networkpolicy,job,pod \
      -l "$selector" --show-managed-fields -o json
    kubectl get clusterrole,clusterrolebinding,crd -l "$selector" --show-managed-fields -o json
  } | T="$ARGOCD_BOOTSTRAPPED" python3 -c '
import json, os, sys
t, text, decoder, pos, items = os.environ["T"], sys.stdin.read(), json.JSONDecoder(), 0, []
while pos < len(text.rstrip()):  # two Lists, one after the other
    doc, pos = decoder.raw_decode(text, pos)
    items += doc["items"]
    while pos < len(text) and text[pos].isspace():
        pos += 1
changed, started = [], []
for o in items:
    m = o["metadata"]
    if o["kind"] == "Pod":
        if m["creationTimestamp"] > t:
            started.append(m["name"])
    elif any(e.get("manager") == "argocd-controller" and e.get("time", "") > t
             for e in m.get("managedFields") or []):
        changed.append(o["kind"] + "/" + m["name"])
print(f"argocd: since its bootstrap, its own Application changed {len(changed)} objects"
      + (" (" + ", ".join(sorted(changed)) + ")" if changed else "")
      + f" and {len(started)} pods started" + (" (" + ", ".join(sorted(started)) + ")" if started else ""))
' || true
}

# Helm installed those releases with server-side apply, so their objects' managedFields still
# hold a `helm` entry. The fields it owns outlive a removal from git: Argo CD drops only its
# own share, and a container Helm half-owns is left without an image (PT-104's Grafana).
# Remove that entry from every object of those releases (CRDs from a chart's crds/ carry no
# release annotation; Argo CD's are in its chart's templates/ and carry its own). A `test` on the manager guards each `remove` against a shifted index. Only field
# ownership changes: no spec, nothing restarts.
drop_helm_field_ownership() {
  local resource ns name patch removed=0
  while read -r resource ns name patch; do # ns is - for a cluster-scoped object
    [[ "$ns" == - ]] && ns=""
    # A failed test (the object changed since the list) leaves it for the next up.
    if kubectl ${ns:+-n "$ns"} patch "$resource/$name" --type=json -p "$patch" >/dev/null; then
      removed=$((removed + 1))
    fi
  done < <(kubectl get "$(kubectl api-resources --verbs=list,patch -o name | paste -sd, -)" -A \
    --show-managed-fields -o json 2>/dev/null \
    | RELEASES="${HELM_RELEASES[*]}" python3 -c '
import json, os, sys
releases = set(os.environ["RELEASES"].split())
namespaces = {r.split("/")[0] for r in releases}
for o in json.load(sys.stdin)["items"]:
    m = o["metadata"]
    a = m.get("annotations") or {}
    release = a.get("meta.helm.sh/release-namespace"), a.get("meta.helm.sh/release-name")
    if release[0] is None:  # a CRD from crds/: cluster-scoped, or in a release namespace
        if m.get("namespace", "-") not in namespaces | {"-"}:
            continue
    elif "/".join(release) not in releases:
        continue
    helm = [i for i, e in enumerate(m.get("managedFields") or []) if e.get("manager") == "helm"]
    patch = []
    for i in reversed(helm):  # last first, so the earlier indexes still hold
        path = f"/metadata/managedFields/{i}"
        patch += [{"op": "test", "path": path + "/manager", "value": "helm"},
                  {"op": "remove", "path": path}]
    if patch:
        group, _, version = o["apiVersion"].rpartition("/")
        resource = o["kind"] + (f".{version}.{group}" if group else "")
        print(resource, m.get("namespace", "-"), m["name"], json.dumps(patch, separators=(",", ":")))
')
  if ((removed)); then echo "helm field ownership removed from $removed objects (Argo CD owns them now)"; fi
}

# The apps root's files (deploy/argocd/apps-{project,root}.yaml).
APPS_ROOT="$ROOT/deploy/argocd"

# On a cluster set up before plan step 3.3, shortly-<env> were applied from links'
# deploy/argocd/applications.yaml. The platform's ApplicationSet generates Applications of
# the same names, and must own them: delete each one it doesn't own, which orphans its
# resources (nothing stops); the ApplicationSet's Application adopts them by name. Only an
# Application without a finalizer may go this way: with one, deleting it deletes the app.
take_over_apps() {
  local env app owner
  for env in "${ENVS[@]}"; do
    app="shortly-$env"
    kubectl -n argocd get application "$app" >/dev/null 2>&1 || continue
    owner=$(kubectl -n argocd get application "$app" -o jsonpath='{.metadata.ownerReferences[?(@.kind=="ApplicationSet")].name}')
    [[ "$owner" == apps ]] && continue
    if [[ -n "$(kubectl -n argocd get application "$app" -o jsonpath='{.metadata.finalizers}')" ]]; then
      echo "FAIL: Application $app has finalizers; deleting it would delete $app's resources." >&2
      echo "      Remove them first (RUNBOOK: Handing shortly to the platform's ApplicationSet)." >&2
      return 1
    fi
    kubectl -n argocd delete application "$app" --wait >/dev/null
    echo "Application $app handed over to the platform's ApplicationSet (its resources keep running)"
  done
}

# Argo CD. Once its `argocd` Application exists, the Application owns it: installing it here
# too would put this checkout's values over git's, maybe an older Argo CD.
# On a fresh cluster (PT-147): the chart rendered from the same pin and values files as the
# Application, applied server-side as Argo CD's own field manager, as precreate_crds makes
# the CRDs. No Helm release, so nothing to hand over once Argo CD has synced itself
# (take_over_from_helm). The chart's pre-install hook (the Job that makes the Redis
# password) is applied with the rest; Redis starts once it has run.
# With Helm: with ARGOCD_HELM=1 (recovery), and on a cluster that still has Argo CD's Helm
# release. Over objects Argo CD owns, Helm takes them (--take-ownership: their release
# records are gone) and wins each field (--force-conflicts); the Application then syncs them
# back to git, and take_over_from_helm hands the release over.
install_argocd() {
  kubectl create namespace argocd --dry-run=client -o yaml | apply_retry "argocd: namespace" -f -
  kubectl label namespace argocd --overwrite pod-security.kubernetes.io/enforce=restricted >/dev/null
  if [[ "${ARGOCD_HELM:-0}" == 0 ]] && kubectl -n argocd get application argocd >/dev/null 2>&1; then
    echo "argocd: managed by its own Application, not installed with Helm (ARGOCD_HELM=1 does)"
    return 0
  fi
  local manifest workload
  # The values files the Application layers: kind's, then the profile's when it has one
  # (the clouds' replicas, PT-302).
  local values=(--values "$ROOT/deploy/kind/argocd-values.yaml")
  if [[ -n "${PROFILE:-}" && -f "$ROOT/deploy/profiles/$PROFILE/argocd-values.yaml" ]]; then
    values+=(--values "$ROOT/deploy/profiles/$PROFILE/argocd-values.yaml")
  fi
  if [[ "${ARGOCD_HELM:-0}" == 0 ]] \
    && ! kubectl -n argocd get secret -l owner=helm,name=argocd -o name 2>/dev/null | grep -q .; then
    manifest=$(mktemp)
    if ! helm template argocd "$ARGOCD_CHART@$ARGOCD_DIGEST" --version "$ARGOCD_VERSION" \
      --namespace argocd "${values[@]}" >"$manifest" 2>"$manifest.err"; then
      cat "$manifest.err" >&2
      return 1
    fi
    # With the annotation Argo CD tracks its objects by (PT-160), as its first sync would add
    # it: else that sync writes every object again. Not on the CRDs: Argo CD leaves them
    # without one. kubectl turns the YAML into JSON.
    kubectl create --dry-run=client -n argocd -o json -f "$manifest" | python3 -c '
import json, sys
text, decoder, pos, items = sys.stdin.read(), json.JSONDecoder(), 0, []
while pos < len(text.rstrip()):  # one object after another
    o, pos = decoder.raw_decode(text, pos)
    while pos < len(text) and text[pos].isspace():
        pos += 1
    group = o["apiVersion"].rpartition("/")[0]
    if o["kind"] != "CustomResourceDefinition":
        o["metadata"].setdefault("annotations", {})["argocd.argoproj.io/tracking-id"] = (
            "argocd:%s/%s:argocd/%s" % (group, o["kind"], o["metadata"]["name"]))
    items.append(o)
json.dump({"apiVersion": "v1", "kind": "List", "items": items}, sys.stdout)
' >"$manifest.json"
    apply_retry "argocd: install" --server-side --field-manager=argocd-controller -n argocd -f "$manifest.json"
    rm -f "$manifest" "$manifest.err" "$manifest.json"
    for workload in $(kubectl -n argocd get deployment,statefulset -o name); do
      if ! kubectl -n argocd rollout status "$workload" --timeout=5m >/dev/null; then
        kubectl -n argocd get pods -o wide >&2 || true
        kubectl -n argocd get events --sort-by=.lastTimestamp 2>/dev/null | grep -iE 'fail|error|back-off' | tail -10 >&2 || true
        return 1
      fi
    done
    ARGOCD_BOOTSTRAPPED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    echo "argocd ready: Argo CD (chart $ARGOCD_VERSION) in namespace argocd, applied as Argo CD's own field manager"
    return 0
  fi
  if ! helm upgrade --install argocd "$ARGOCD_CHART@$ARGOCD_DIGEST" --version "$ARGOCD_VERSION" \
    --namespace argocd "${values[@]}" \
    --server-side=true --force-conflicts --take-ownership \
    --wait --timeout 5m >/dev/null; then
    kubectl -n argocd get pods -o wide >&2 || true
    kubectl -n argocd get events --sort-by=.lastTimestamp 2>/dev/null | grep -iE 'fail|error|back-off' | tail -10 >&2 || true
    return 1
  fi
  echo "argocd ready: Argo CD (chart $ARGOCD_VERSION) in namespace argocd"
}

# Start cloud-provider-kind, or replace it when it runs another image; one that runs this
# image is left alone. Replaced with rm -f (SIGKILL): on a clean stop it deletes its load
# balancers' containers, which the new one would then have to make again.
load_balancer() {
  if [[ "$(docker inspect -f '{{.Config.Image}} {{.State.Running}}' "$LOAD_BALANCER" 2>/dev/null)" \
    == "$LOAD_BALANCER_IMAGE true" ]]; then
    return 0
  fi
  docker rm -f "$LOAD_BALANCER" >/dev/null 2>&1 || true
  docker run -d --name "$LOAD_BALANCER" --restart unless-stopped --network kind \
    --log-opt max-size=10m --log-opt max-file=2 \
    -v /var/run/docker.sock:/var/run/docker.sock "$LOAD_BALANCER_IMAGE" \
    --gateway-channel disabled >/dev/null
  echo "load balancer: cloud-provider-kind ($LOAD_BALANCER) serves LoadBalancer Services"
}

# Start (or replace) the front-door forwarders. Not fatal: the cluster works without them,
# through kubectl port-forward (RUNBOOK, Local cluster operations).
front_door() {
  local lb mapping host port name
  lb="kindccm-$(printf '%s' "$CLUSTER/$FRONT_DOOR_SERVICE" \
    | python3 -c 'import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest()[:12])')"
  for mapping in "${FRONT_DOOR_PORTS[@]}"; do
    host=${mapping%%:*} port=${mapping##*:} name="$CLUSTER-front-door-$host"
    docker rm -f "$name" >/dev/null 2>&1 || true
    # 127.0.0.1 only: the tools listener has no login of its own (Prometheus, Alertmanager).
    if ! docker run -d --name "$name" --restart unless-stopped --network kind \
      -p "127.0.0.1:$host:$host" "$FRONT_DOOR_IMAGE" \
      "tcp-listen:$host,fork,reuseaddr" "tcp-connect:$lb:$port" >/dev/null; then
      docker rm -f "$name" >/dev/null 2>&1 || true
      echo "WARNING: front door: port $host is taken on this machine (an old kubectl port-forward?):" >&2
      lsof -nP -iTCP:"$host" -sTCP:LISTEN >&2 2>/dev/null || true
      echo "  stop it and rerun scripts/cluster.sh up" >&2
    fi
  done
  echo "front door: http://<app>.localhost:8080 (prod), http://staging.<app>.localhost:8080,"
  echo "  http://{argocd,grafana,prometheus,alertmanager}.localhost:8090"
}

# A sleeping Mac pauses Docker's VM, and the CronJob controller's timers only count time
# while it runs: at 10% awake, "the next run in an hour" comes 9 hours later (seen on
# 2026-10-24: the hourly backups at 22:41, 07:41, 16:41 and none between). Restarting the
# controller makes it read every CronJob (the app's cleanup) against the wall clock at
# once. The databases' backups don't depend on it: CloudNativePG schedules its own.
wake() {
  local node="$CLUSTER-control-plane" before now=""
  kubectl config use-context "kind-$CLUSTER" >/dev/null
  before=$(kubectl -n kube-system get pod "kube-controller-manager-$node" \
    -o jsonpath='{.status.containerStatuses[0].restartCount}')
  # A static pod: stopping its container makes the kubelet start a fresh one.
  docker exec "$node" sh -c 'crictl stop $(crictl ps -q --name kube-controller-manager)' >/dev/null
  # Restarted: the count rose and the pod is ready. Not seen in 2 minutes: fail, so
  # wake-watch.py tries again (PT-330: this used to report a restart that didn't happen).
  for _ in $(seq 1 60); do
    now=$(kubectl -n kube-system get pod "kube-controller-manager-$node" \
      -o jsonpath='{.status.containerStatuses[0].restartCount}/{.status.containerStatuses[0].ready}' 2>/dev/null || true)
    if [[ "${now#*/}" == true && "${now%/*}" =~ ^[0-9]+$ ]] && ((${now%/*} > before)); then
      echo "kube-controller-manager restarted (restarts: ${now%/*}): CronJobs rescheduled from the wall clock"
      return 0
    fi
    sleep 2
  done
  echo "FAIL: kube-controller-manager's restart wasn't seen in 120 s (restarts/ready: ${now:-none}, before: $before): CronJobs still run on the sleeping clock" >&2
  return 1
}

down() {
  local mapping
  bucket_down "${1:-}"
  for mapping in "${FRONT_DOOR_PORTS[@]}"; do
    docker rm -f "$CLUSTER-front-door-${mapping%%:*}" >/dev/null 2>&1 || true
  done
  # A clean stop, so cloud-provider-kind deletes its load balancers' containers as it exits;
  # then any it left.
  docker stop -t 30 "$LOAD_BALANCER" >/dev/null 2>&1 || true
  docker rm -f "$LOAD_BALANCER" >/dev/null 2>&1 || true
  docker ps -aq --filter "label=io.x-k8s.cloud-provider-kind.cluster=$CLUSTER" | xargs docker rm -f >/dev/null 2>&1 || true
  kind delete cluster --name "$CLUSTER"
}

case "${1:-}" in
  up | create | install | wake | down) cluster_lock "$1" ;;
esac
# The subcommand runs in a subshell, so its own EXIT trap (install's reports) leaves the
# lock's alone; this shell, the lock's holder, releases it when the subshell ends.
(
case "${1:-}" in
  up) up ;;
  create) create ;;
  install) install ;;
  wake) wake ;;
  down) down "${2:-}" ;;
  *) echo "usage: $0 up|create|install|wake|down [--purge-backups]" >&2; exit 2 ;;
esac
)

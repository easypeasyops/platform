#!/usr/bin/env bash
# Schema-validate Kubernetes manifests for the Kubernetes floor and the next minor
# (kubeconform), then flag APIs the next minor removes (pluto): fails on a removed API,
# lists a deprecated one without failing (PT-194). ci.yml runs it on every manifest and
# rendered chart:
#
#   scripts/validate-manifests.sh deploy/secrets charts/service/tests/*/*.golden.yaml
#   helm template ... | scripts/validate-manifests.sh -
#
# Arguments are files, directories or - (stdin). kustomization.yaml files are skipped (they
# are kustomize's, not the API server's). From ci.yml's env: KUBECONFORM and PLUTO (images),
# CRDS (CRD schemas), K8S_VERSION (the floor) and K8S_NEXT (the next minor). Optional:
# K8S_NEXT_SCHEMAS, schemas to use for the next minor while kubeconform has none for it.
#
# The schemas come from raw.githubusercontent.com, which answers 503 for minutes at a time
# (PT-370). kubeconform keeps each one in <temp root>/kubeconform-schemas, which CI restores from
# an earlier run (.github/actions/schema-cache), and runs again after a pause when a download
# fails.
set -euo pipefail

: "${KUBECONFORM:?}" "${PLUTO:?}" "${CRDS:?}" "${K8S_VERSION:?}" "${K8S_NEXT:?}"
temp_root=${RUNNER_TEMP:-${TMPDIR:-/tmp}}
tmp=$(mktemp -d "$temp_root/validate.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
chmod 755 "$tmp" # pluto's image runs as nobody

paths=()
for arg in "$@"; do
  if [[ $arg == - ]]; then
    cat >"$tmp/stdin.yaml"
    arg=$tmp/stdin.yaml
  fi
  paths+=("$arg")
done

# The working directory and the temp root (where CI renders charts) are mounted at their own
# paths, so every argument means the same inside the container.
run() { docker run --rm -v "$PWD:$PWD:ro" -v "$temp_root:$temp_root:ro" -w "$PWD" "$@"; }

# One place to look for each kind: Kubernetes' own groups in kubeconform's default schemas, any
# other in CRDS. Asking one after the other would get a 404 for every custom resource, which
# kubeconform doesn't keep, so each run would still depend on the server.
raw=https://raw.githubusercontent.com
own='"v1" "apps" "batch" "autoscaling" "policy" "networking.k8s.io" "rbac.authorization.k8s.io"
  "storage.k8s.io" "scheduling.k8s.io" "coordination.k8s.io" "discovery.k8s.io" "events.k8s.io"
  "admissionregistration.k8s.io" "apiextensions.k8s.io" "apiregistration.k8s.io"
  "certificates.k8s.io" "node.k8s.io" "flowcontrol.apiserver.k8s.io"'
location="$raw/{{ if eq .Group ${own//$'\n'/ } }}yannh/kubernetes-json-schema/master/"
location+='{{ .NormalizedKubernetesVersion }}-standalone{{ .StrictSuffix }}/{{ .ResourceKind }}{{ .KindSuffix }}'
location+="{{ else }}${CRDS#"$raw/"}/{{ .Group }}/{{ .ResourceKind }}_{{ .ResourceAPIVersion }}{{ end }}.json"

schemas=$temp_root/kubeconform-schemas
mkdir -p "$schemas"
kept() { find "$schemas" -type f | wc -l | tr -d ' '; }
before=$(kept)

# kubeconform, again while a download is what failed: a schema that isn't there, or a manifest
# that doesn't match its schema, fails at once.
conform() {
  local pause rc
  for pause in 5 15 30 last; do
    rc=0
    run -v "$schemas:$schemas" "$KUBECONFORM" -cache "$schemas" "$@" | tee "$tmp/conform" || rc=$?
    if ((rc == 0)) || [[ $pause == last ]] || ! grep -q 'failed downloading schema' "$tmp/conform"; then
      return "$rc"
    fi
    echo "a schema download failed; trying again in $pause s"
    sleep "$pause"
  done
}

for version in "$K8S_VERSION" "${K8S_NEXT_SCHEMAS:-$K8S_NEXT}"; do
  echo "kubeconform, Kubernetes $version:"
  conform -strict -summary -kubernetes-version "$version" \
    -ignore-filename-pattern 'kustomization\.yaml$' -schema-location "$location" "${paths[@]}"
done
echo "schemas: $before from the cache, $(($(kept) - before)) downloaded"

echo "pluto, APIs deprecated or removed by Kubernetes $K8S_NEXT:"
for path in "${paths[@]}"; do
  if [[ -d $path ]]; then detect=(detect-files -d "$path"); else detect=(detect "$path"); fi
  run "$PLUTO" "${detect[@]}" --target-versions "k8s=v$K8S_NEXT" -o wide \
    --ignore-deprecations --ignore-unavailable-replacements
done

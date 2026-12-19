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

for version in "$K8S_VERSION" "${K8S_NEXT_SCHEMAS:-$K8S_NEXT}"; do
  echo "kubeconform, Kubernetes $version:"
  run "$KUBECONFORM" -strict -summary -kubernetes-version "$version" \
    -ignore-filename-pattern 'kustomization\.yaml$' -schema-location default \
    -schema-location "$CRDS/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json" \
    "${paths[@]}"
done

echo "pluto, APIs deprecated or removed by Kubernetes $K8S_NEXT:"
for path in "${paths[@]}"; do
  if [[ -d $path ]]; then detect=(detect-files -d "$path"); else detect=(detect "$path"); fi
  run "$PLUTO" "${detect[@]}" --target-versions "k8s=v$K8S_NEXT" -o wide \
    --ignore-deprecations --ignore-unavailable-replacements
done

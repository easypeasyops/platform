#!/usr/bin/env bash
# Grafana's images into a kind node, pulled on the host first: the kind e2e runs this in the
# background while the platform comes up (.github/workflows/reusable-kind-e2e.yml). Grafana's
# pod is created a few minutes in, on the platform's slowest path, and pulled its image there
# (about 20 s, PT-169); loaded ahead, the kubelet finds it (IfNotPresent). The images are read
# from the pinned kube-prometheus-stack, rendered with the kind values, so a chart bump moves
# them too. If this is late or fails, the kubelet pulls as before.
#
#   scripts/kind-preload-images.sh <kind cluster>
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cluster=${1:?usage: kind-preload-images.sh <kind cluster>}
t=$SECONDS
read -r repo digest < <(awk '
  /^charts:/ { charts = 1 }
  charts && /^  kubePrometheusStack:/ { pin = 1; next }
  pin && $1 == "repo:" { repo = $2 }
  pin && $1 == "digest:" { print repo, $2; exit }' "$ROOT/deploy/argocd/platform/values.yaml")
images=$(helm template monitoring "$repo@$digest" --namespace monitoring \
  --values "$ROOT/deploy/kind/monitoring-values.yaml" \
  --show-only charts/grafana/templates/deployment.yaml | sed -nE 's/^ *image: "?([^"]+)"?$/\1/p')
[[ -n "$images" ]] || { echo "preload: no image in Grafana's Deployment" >&2; exit 1; }
for image in $images; do docker pull -q "$image" >/dev/null; done
pulled=$((SECONDS - t))
# shellcheck disable=SC2086 # one argument per image
kind load docker-image $images --name "$cluster" >/dev/null
echo "preload: ${images//$'\n'/ } in kind at $(date -u +%H:%M:%SZ) (render and pull ${pulled}s, load $((SECONDS - t - pulled))s)"

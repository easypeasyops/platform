#!/usr/bin/env bash
# Grafana's images pulled into each kind node ahead of its pod: the kind e2e runs this in the
# background while the platform comes up (.github/workflows/reusable-kind-e2e.yml). Grafana's
# pod is created a few minutes in, on the platform's slowest path, and pulled its image there
# (25 s for 490 MB, PT-169); pulled ahead, the kubelet finds it (IfNotPresent). The node's own
# containerd pulls it (crictl), as the kubelet would: `kind load` of a `docker pull`ed image
# failed on CI (its import asks for every platform's layers, run 48442017629). The images are
# read from the pinned kube-prometheus-stack, rendered with the kind values, so a chart bump
# moves them too. If this is late or fails, the kubelet pulls as before.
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
for node in $(kind get nodes --name "$cluster"); do
  for image in $images; do docker exec "$node" crictl pull "$image" >/dev/null; done
done
echo "preload: ${images//$'\n'/ } in kind at $(date -u +%H:%M:%SZ) ($((SECONDS - t))s)"

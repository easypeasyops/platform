#!/usr/bin/env bash
# A kubeconfig for an AI agent: the laptop cluster, as the ServiceAccount agent-access/agent
# (deploy/platform/agent-access/: read only, no Secrets; docs/RUNBOOK.md, An agent's access
# to the cluster).
#
#   scripts/agent-kubeconfig.sh            # writes ~/.kube/agent.yaml (AGENT_KUBECONFIG overrides)
#   scripts/agent-kubeconfig.sh token      # what that kubeconfig runs: an ExecCredential
#
# The kubeconfig holds no token. Each time a client needs one it runs this script's `token`,
# which asks the API server, through your own context, for a one-hour token for the agent;
# on a 401 the client asks again. So nothing long-lived sits on disk. The file does hold the
# API server's address and CA, which a rebuild (`cluster.sh up`) or a Docker Desktop restart
# can change (the host port did on 2026-12-12): run this again then. The on-call check
# (scripts/oncall-check.py) runs it before each of its runs.
#
# This narrows what the agent's tools can do, not what a process running as you can do: one
# could read ~/.kube/config. Give the agent's MCP server this file, never the admin one.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CLUSTER=shortly # scripts/cluster.sh's
CONTEXT=${CONTEXT:-kind-$CLUSTER}
NS=agent-access SA=agent
OUT=${AGENT_KUBECONFIG:-$HOME/.kube/agent.yaml}
# Your kubeconfig, the one that has $CONTEXT. The token step runs under the agent's
# KUBECONFIG (kubectl passes its environment to an exec plugin), which has no $CONTEXT, so
# the file below names this one for it.
ADMIN_KUBECONFIG=${KUBECONFIG:-$HOME/.kube/config}

die() { echo "agent-kubeconfig: $*" >&2; exit 1; }

if [[ ${1:-} == token ]]; then
  token=$(kubectl --context "$CONTEXT" -n "$NS" create token "$SA" --duration 1h) \
    || die "no token for $NS/$SA: is the cluster up, and agent-access synced?"
  # No expirationTimestamp: the client keeps the token until the API server refuses it.
  printf '{"apiVersion":"client.authentication.k8s.io/v1","kind":"ExecCredential","status":{"token":"%s"}}\n' "$token"
  exit 0
fi
[[ $# -eq 0 ]] || { sed -n '5,6p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }

kubectl --context "$CONTEXT" -n "$NS" get serviceaccount "$SA" >/dev/null \
  || die "no ServiceAccount $NS/$SA in $CONTEXT: Argo CD hasn't synced agent-access yet"
cluster() { kubectl config view --raw --minify --context "$CONTEXT" -o jsonpath="{.clusters[0].cluster.$1}"; }
server=$(cluster server)
ca=$(cluster certificate-authority-data)
[[ -n $server && -n $ca ]] || die "context $CONTEXT has no server or CA"

mkdir -p "$(dirname "$OUT")"
umask 077
cat >"$OUT" <<EOF
# Written by scripts/agent-kubeconfig.sh: the laptop cluster as $NS/$SA, read only.
apiVersion: v1
kind: Config
clusters:
  - name: $CLUSTER
    cluster:
      server: $server
      certificate-authority-data: $ca
users:
  - name: $SA
    user:
      exec:
        apiVersion: client.authentication.k8s.io/v1
        command: $ROOT/scripts/agent-kubeconfig.sh
        args: [token]
        env: [{ name: CONTEXT, value: $CONTEXT }, { name: KUBECONFIG, value: $ADMIN_KUBECONFIG }]
        interactiveMode: Never
contexts:
  - name: agent@$CLUSTER
    context: { cluster: $CLUSTER, user: $SA }
current-context: agent@$CLUSTER
EOF
# Check the file as the agent would use it: it reads, and it doesn't read Secrets.
can() { KUBECONFIG=$OUT kubectl auth can-i "$@" --all-namespaces 2>/dev/null || true; }
[[ $(can list pods) == yes ]] || die "$OUT can't list pods: see the RUNBOOK section"
[[ $(can get secrets) == no ]] || die "$OUT can read Secrets: deploy/platform/agent-access grants too much"
echo "wrote $OUT: $NS/$SA reads the cluster, not its Secrets"

#!/usr/bin/env bash
# The priority drill (PT-380), on a throwaway kind cluster with the platform up:
#
#   scripts/priority-drill.sh
#
# Fills the cluster's CPU with pause pods, then asks for one more, twice:
#   1. no pod has a class: the new pod must stay Pending, as prod's did before the classes.
#      Without this step, a cluster with room to spare would pass the next one;
#   2. the filler is staging's and the new pod prod's: a filler pod must be evicted for it
#      (a Preempted event) and the prod pod must run.
# In a namespace of its own, gone at the end. Never on the laptop: it fills the node.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# kube, pass, die
# shellcheck source=scripts/lib/e2e-checks.sh
source "$ROOT/scripts/lib/e2e-checks.sh"

[[ "${GITHUB_ACTIONS:-}" == true ]] || die "CI only: it fills the cluster's nodes"

NS=priority-drill
IMAGE=registry.k8s.io/pause:3.10
STAYS_PENDING=30 # seconds the pod without a class is watched

finish() {
  local rc=$?
  if ((rc != 0)); then
    kubectl -n "$NS" get pods -o wide || true
    kubectl -n "$NS" get events --sort-by=.lastTimestamp | tail -20 || true
    kubectl describe nodes | sed -n '/^Allocated resources:/,/^Events:/p' || true
  fi
  kubectl delete namespace "$NS" --ignore-not-found --timeout=120s >/dev/null || true
}
trap finish EXIT

pod_spec() { # pod_spec <cpu> <class, or "">
  jq -nc --arg image "$IMAGE" --arg cpu "$1" --arg class "$2" '{
    terminationGracePeriodSeconds: 0,
    containers: [{name: "pause", image: $image, resources: {requests: {cpu: $cpu}}}]
  } + if $class == "" then {} else {priorityClassName: $class} end'
}

# More filler than fits: 40 pods of 250m, on a runner's 4 CPUs. Full once some are left
# Pending and the count that runs has stopped moving.
fill() { # fill <class, or "">
  local running="" before
  jq -nc --argjson spec "$(pod_spec 250m "$1")" '{
    apiVersion: "apps/v1", kind: "Deployment", metadata: {name: "filler"},
    spec: {replicas: 40, strategy: {type: "Recreate"}, selector: {matchLabels: {app: "filler"}},
      template: {metadata: {labels: {app: "filler"}}, spec: $spec}}}' |
    kubectl -n "$NS" apply -f - >/dev/null
  for _ in $(seq 1 30); do
    before=$running
    sleep 4
    running=$(kube -n "$NS" get pods -l app=filler -o json | jq --arg class "$1" '
      [.items[] | select((.spec.priorityClassName // "") == $class and .status.phase == "Running")] | length')
    if ((running > 1 && running < 40)) && [[ "$running" == "$before" ]]; then
      pass "the node is full: $running filler pods run, the rest are Pending (class: ${1:-none})"
      return 0
    fi
  done
  die "the filler (class: ${1:-none}) never settled below its 40 pods: $running run"
}

newcomer() { # newcomer <name> <class, or "">
  jq -nc --arg name "$1" --argjson spec "$(pod_spec 500m "$2")" \
    '{apiVersion: "v1", kind: "Pod", metadata: {name: $name}, spec: $spec}' |
    kubectl -n "$NS" apply -f - >/dev/null
}

kube create namespace "$NS" >/dev/null

fill ""
newcomer without-class ""
sleep "$STAYS_PENDING"
phase=$(kube -n "$NS" get pod without-class -o jsonpath='{.status.phase}')
[[ "$phase" == Pending ]] || die "without classes the pod is $phase, not Pending: the node wasn't full"
pass "without classes the new pod is still Pending after ${STAYS_PENDING}s: $(kube -n "$NS" get pod without-class \
  -o jsonpath='{.status.conditions[?(@.type=="PodScheduled")].message}')"
kube -n "$NS" delete pod without-class >/dev/null

fill staging
newcomer prod prod
kube -n "$NS" wait --for=condition=Ready pod/prod --timeout=90s >/dev/null ||
  die "the prod pod didn't run on a node full of staging"
# The event can trail the pod by a moment.
for _ in $(seq 1 10); do
  evicted=$(kube -n "$NS" get events --field-selector reason=Preempted -o json |
    jq -r '[.items[].involvedObject.name] | unique | join(" ")')
  [[ -z "$evicted" ]] || break
  sleep 2
done
[[ "$evicted" == filler-* ]] || die "the prod pod runs, but no filler pod was preempted (evicted: ${evicted:-none})"
pass "priority drill: the prod pod runs on a full node, in place of staging's $evicted"

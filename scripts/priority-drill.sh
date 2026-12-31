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

# The scheduler found no room for the pod; Pending alone is also a pod still starting.
UNSCHEDULABLE='any(.status.conditions[]?; .type == "PodScheduled" and .reason == "Unschedulable")'

# More filler than fits: 40 pods of 250m, on a runner's 4 CPUs. Full once each of them either
# runs or has no room.
fill() { # fill <class, or "">
  local running="" waiting=""
  jq -nc --argjson spec "$(pod_spec 250m "$1")" '{
    apiVersion: "apps/v1", kind: "Deployment", metadata: {name: "filler"},
    spec: {replicas: 40, strategy: {type: "Recreate"}, selector: {matchLabels: {app: "filler"}},
      template: {metadata: {labels: {app: "filler"}}, spec: $spec}}}' |
    kubectl -n "$NS" apply -f - >/dev/null
  for _ in $(seq 1 30); do
    sleep 4
    read -r running waiting < <(kube -n "$NS" get pods -l app=filler -o json | jq -r --arg class "$1" "
      [.items[] | select((.spec.priorityClassName // \"\") == \$class)]
      | \"\([.[] | select(.status.phase == \"Running\")] | length) \([.[] | select($UNSCHEDULABLE)] | length)\"")
    if ((running > 1 && waiting > 0 && running + waiting == 40)); then
      pass "the node is full: $running filler pods run, $waiting have no room (class: ${1:-none})"
      return 0
    fi
  done
  die "the filler (class: ${1:-none}) never filled the node: of 40 pods $running run, $waiting have no room"
}

newcomer() { # newcomer <name> <class, or "">
  jq -nc --arg name "$1" --argjson spec "$(pod_spec 500m "$2")" \
    '{apiVersion: "v1", kind: "Pod", metadata: {name: $name}, spec: $spec}' |
    kubectl -n "$NS" apply -f - >/dev/null
}

# A drill before this one may still be giving its CPU back, which would make room mid-check.
for _ in $(seq 1 30); do
  leaving=$(kube get namespaces -o json | jq -r '[.items[] | select(.status.phase == "Terminating") | .metadata.name] | join(" ")')
  [[ -n "$leaving" ]] || break
  sleep 4
done
[[ -z "$leaving" ]] || die "namespaces still terminating after 2 minutes: $leaving"

kube create namespace "$NS" >/dev/null

fill ""
newcomer without-class ""
sleep "$STAYS_PENDING"
pod=$(kube -n "$NS" get pod without-class -o json)
jq -e "$UNSCHEDULABLE" <<<"$pod" >/dev/null || die "without classes the pod got a place: the node wasn't full"
pass "without classes the new pod still has no place after ${STAYS_PENDING}s: $(jq -r \
  '.status.conditions[] | select(.type == "PodScheduled") | .message' <<<"$pod")"
kube -n "$NS" delete pod without-class >/dev/null

fill staging
newcomer prod prod
kube -n "$NS" wait --for=condition=Ready pod/prod --timeout=90s >/dev/null ||
  die "the prod pod didn't run on a node full of staging"
# Evicted for this pod, not for a platform pod that also came along: the event's message names
# the pod it made way for by its UID. It can trail the pod by a moment.
uid=$(kube -n "$NS" get pod prod -o jsonpath='{.metadata.uid}')
for _ in $(seq 1 10); do
  evicted=$(kube -n "$NS" get events --field-selector reason=Preempted -o json |
    jq -r --arg uid "$uid" '[.items[] | select(.message | contains($uid)) | .involvedObject.name] | unique | join(" ")')
  [[ -z "$evicted" ]] || break
  sleep 2
done
[[ "$evicted" == filler-* ]] || die "the prod pod runs, but no filler pod was preempted for it (evicted: ${evicted:-none})"
pass "priority drill: the prod pod runs on a full node, in place of staging's $evicted"

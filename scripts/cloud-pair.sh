#!/usr/bin/env bash
# The cloud runs on one commit, side by side (PT-158): the weekly schedule starts GKE's and
# EKS's on the same commit, and this is the table that says how each went.
#
#   scripts/cloud-pair.sh <sha>    # a Markdown table: cloud, result, duration, run
#
# For each cloud's workflow, its latest run on <sha> (a rerun's attempt counts as that run):
# its result, or its status while it goes on, and how long it took, teardown included
# (start to last update; the target is under 45 minutes). A cloud with no run on <sha>
# says so. Needs GH_TOKEN and GH_REPO, or a gh signed in, in the repository.
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 <sha>" >&2; exit 2; }
sha=$1

echo "### Cloud runs on ${sha:0:12}"
echo
echo "| Cloud | Result | Duration | Run |"
echo "|---|---|---|---|"
for cloud in GKE EKS; do
  workflow="$(tr '[:upper:]' '[:lower:]' <<<"$cloud")-e2e.yml"
  gh run list --workflow "$workflow" --commit "$sha" --limit 1 \
    --json status,conclusion,startedAt,updatedAt,url,event \
    | jq -r --arg cloud "$cloud" '
      if length == 0 then "| \($cloud) | no run | | |"
      else .[0] | (((.updatedAt | fromdate) - (.startedAt | fromdate)) / 60 | floor) as $m
        | "| \($cloud) | \(if .status == "completed" then .conclusion else .status end) | \(if .status == "completed" then "\($m) min" else "" end) | [\(.event)](\(.url)) |"
      end'
done

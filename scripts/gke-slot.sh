#!/usr/bin/env bash
# Is anything the GKE run installs new on main since the last run (PT-351)? gke-slots.yml
# asks on Wednesdays and Fridays, so a merge that starts no run of its own (gke-e2e.yml's
# push paths are the run's own files) has one within 3 days, and a slot with nothing new
# makes no cluster.
#
#   scripts/gke-slot.sh            # says what a slot would do
#   scripts/gke-slot.sh --start    # and starts the run: gh workflow run gke-e2e.yml --ref main
#
# The last run is the newest one on main that is going on or ended green or red, whatever
# started it: a cancelled or skipped one made no cluster. No such run: it starts one. With a
# run going on and another waiting it starts none: a third would cancel the one waiting
# (the gke-e2e concurrency group). Needs the full history (the last run's commit), and
# GH_TOKEN and GH_REPO, or a gh signed in, in the repository.
set -euo pipefail

# What scripts/cluster.sh installs on GKE. Not apps/: the apps' pins are theirs to prove.
installed=(deploy ':(exclude)deploy/profiles/eks' charts/service scripts/cluster.sh scripts/lib)

runs=$(gh run list --workflow gke-e2e.yml --branch main --limit 30 \
  --json databaseId,status,conclusion,headSha,url)
last=$(jq -r 'first(.[] | select(.status != "completed" or .conclusion == "success"
  or .conclusion == "failure")) | "\(.headSha) \(.url)"' <<<"$runs")
base=${last%% *}

if [[ -n $base ]]; then
  changed=$(git diff --name-only "$base" HEAD -- "${installed[@]}")
  if [[ -z $changed ]]; then
    echo "nothing new: what the run installs is as in the last run, on ${base:0:12} (${last#* })"
    exit 0
  fi
  echo "new since the last run, on ${base:0:12} (${last#* }):"
  echo "$changed"
else
  echo "no GKE run on main yet"
fi

if (($(jq '[.[] | select(.status != "completed")] | length' <<<"$runs") > 1)); then
  echo "a run is going on and another is waiting: not starting a third; the next slot looks again"
elif [[ ${1:-} == --start ]]; then
  gh workflow run gke-e2e.yml --ref main
  echo "started gke-e2e.yml on main"
else
  echo "would start gke-e2e.yml on main (without --start, nothing is started)"
fi

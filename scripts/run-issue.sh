#!/usr/bin/env bash
# A scheduled workflow's red run as a GitHub issue, one per workflow (PT-96, PT-140):
# GitHub's failure email goes to whoever last changed the cron, and links' nightly stayed
# red for nine nights behind it.
#
#   scripts/run-issue.sh red "<title>" ["<detail>"]  # opens the issue <title>, or comments on it while open
#   scripts/run-issue.sh green "<title>"             # closes the open issue <title> with a comment
#
# A red run's entry names the run, its ID and its first red step (job / step), read from
# the run's jobs, then the detail if given (PT-173: what a Terraform plan found). Run from
# a workflow's job with `issues: write` and `actions: read`, GH_TOKEN and GH_REPO set; the
# run is GitHub's own (GITHUB_SERVER_URL, GITHUB_REPOSITORY, GITHUB_RUN_ID,
# GITHUB_RUN_ATTEMPT, GITHUB_SHA). From the laptop (no GITHUB_RUN_ID: PT-232's drill, with
# GH_REPO set), the entry is the date, the host and the detail: there is no run to link.
set -euo pipefail

usage() { echo "usage: $0 red|green <title> [<detail>]" >&2; exit 2; }
[[ ($# -eq 2 || $# -eq 3) && "$1" =~ ^(red|green)$ ]] || usage
colour=$1 title=$2 detail=${3:-}

number=$(gh issue list --state open --search "\"$title\" in:title" --json number,title \
  --jq "map(select(.title == \"$title\"))[0].number // empty")

if [[ -z "${GITHUB_RUN_ID:-}" ]]; then
  run="$(date -u +%F): a run on $(hostname -s)"
  if [[ "$colour" == green ]]; then
    if [[ -n "$number" ]]; then
      gh issue close "$number" --comment "$run passed${detail:+: $detail}. Closing."
    fi
  elif [[ -n "$number" ]]; then
    gh issue comment "$number" --body "$run failed. $detail"
  else
    gh issue create --title "$title" --body "$run failed. $detail"
  fi
  exit 0
fi
run_url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
run="$(date -u +%F): [run]($run_url) (run ID $GITHUB_RUN_ID)"

if [[ "$colour" == green ]]; then
  if [[ -n "$number" ]]; then
    gh issue close "$number" --comment "$run passed on $GITHUB_SHA: closing."
  fi
  exit 0
fi

# The run's jobs in the order they ran; a lookup that fails still reports the run.
# shellcheck disable=SC2016 # $job is jq's
step=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/attempts/${GITHUB_RUN_ATTEMPT:-1}/jobs" \
  --jq '[.jobs[] | select(.conclusion == "failure") | .name as $job
         | .steps[] | select(.conclusion == "failure") | "\($job) / \(.name)"][0] // empty' \
  || true)
body="$run failed on $GITHUB_SHA. First red step: ${step:-none found, see the run}."
if [[ -n "$detail" ]]; then
  body+=$'\n\n'"$detail"
fi
if [[ -n "$number" ]]; then
  gh issue comment "$number" --body "$body"
else
  gh issue create --title "$title" --body "$body"
fi

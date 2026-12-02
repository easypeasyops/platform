#!/usr/bin/env bash
# A scheduled workflow's red run as a GitHub issue (PT-96): GitHub's failure email goes to
# whoever last changed the cron, and links' nightly stayed red for nine nights behind it.
#
#   scripts/run-issue.sh red "<title>"   # opens the issue <title>, or comments on it while open
#
# Run from a workflow's job with `issues: write`, GH_TOKEN and GH_REPO set; the run is
# GitHub's own (GITHUB_SERVER_URL, GITHUB_REPOSITORY, GITHUB_RUN_ID, GITHUB_SHA).
set -euo pipefail

usage() { echo "usage: $0 red <title>" >&2; exit 2; }
[[ $# -eq 2 && "$1" == red ]] || usage
title=$2

run_url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
body="$(date -u +%F): [run]($run_url) failed on $GITHUB_SHA."
number=$(gh issue list --state open --search "\"$title\" in:title" --json number,title \
  --jq "map(select(.title == \"$title\"))[0].number // empty")
if [[ -n "$number" ]]; then
  gh issue comment "$number" --body "$body"
else
  gh issue create --title "$title" --body "$body"
fi

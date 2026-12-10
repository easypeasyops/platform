#!/usr/bin/env bash
# A CI alert in the platform's Slack channel (PT-158): a red cloud run, or a reaper that
# deleted what a run left.
#
#   SLACK_BOT_TOKEN=... scripts/ci-slack.sh "<text>"
#
# Posts <text> to #platform-alerts, where Alertmanager's platform alerts go, as the same bot
# (chat.postMessage; RUNBOOK, Slack alerts). Without a token (the repository secret
# SLACK_BOT_TOKEN isn't set) it says so and succeeds: the run's issue still reports it. The
# token never goes on a command line.
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 <text>" >&2; exit 2; }
CHANNEL=${SLACK_CHANNEL:-#platform-alerts}

if [[ -z "${SLACK_BOT_TOKEN:-}" ]]; then
  echo "no SLACK_BOT_TOKEN: not posted to $CHANNEL: $1"
  exit 0
fi
body=$(jq -cn --arg channel "$CHANNEL" --arg text "$1" '{channel: $channel, text: $text}')
# The token reaches curl as its config on stdin (-K -), never as an argument.
reply=$(curl -fsS --retry 3 -K - https://slack.com/api/chat.postMessage \
  -H "Content-Type: application/json; charset=utf-8" --data "$body" \
  <<<"header = \"Authorization: Bearer $SLACK_BOT_TOKEN\"")
# Slack answers 200 with ok: false for a refused post (not_in_channel, invalid_auth).
if [[ "$(jq -r .ok <<<"$reply")" != true ]]; then
  echo "Slack refused the post to $CHANNEL: $(jq -r .error <<<"$reply")" >&2
  exit 1
fi
echo "posted to $CHANNEL"

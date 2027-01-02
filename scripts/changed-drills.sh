#!/usr/bin/env bash
# Which of a cloud run's drills a PR changes, for ci.yml's drills-e2e to run on kind (PT-349):
#
#   git diff --name-only HEAD^1 HEAD | scripts/changed-drills.sh   # ["canary"]; [] for none
#   scripts/changed-drills.sh --all
#
# Prints a JSON list, in the order a cloud run takes them: alert, slack, canary,
# sample-limit, new-app; then priority, which only kind runs.
# Not here: the node and upgrade drills, which only a cloud runs (RUNBOOK, A platform PR's
# drills on kind), and the restore drill, which the nightly runs on kind.
set -euo pipefail

alert_slack='scripts/lib/alert-drill\.sh|scripts/cloud-run\.sh|scripts/cloud/kind\.sh'
all='scripts/lib/e2e-checks\.sh|scripts/changed-drills\.sh|\.github/workflows/drill-e2e\.yml'

changed=""
[[ "${1:-}" == --all ]] || changed=$(cat)
touches() { [[ "$all_drills" == 1 ]] || grep -qxE "$1" <<<"$changed"; }
all_drills=0
if [[ "${1:-}" == --all ]] || touches "$all"; then all_drills=1; fi

drills=()
if touches "$alert_slack"; then drills+=(alert slack); fi
if touches 'scripts/canary-drill\.sh'; then drills+=(canary); fi
if touches 'scripts/sample-limit-drill\.sh'; then drills+=(sample-limit); fi
if touches 'scripts/cloud-new-app\.sh'; then drills+=(new-app); fi
if touches 'scripts/priority-drill\.sh|deploy/platform/priority-classes/.*'; then drills+=(priority); fi
jq -nc '$ARGS.positional' --args ${drills[@]+"${drills[@]}"}

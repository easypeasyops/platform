#!/usr/bin/env bash
# terraform-plan.yml's report (PT-173, PT-342): turns the two plans' results into the run's
# issue, through scripts/run-issue.sh.
#
#   scripts/terraform-plan-report.sh   # env: GCP_RESULT, GCP_KIND, GCP_PLAN, AWS_RESULT,
#                                      # AWS_KIND, AWS_PLAN, GITHUB_SHA, and run-issue.sh's
#
# A plan's kind is scripts/terraform-drift.sh's: pending (a merge changed the foundation
# and waits for its by-hand apply), changes (it differs from main), failed.
# - Nothing red: closes "Terraform plan is red" and any "Terraform plan awaits apply of
#   <sha>".
# - Only changes, one of them pending: "Terraform plan awaits apply of <this sha>", closing
#   an older one, so one issue names the commit to apply.
# - Only changes while such an issue is open (the weekly run before the apply): a comment
#   on it, not a drift issue.
# - Anything else: "Terraform plan is red".
set -euo pipefail

red="Terraform plan is red"
awaits="Terraform plan awaits apply of"
run_issue="$(dirname "$0")/run-issue.sh"

detail=""
for plan in "${GCP_PLAN:-}" "${AWS_PLAN:-}"; do
  if [[ -n "$plan" ]]; then detail+="${detail:+$'\n\n'}$plan"; fi
done

failed=0 pending=0 other=0
for pair in "${GCP_RESULT:-}:${GCP_KIND:-}" "${AWS_RESULT:-}:${AWS_KIND:-}"; do
  [[ "${pair%%:*}" == failure ]] || continue
  failed=1
  case "${pair#*:}" in
    pending) pending=1 ;;
    changes) ;;
    *) other=1 ;;
  esac
done

# Open "awaits apply" issues, one "<number><TAB><title>" per line.
open=$(gh issue list --state open --search "\"$awaits\" in:title" --json number,title \
  --jq ".[] | select(.title | startswith(\"$awaits \")) | \"\(.number)\t\(.title)\"")

if ((failed == 0)); then
  "$run_issue" green "$red"
  while IFS=$'\t' read -r _ title; do
    if [[ -n "$title" ]]; then "$run_issue" green "$title"; fi
  done <<<"$open"
elif ((other == 0 && pending == 1)); then
  title="$awaits $GITHUB_SHA"
  while IFS=$'\t' read -r number old; do
    if [[ -n "$number" && "$old" != "$title" ]]; then
      gh issue close "$number" --comment "Superseded: main at $GITHUB_SHA awaits the apply now."
    fi
  done <<<"$open"
  "$run_issue" found "$title" "$detail"
elif ((other == 0)) && [[ -n "$open" ]]; then
  first=${open%%$'\n'*}
  "$run_issue" found "${first#*$'\t'}" "$detail"
else
  "$run_issue" red "$red" "$detail"
fi

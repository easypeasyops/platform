#!/usr/bin/env bash
# terraform-plan.yml's check of one foundation (PT-173): plan, and fail on any change.
#
#   scripts/terraform-drift.sh "<foundation>"   # in its initialised Terraform root
#
# Exits as `terraform plan -detailed-exitcode` does: 0 no changes, 1 the plan failed, 2
# drift. For the run's issue it sets the step output `summary`: drift lists what would
# change, by action and address and never a value (the repository is public); a failed
# plan says so.
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 <foundation>" >&2; exit 2; }
foundation=$1

code=0
terraform plan -input=false -lock-timeout=60s -detailed-exitcode -out=tfplan || code=$?

case $code in
  0) exit 0 ;;
  2)
    changes=$(terraform show -json tfplan | jq -r '
      [.resource_changes[]? | select(.change.actions != ["no-op"] and .change.actions != ["read"])
       | "- \(.change.actions | join("/")) `\(.address)`"] | .[]')
    summary="The $foundation drifted from main:"$'\n'"${changes:-- outputs only}"
    ;;
  *) summary="The $foundation's plan failed (exit $code): see the run." ;;
esac
{
  echo "summary<<EOF_SUMMARY"
  echo "$summary"
  echo "EOF_SUMMARY"
} >>"${GITHUB_OUTPUT:-/dev/null}"
exit "$code"

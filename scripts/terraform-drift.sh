#!/usr/bin/env bash
# terraform-plan.yml's check of one foundation (PT-173): plan, and fail on any change.
#
#   scripts/terraform-drift.sh "<foundation>"   # in its initialised Terraform root
#
# Exits as `terraform plan -detailed-exitcode` does: 0 no changes, 1 the plan failed, 2
# changes. For the run's issue (scripts/terraform-plan-report.sh) it sets the step outputs
# `kind` and `summary`. Changes are `pending` on a push that changed this foundation: main
# waits for its by-hand apply, it hasn't drifted (PT-342). Any other changes are
# `changes`, a failed plan `failed`. The summary lists what would change, by action and
# address and never a value (the repository is public), or says the plan failed.
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 <foundation>" >&2; exit 2; }
foundation=$1

code=0
terraform plan -input=false -lock-timeout=60s -detailed-exitcode -out=tfplan || code=$?

case $code in
  0) exit 0 ;;
  2)
    # Did the pushed commit change this root? Merges are squashed, one commit per push, and
    # the checkout fetches its parent (fetch-depth: 2). Actions' push event lists no files.
    # 1 is "it did"; an error (no parent) is no evidence, so it stays `changes`.
    kind=changes
    if [[ "${GITHUB_EVENT_NAME:-}" == push ]]; then
      touched=0
      git diff --quiet HEAD^ HEAD -- . 2>/dev/null || touched=$?
      if ((touched == 1)); then kind=pending; fi
    fi
    changes=$(terraform show -json tfplan | jq -r '
      [.resource_changes[]? | select(.change.actions != ["no-op"] and .change.actions != ["read"])
       | "- \(.change.actions | join("/")) `\(.address)`"] | .[]')
    if [[ "$kind" == pending ]]; then
      summary="The $foundation awaits the apply of $GITHUB_SHA, which would change:"
    else
      summary="The $foundation differs from main (a change made in the cloud, or a merge not applied yet):"
    fi
    summary+=$'\n'"${changes:-- outputs only}"
    ;;
  *)
    kind=failed
    summary="The $foundation's plan failed (exit $code): see the run." ;;
esac
{
  echo "kind=$kind"
  echo "summary<<EOF_SUMMARY"
  echo "$summary"
  echo "EOF_SUMMARY"
} >>"${GITHUB_OUTPUT:-/dev/null}"
exit "$code"

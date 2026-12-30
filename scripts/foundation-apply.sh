#!/usr/bin/env bash
# Applies a merged AWS foundation change after the owner approves it (PT-381,
# foundation-apply.yml). In the foundation's initialised Terraform root:
#
#   scripts/foundation-apply.sh plan             # sets the outputs kind, digest and summary
#   scripts/foundation-apply.sh apply <digest>   # plans again; applies only that same plan
#
# kind is `none` (nothing to apply), `apply` (waits for the approval) or `laptop`: the plan
# changes something the apply's role may not (infra/aws/foundation/ci-apply.tf), so nothing
# of it is applied here (RUNBOOK.md, The AWS foundation).
#
# The plan file is never kept between the two: the repository is public, and it holds values
# such as the budget's address. Its digest is, over what would change, that address left out.
set -euo pipefail

environment="foundation-apply"
foundation="AWS foundation"

usage() { echo "usage: $0 plan | apply <digest>" >&2; exit 2; }
die() { echo "::error::$*" >&2; exit 1; }

# GitHub makes an environment a workflow names, with no protection: no approval, no apply.
check_environment() {
  local rules
  rules=$(gh api "repos/$GITHUB_REPOSITORY/environments/$environment") ||
    die "The environment $environment doesn't exist: make it first (RUNBOOK.md, The AWS foundation)."
  jq -e '[.protection_rules[]? | select(.type == "required_reviewers") | .reviewers[]?] | length > 0' <<<"$rules" >/dev/null ||
    die "The environment $environment asks nobody's approval: nothing is applied."
  # AWS sees the environment, not the branch: only this keeps another branch's job out.
  jq -e '.deployment_branch_policy.custom_branch_policies == true' <<<"$rules" >/dev/null &&
    [[ "$(gh api "repos/$GITHUB_REPOSITORY/environments/$environment/deployment-branch-policies" \
      --jq '[.branch_policies[].name] | join(",")')" == main ]] ||
    die "The environment $environment admits more than main: nothing is applied."
}

# Sets code (terraform's: 0 no changes, 2 changes), changes and digest, and writes ./tfplan.
make_plan() {
  local json
  code=0
  terraform plan -input=false -lock-timeout=60s -detailed-exitcode -out=tfplan || code=$?
  ((code == 0 || code == 2)) || die "The $foundation's plan failed (exit $code)."
  # A move or an import alone is a `no-op`, but it changes the state.
  json=$(terraform show -json tfplan | jq -cS '{
    resources: [.resource_changes[]?
      | select((.change.actions != ["no-op"] and .change.actions != ["read"]) or .previous_address or .change.importing)
      | {address, type, previous_address, actions: .change.actions, change: .change}],
    outputs: [.output_changes // {} | to_entries[] | select(.value.actions != ["no-op"])]}')
  if [[ -n "${TF_VAR_budget_email:-}" ]]; then json=${json//"$TF_VAR_budget_email"/<budget email>}; fi
  digest=$(sha256sum <<<"$json" | cut -d' ' -f1)
  changes=$(jq -r '.resources[] | "- \(.actions | join("/")) `\(.address)`"' <<<"$json")
  # What the apply's role may change: the budget, and roles other than its own.
  laptop=$(jq -r '.resources[]
    | select((.type | IN("aws_budgets_budget", "aws_iam_role", "aws_iam_role_policy", "aws_iam_role_policy_attachment") | not)
        or (.address | test("^aws_iam_role[a-z_]*\\.ci_apply")))
    | "- `\(.address)`"' <<<"$json")
}

[[ $# -ge 1 ]] || usage
case $1 in
  plan)
    [[ $# -eq 1 ]] || usage
    check_environment
    make_plan
    if ((code == 0)); then
      kind=none summary="The $foundation: no changes."
    elif [[ -n "$laptop" ]]; then
      kind=laptop
      summary="The $foundation needs an apply from the laptop (RUNBOOK.md): CI may not change"$'\n'"$laptop"
    else
      kind=apply
      summary="Approving applies this to the $foundation:"$'\n'"${changes:-- outputs only}"$'\n\n'"Plan \`${digest:0:12}\`."
    fi
    {
      echo "kind=$kind"
      echo "digest=$digest"
      echo "summary<<EOF_SUMMARY"
      echo "$summary"
      echo "EOF_SUMMARY"
    } >>"${GITHUB_OUTPUT:-/dev/null}"
    echo "$summary" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
    ;;
  apply)
    [[ $# -eq 2 && -n "$2" ]] || usage
    check_environment
    # An approval can wait for days: a newer merge has its own run, with its own plan.
    git fetch --quiet --depth=1 origin main
    git diff --quiet HEAD FETCH_HEAD -- . ||
      die "main has a newer $foundation than this run: approve that one's run instead."
    make_plan
    [[ "$digest" == "$2" ]] ||
      die "The plan is not the one approved (${digest:0:12}, approved ${2:0:12}): nothing was applied. Run the workflow again and read its plan."
    [[ -z "$laptop" ]] || die "The plan changes what only the laptop may: nothing was applied."
    ((code == 0)) || terraform apply -input=false -lock-timeout=60s tfplan
    ;;
  *) usage ;;
esac

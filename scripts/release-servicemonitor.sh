#!/usr/bin/env bash
# Release servicemonitor and deploy it to ops, start to finish (/platform-release, steps 1 to 4):
# the version PR, the tag, the release run, the image's verification, the ops PR and the
# rollout. It PUSHES THE TAG servicemonitor/v<version>: run it only once the owner's go-ahead
# names that tag.
#
#   scripts/release-servicemonitor.sh <version> <notes file> [--after <pr>]
#
# <notes file>: line 1 is what the release ships in a few words, for the two PR titles
# ("the namespace profile in the Overview's details (PT-401)"); the rest is the description's
# list, one line per PR or ticket. --after <pr>: wait for that PR to merge first, so the tag
# holds it.
#
# Run it in the background from a worktree of your own with nothing uncommitted: it switches
# to servicemonitor-<version>, then servicemonitor-ops-<version>. It stops at the first step
# that fails and says which; a version that was tagged is never re-tagged (the fix is a new
# patch). Each line it prints is a step that finished.
set -Eeuo pipefail
# Not in a $(...): the trap runs there even for a failure that an `if` or `||` handles, such as a
# rollout check that is tried again. One that isn't handled fails its line out here too.
trap '[ "$BASH_SUBSHELL" -gt 0 ] || echo "STOPPED: line $LINENO failed" >&2' ERR

V=${1:?version, such as 0.22.1}
NOTES=${2:?notes file}
AFTER=
if [ $# -gt 2 ]; then
  [ "$3" = --after ] || { echo "unknown argument: $3" >&2; exit 2; }
  AFTER=${4:?--after needs a PR number}
fi

ROOT=$(git rev-parse --show-toplevel)
cd "$ROOT"
# shellcheck source=scripts/lib/platform-config.sh
. scripts/lib/platform-config.sh
R=$(platform_config github.org)/$(platform_config github.repo)
TAG=servicemonitor/v$V
TOOL=tools/servicemonitor
OPS=$TOOL/deploy/envs/ops.yaml
WHAT=$(head -1 "$NOTES")
SHIPS=$(tail -n +2 "$NOTES")

die() {
  echo "STOPPED: $*" >&2
  exit 1
}

# Waits for a PR to merge: about 30 minutes, stopping at a failed check or a closed PR.
merged() {
  local state failed empty=0
  for _ in $(seq 1 40); do
    state=$(gh pr view "$1" --repo "$R" --json state --jq .state 2>/dev/null) || state=
    [ "$state" = MERGED ] && return 0
    [ "$state" = CLOSED ] && die "#$1 was closed"
    # No answer is an error to report, not "not merged yet".
    [ -n "$state" ] || { empty=$((empty + 1)); [ "$empty" -lt 3 ] || die "gh can't read #$1"; }
    # gh exits non-zero while a check is failing or pending: its output is what counts.
    failed=$(gh pr checks "$1" --repo "$R" --json name,bucket \
      --jq '.[] | select(.bucket == "fail") | .name' 2>/dev/null || true)
    [ -z "$failed" ] || die "#$1 has a failed check: $failed"
    sleep 45
  done
  die "#$1 did not merge in 30 minutes"
}

# Opens a PR for the current branch with squash auto-merge, and prints its number.
propose() {
  local url
  git push -q -u origin HEAD 2>/dev/null || die "pushing the branch for '$1' failed"
  url=$(gh pr create --repo "$R" --base main --title "$1" --body "$2" 2>/dev/null | tail -1)
  [ -n "$url" ] || die "opening the PR '$1' failed"
  gh pr merge "${url##*/}" --repo "$R" --squash --auto >/dev/null 2>&1 ||
    die "turning on auto-merge for #${url##*/} failed"
  echo "${url##*/}"
}

[ -z "$(git status --porcelain)" ] || die "this worktree has uncommitted changes"
git fetch -q origin --tags
[ -z "$(git ls-remote --tags origin "$TAG")" ] || die "$TAG exists: release a new patch"
[ -z "$AFTER" ] || merged "$AFTER"

# 1. The version PR.
git fetch -q origin
PREV=$(git show "origin/main:$TOOL/pyproject.toml" | sed -n 's/^version = "\(.*\)"/\1/p')
grep -q "# servicemonitor/v$PREV\$" <<<"$(git show "origin/main:$OPS")" ||
  die "ops doesn't run v$PREV, the last version: deploy that first"
git switch -q -c "servicemonitor-$V" origin/main
sed -i.bak "s/^version = \"$PREV\"/version = \"$V\"/" "$TOOL/pyproject.toml"
rm "$TOOL/pyproject.toml.bak"
(cd "$TOOL" && uv lock -q)
[ "$(git diff --numstat | wc -l | tr -d ' ')" = 2 ] || die "the version change isn't two files"
git commit -qam "servicemonitor $V${COMMIT_TRAILER:+

$COMMIT_TRAILER}"
pr=$(propose "servicemonitor $V: $WHAT" "servicemonitor $V: the version only (\`pyproject.toml\`, \`uv.lock\`).

What the release ships since $PREV:

$SHIPS

**On the cluster:** nothing changes on merge. The owner approved the tag \`$TAG\`; the ops deploy is its own PR after the release.")
echo "version PR #$pr"
merged "$pr"

# 2. The tag, on the merge commit.
sha=$(gh pr view "$pr" --repo "$R" --json mergeCommit --jq .mergeCommit.oid)
git fetch -q origin
git merge-base --is-ancestor "$sha" origin/main || die "$sha is not on main"
grep -q "^version = \"$V\"" <<<"$(git show "$sha:$TOOL/pyproject.toml")" || die "$sha is not version $V"
git tag "$TAG" "$sha"
git push -q origin "$TAG" 2>/dev/null || die "pushing $TAG failed"
echo "tagged $sha"

# 3. The release run, its digest, and the image's verification.
run=
for _ in $(seq 1 12); do
  run=$(gh run list --repo "$R" --workflow release.yml -L 5 --json databaseId,headBranch \
    --jq "[.[] | select(.headBranch == \"$TAG\")][0].databaseId // empty" 2>/dev/null) || run=
  [ -n "$run" ] && break
  sleep 10
done
[ -n "$run" ] || die "release.yml started no run for $TAG"
gh run watch "$run" --repo "$R" --exit-status >/dev/null 2>&1 ||
  die "release run $run failed: https://github.com/$R/actions/runs/$run"
digest=$(gh release view "$TAG" --repo "$R" | grep -o 'sha256:[0-9a-f]\{64\}' | head -1) || digest=
[ -n "$digest" ] || die "the release's notes have no digest"
out=$(scripts/verify-image.sh "ghcr.io/$R/servicemonitor@$digest" 2>&1) ||
  die "scripts/verify-image.sh did not pass $digest: ${out##*$'\n'}"
echo "run $run, $digest, verified"

# 4. The ops PR, and the rollout.
git fetch -q origin
git switch -q -c "servicemonitor-ops-$V" origin/main
sed -i.bak "s|^  digest: sha256:[0-9a-f]* # servicemonitor/v$PREV\$|  digest: $digest # $TAG|" "$OPS"
rm "$OPS.bak"
[ "$(git diff --numstat | wc -l | tr -d ' ')" = 1 ] || die "the ops change isn't one file"
git commit -qam "servicemonitor-ops: release $V${COMMIT_TRAILER:+

$COMMIT_TRAILER}"
pr=$(propose "servicemonitor-ops: release $V, $WHAT" "servicemonitor-ops from v$PREV to v$V.

- Image: \`ghcr.io/$R/servicemonitor@$digest\`, from release run https://github.com/$R/actions/runs/$run; \`scripts/verify-image.sh\` passes on it.
- What it ships:

$SHIPS

**On the cluster:** on merge, servicemonitor-ops rolls to the new image. Back out by reverting this PR.")
echo "ops PR #$pr"
merged "$pr"
for _ in $(seq 1 12); do
  if out=$(scripts/app-status.sh servicemonitor-ops --expect "$digest" 2>&1); then
    echo "$out" | tail -1
    exit 0
  fi
  sleep 30
done
die "servicemonitor-ops is not on $digest after 6 minutes: ${out##*$'\n'}"

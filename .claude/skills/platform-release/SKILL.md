---
name: platform-release
scope: platform
stage: ship
description: Release the service chart (service/vX.Y.Z) or a tool that lives in this repo (tools/<tool>, such as servicemonitor or deploybot: <tool>/vX.Y.Z). Open the version PR, push the tag on the owner's go-ahead, confirm the release published and verifies, then hand the chart's digest to /platform-chart-pin or deploy the tool to ops. Use when they say "release the chart", "cut a chart release", "release 0.3.0", "Yes, release 0.8.0", "show me the command to tag", "push the tag", "tag the release" or "tag is pushed, continue".
---

# Release the chart or a tool

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<key>` is `atlassian.project` (lowercase in branch and ref names).

Which one: the request names it ("the chart", "servicemonitor", "deploybot"); a bare version
that fits more than one, ask. `<tool>` is a folder of `tools/` with a `pyproject.toml`
(dbcanary has none: nothing to release).

| | Service chart | A tool |
|---|---|---|
| Path | `charts/service` | `tools/<tool>` |
| Version | `Chart.yaml` `version` | `pyproject.toml` `version`, then `uv lock -q` there |
| Branch, PR title | `release-chart-<v>`, `service chart <v>` | `<tool>-<v>`, `<tool> <v>: <what it ships> (<key>-n, …)` |
| Tag, workflow | `service/v<v>`, `release-chart.yml` | `<tool>/v<v>`, `release.yml` |
| Verify the digest | `gh attestation verify oci://ghcr.io/<org>/charts/service@<digest> --owner <org> --signer-workflow <platform>/.github/workflows/release-chart.yml` | `scripts/verify-image.sh ghcr.io/<platform>/<tool>@<digest>` |
| Then | `/platform-chart-pin`, app by app | the ops deploy, step 4 |

## 1. Version PR

1. `git fetch origin --tags`, the last tag (`git tag -l '<prefix>/v*' --sort=-v:refname | head -1`)
   and what changed since (`git log --oneline <last>..origin/main -- <path>`). Nothing:
   stop and say so. No version given: propose one. A fix is patch, a new optional value
   minor; a value removed or renamed, or a default that changes what renders for an app
   that doesn't set it, major (the chart's `CHANGELOG.md` rule; and expand, migrate,
   contract). Read it from the change, not from PR titles: `git diff <last>..origin/main --
   charts/service/values.schema.json` for removed keys, and `git diff --stat <last>..origin/main
   -- charts/service/tests` for goldens whose render moved.
   Then the open PRs that touch `<path>`: `gh pr list --state open --json number,title,files
   -q '.[] | select(any(.files[]; .path | startswith("<path>/"))) | "#\(.number) \(.title)"'`.
   One the release is meant to ship (the request names it, or it is the same work's last
   piece): commit the bump locally, wait in the background for that PR to merge, then merge
   `origin/main` in and open the version PR, so the tag holds it. Any other: name it and go on.
2. On the branch from `origin/main`, change only the version: `git diff --stat` shows one
   line in each version file. Chart: `CHANGELOG.md` has a `## <v>` section with a line for
   each change since the last tag (feature PRs add theirs; add what's missing here, the
   only other file this PR touches). The goldens normalise the chart version, so
   `scripts/chart-golden.sh` passes unchanged.
3. The description: one line per PR or ticket (#n, what it does for apps or on the page),
   "On the cluster: nothing changes on merge", and that the tag waits on the owner. Squash
   auto-merge.

## 2. Tag

After the merge, check:

- Chart: in a worktree detached at the merge commit,
  `scripts/release-chart.sh check service/v<v>` (the workflow's own gate: tag matches
  `Chart.yaml`, commit on `origin/main`, goldens match, version not in the registry).
- A tool: the merge commit is on `origin/main`, and
  `git show "<merge-sha>:tools/<tool>/pyproject.toml" | grep ^version` says `<v>`
  (release.yml refuses a tag that disagrees). With the sha in a variable, write `${sha}:`:
  zsh reads the `:t` of `$sha:tools` as a modifier.
- `git ls-remote --tags origin <tag>` is empty.

Then show:

```bash
git fetch origin && git tag <tag> <merge-sha> && git push origin <tag>
```

Push it only when the owner's go-ahead names this tag ("Yes, release 0.8.0" covers that one;
"carry on" covers none). Otherwise end with `wrap_up`, "Push <tag>" first, or wait for
"it's pushed". A burned version (published, or in the registry) is never re-tagged: the fix
is a new patch.

## 3. The release

1. `gh run list --repo <platform> --workflow <workflow> -L 3`, then
   `gh run watch <id> --exit-status` in the background. If it fails, quote the failing
   step (a tool's Trivy scan fails a fixable HIGH or CRITICAL before anything is
   published).
2. The digest: the `sha256:` line of `gh release view <tag> --repo <platform>`.
3. Verify it with the table's command: exit 0 means verified (the attestation prints
   nothing when it passes).
4. A tool's first release: its GHCR package must be public, or the pod can't pull it. Private:
   the owner changes it in the package's settings.

**Chart:** report the version, digest, release link and verify result, and the apps whose
`apps/*/envs/*.yaml` `chart.version` is older. End with `wrap_up`,
`/platform-chart-pin <app> <v>` for staging first.

## 4. A tool: deploy to ops

1. Branch `<tool>-ops-<v>`: set `image.digest` in `tools/<tool>/deploy/envs/ops.yaml`,
   keeping the form of its comment (`# servicemonitor/v<v>`, `# deploybot v<v>`), and
   nothing else. A release that needs a newer chart (0.9.0 needed 1.10.0, #424) also needs
   `/platform-chart-pin <tool> <chart>`: say so.
2. Title `<tool>-ops: release <v>, <summary> (<key>-n)`; the description gives from
   and to, the digest and its release run, and that on merge `<tool>-ops` rolls to
   the new image. Squash auto-merge (ops isn't prod).
3. After the merge, `scripts/app-status.sh <tool>-ops --expect <digest>` exits 0
   (recheck for a minute or two) and the tool works: servicemonitor,
   http://servicemonitor.localhost:8090/ answers; deploybot, its pod is Ready (connected to
   Slack) and the owner's `/shortly status` answers. servicemonitor: a new
   field in `/api/problems` may not show live: an empty `[]` is a healthy answer, and the
   digest built from the tagged commit carries its tests. Still failing after a few
   minutes, or the tool broken: revert the ops PR (`git revert` on a branch, squash
   auto-merge), confirm with `--expect <old digest>`, then read why. The tag stays; the fix
   is a new patch. Then
   check each ticket's "Done when" on the live tool, close it (`/platform-ticket`), and
   delete both branches.

Report the version, digest, release link, verify result, both PRs and when ops rolled.

## servicemonitor in one run

Once the owner's go-ahead names the tag, `scripts/release-servicemonitor.sh <v> <notes file>
[--after <pr>]` does steps 1 to 4 up to the rollout: run it in the background from your own
worktree (it switches branches), with the commit trailer the session uses in
`COMMIT_TRAILER`. The notes file's first line is what the release ships, for both PR
titles; the rest is the description's list. Each line it prints is a step that finished,
and `STOPPED: ...` names the one that didn't: carry on from there by hand with the steps
above. What it doesn't do is yours: propose the version (step 1.1), name the open PRs it
won't wait for, say when a newer chart is needed, check the live page and each "Done
when", close the tickets and delete both branches.

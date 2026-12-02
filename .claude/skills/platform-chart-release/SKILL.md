---
name: platform-chart-release
description: Release a new version of the service chart. Open the version-bump PR, give Emrah the exact tag command, then confirm the release published and hand its digest to /platform-chart-pin. Use when he says "release 0.3.0", "release the chart", "cut a chart release", "show me the command to tag", or "tag is pushed, continue".
---

# Release the service chart

A release is a PR that bumps `charts/service/Chart.yaml`'s `version`. After it merges, a
`service/vX.Y.Z` tag goes on its merge commit, and `release-chart.yml` checks, publishes,
attests and writes the release notes. A published version is immutable: never re-tag, and
never delete and re-push. A fix is a new version.

The argument is the version (`1.8.0`). If none is given, propose one from the changes
since the last release: chart changes on `main` since the last `service/v*` tag. A new
value is minor, a fix is patch, and a removed or renamed value is major. Removing or
renaming also needs the expand, migrate, contract steps from `CLAUDE.md`.

## 1. Bump PR

1. Find the last release with `gh release list --repo easypeasyops/platform` (the latest
   `service chart X.Y.Z`). Then list what's in this one:
   `git log --oneline service/v<last>..origin/main -- charts/service`.
   If nothing changed in the chart, stop and say so.
2. In a branch `release-chart-<version>` from `origin/main`, set `version:` in
   `charts/service/Chart.yaml`. Change nothing else. If goldens carry the version, update
   them with `UPDATE=1 scripts/chart-golden.sh`.
3. Run `scripts/chart-golden.sh` and the chart's tests. Then open the PR with title
   `service chart <version>`. In the description, list the changes since the last release
   as one line per PR (#number and what it does for apps). Turn on squash auto-merge. A
   bump doesn't change the cluster: say so.

## 2. Tag: Emrah's go-ahead

After the PR merges, check these before showing the command:

- `release-chart.yml`'s own gate passes at the merge commit: in a worktree detached at
  `<merge-sha>`, `scripts/release-chart.sh check service/v<version>`. It checks the tag
  matches `Chart.yaml`, the commit is on `origin/main`, the goldens match, and the version
  isn't in the registry yet.
- The tag doesn't exist yet: `git ls-remote --tags origin service/v<version>` is empty.

Then show the exact commands in a `bash` block:

```bash
git fetch origin && git tag service/v<version> <merge-sha> && git push origin service/v<version>
```

Push it yourself only when Emrah says to, for this tag. One go-ahead covers only the tags
it names. Otherwise wait for him to say it's pushed.

## 3. Confirm the release

1. Watch the run: `gh run list --repo easypeasyops/platform --workflow release-chart.yml --limit 1`,
   then `gh run watch <id>`. If it fails, quote the failing step's error. If the version is
   already burned (it published, or the registry has it), the fix is a new patch version,
   not a re-tag.
2. Read the notes with `gh release view service/v<version> --repo easypeasyops/platform`,
   and take the digest (`sha256:...`).
3. Verify the provenance:
   ```bash
   gh attestation verify oci://ghcr.io/easypeasyops/charts/service@<digest> --owner easypeasyops \
     --signer-workflow easypeasyops/platform/.github/workflows/release-chart.yml
   ```
   It prints nothing when it passes, so check the exit code: 0 means it verified.

Report the version, digest, release link and verify result. Then say which apps would move
to it. That's every `apps/*/envs/*.yaml` whose `chart.version` is older. End with
`wrap_up`, offering `/platform-chart-pin <app> <version>` for staging as the first button.

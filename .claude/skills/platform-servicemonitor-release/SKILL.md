---
name: platform-servicemonitor-release
description: Release servicemonitor, the tool in this repo (tools/servicemonitor), and deploy it to its one environment, ops. Open the version PR, push the servicemonitor/vX.Y.Z tag on Emrah's go-ahead, confirm release.yml published the image, then move servicemonitor-ops to its digest and verify it on the cluster. Use when he says "release 0.8.0", "Yes, release 0.8.0", "push the tag" or "tag the release" about servicemonitor. Not for the service chart (service/v* tags, release-chart.yml): that is /platform-chart-release, and servicemonitor-ops' chart pin is /platform-chart-pin.
---

# Release and deploy servicemonitor

Four steps, as in git log: the feature PRs, then `servicemonitor <version>: …` (the
version PR), the tag `servicemonitor/v<version>` on its merge commit, and
`servicemonitor-ops: release <version>, …` (the deploy PR). The tag is Emrah's call: push
it only when he says so for that tag. "Yes, release 0.8.0" covers `servicemonitor/v0.8.0`
only, and "carry on" covers no tag. A published version is immutable: never move, delete
or re-push a tag. A fix is a new patch version.

The argument is the version. If none is given, propose one from what changed:

```bash
git fetch origin --tags
git tag -l 'servicemonitor/v*' --sort=-v:refname | head -1         # the last release
git log --oneline servicemonitor/v<last>..origin/main -- tools/servicemonitor
```

New behaviour is minor and a fix is patch. Nothing changed means stop and say so.

## 1. Version PR

1. In a branch `servicemonitor-<version>` from `origin/main`, set `version` in
   `tools/servicemonitor/pyproject.toml`, then `(cd tools/servicemonitor && uv lock -q)`.
   `git diff --stat` must show those two files and one line each. Change nothing else.
2. Title: `servicemonitor <version>: <what it ships> (PT-n, …)`. Description: one line per
   ticket with its PRs (#n) and what it does on the page, then "On the cluster: nothing
   changes on merge", and that the tag waits on Emrah's go-ahead. Turn on squash
   auto-merge.

## 2. Tag: Emrah's go-ahead

After the merge, check:

- the merge commit is on `origin/main`;
- `git show <merge-sha>:tools/servicemonitor/pyproject.toml | grep ^version` says the new
  version (release.yml refuses a tag that disagrees);
- `git ls-remote --tags origin servicemonitor/v<version>` is empty.

Then show the command in a `bash` block, and run it only on his go-ahead for this tag:

```bash
git fetch origin && git tag servicemonitor/v<version> <merge-sha> && git push origin servicemonitor/v<version>
```

## 3. The release

1. The tag starts "Release tool image" (`release.yml`): it checks the tag against
   `pyproject.toml` and `main`, builds, scans with Trivy (HIGH and CRITICAL with a fix
   fail it before anything is published), pushes `ghcr.io/easypeasyops/platform/servicemonitor`
   (amd64 and arm64, tags `X.Y.Z` and `X.Y`), attests it, runs `scripts/verify-image.sh`
   and writes the release "servicemonitor <version>" with the digest.
   `gh run list --repo easypeasyops/platform --workflow release.yml -L 3`, then
   `gh run watch <id> --exit-status`. If it fails, quote the failing step.
2. The digest: `gh release view servicemonitor/v<version> --repo easypeasyops/platform`
   (the `sha256:` line). Check it the way the deploy gate does:
   `scripts/verify-image.sh ghcr.io/easypeasyops/platform/servicemonitor@<digest>`
   (exit 0 means it verified).

## 4. Deploy PR (ops)

1. In a branch `servicemonitor-ops-<version>` from `origin/main`, set `image.digest` in
   `tools/servicemonitor/deploy/envs/ops.yaml` to the digest, with the comment
   `# servicemonitor/v<version>`. Change nothing else. The chart pin in
   `apps/servicemonitor/envs/ops.yaml` is a separate PR (/platform-chart-pin). If the
   release needs a newer chart, as 0.9.0 needed chart 1.10.0 (#424), say so and open
   that one too.
2. Title: `servicemonitor-ops: release <version>, <summary> (PT-n)`. Description: the
   version it moves from and to, the digest and the release run it came from, and what
   changes on the cluster on merge: servicemonitor-ops rolls to the new image. Turn on
   squash auto-merge: ops isn't a `prod.yaml`.

## 5. Verify

Use read-only checks on `kind-shortly`, rechecking for a minute or two after the merge:

```bash
kubectl --context kind-shortly -n argocd get application servicemonitor-ops \
  -o jsonpath='{.status.sync.status} {.status.health.status}{"\n"}'
kubectl --context kind-shortly -n servicemonitor-ops get pods \
  -o jsonpath='{range .items[*]}{.metadata.name} {.spec.containers[0].image} {.status.phase}{"\n"}{end}'
```

The step is done when the app is Synced and Healthy, the pod runs the new digest, and
http://servicemonitor.localhost:8090/ answers. Then check each ticket's "Done when" on the
live page, comment on it, move it to Done, and delete both branches.

Report the version, the digest, the release link, the verify result, both PRs and when ops
rolled (America/Los_Angeles). If the tag is still waiting, end with `wrap_up`, and put
"Push servicemonitor/v<version>" first.

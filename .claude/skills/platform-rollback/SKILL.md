---
name: platform-rollback
scope: platform
stage: run
description: >-
  Roll an app environment back to the release before the one it runs: find that release and its digest, open the rollback PR in the app's repo (its own rollback workflow or promote script where it has one), then check read-only that the environment runs that digest, Synced, Healthy and Ready. Use when the owner says "roll back shortly staging", "aipostit prod is broken, roll it back", "go back to v0.7.2", "rollback rust-hello" or "dry run a rollback of shortly staging". Not for moving the service chart's pin forward (/platform-chart-pin) or a roll forward with a fix (a new release).
---

# Roll back a release

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<space>` is `atlassian.space`.

The how and why are the `<space>` page "Roll back a release"
(find it by title: `searchConfluence` with `space = "<space>" AND type = page AND title = "Roll back a release"`, cloudId `atlassian.cloudId`):
read it first, and follow it where this skill is silent. What an environment runs is the
`image.digest` in the app's own `apps/<app>/deploy/envs/<env>.yaml`, on its repo's `main`;
a rollback is a PR there that puts the previous release's digest back. Roll back first,
investigate second.

Arguments: `<app> <env> [<version>] [--dry-run]`. The version defaults to the release
before the one the environment runs. `--dry-run` does every step up to the PR, prints the
change it would make, and opens nothing.

- **The owner's call:** merging a prod rollback PR (never auto-merge it), and going back more
  than one release when the one before is also bad.
- **Not here:** the chart pin (`/platform-chart-pin`), and `kubectl` against the
  environment: git is the deploy. Git or GitHub down mid-incident is break glass, the
  RUNBOOK's "Break glass: turn auto-sync off", and the owner's.

## 1. Where the environment is

1. In this repo, `apps/<app>/envs/<env>.yaml`: the app's repo (`values.repoURL`) and its env
   file (the last of `values.files`). `enabled: false` means the environment is off: there
   is nothing running to roll back; say so and stop.
2. What it runs now, from the app's repo:
   `gh api repos/<org>/<repo>/contents/<env file> --jq .content | base64 -d`. The
   `image.digest` line, its `# <app> vX.Y.Z` comment, and `image.repository` if it has one.
3. On the cluster, read-only: `scripts/app-status.sh <app>-<env>`. Quote it: it is the
   "before" the rollback is measured against.
4. Did the release cause it? Its deploy time (the env file's last commit, step 2) against
   when the trouble began, in `owner.timezone`. Unchanged since before the trouble: a
   rollback won't help. Say so, and name what did change instead (a platform merge on
   `main`, the chart pin, the database) before opening a PR; the owner's explicit "roll it
   back" still goes ahead, with what you saw.
5. The chart pin caused it in prod (`apps/<app>/envs/prod.yaml` here moved just before):
   roll the chart back instead, in this repo. A PR that puts the digest prod ran before back
   in `chart:` (with its version) and retires the one it leaves: add it to
   `apps/<app>/retired-digests.yaml` under `retired:` with a comment naming its version and
   this PR (RUNBOOK, Prod chart pins). The `apps` check then refuses that digest in prod
   until a PR removes it from the list, which is the owner saying it was fixed. No auto-merge:
   tell the owner it is ready, then check it as in section 4.

## 2. The release to go back to

1. The release before: `gh release list --repo <org>/<repo>`, the tag before the
   current one with the same `<app>/` prefix (older ones may have none). Cross-check with
   the env file's history:
   `gh api "repos/<org>/<repo>/commits?path=<env file>&per_page=10"` and the digests
   those commits wrote: the previous release this environment ran should be that one. If
   they disagree, say so and take the one the environment ran.
2. Its digest and image from the release's notes:
   `gh release view <tag> --repo <org>/<repo> --json body -q .body | grep -oE '[a-z0-9./-]+@sha256:[0-9a-f]{64}' | head -1`.
3. Its provenance: `scripts/verify-image.sh <image>@<digest>` (the apps' deploy gate) must
   pass and name `refs/tags/<tag>`. If it fails, stop and quote it: CI would refuse the PR.
4. The database: list the migrations between the two releases (their notes, or
   `gh api repos/<org>/<repo>/compare/<old tag>...<new tag> --jq '.files[].filename' | grep -i migrat`).
   Any there: the old release runs against a schema the new one changed (the guide, "The
   database isn't rolled back"). Say which, and ask the owner before the PR.

## 3. The PR

Use the app's own tool where it has one; otherwise the hand edit. Each keeps the line's
`# <app> vX.Y.Z` comment, which the app's workflows read.

| The app's repo has | Run |
|---|---|
| `.github/workflows/rollback.yml` (links: shortly; hotel_social_posts: aipostit) | `gh workflow run rollback.yml -R <org>/<repo> -f app=<app> -f env=<env>`; its PR is on `rollback/<app>-<env>-<version>` within about 20 s. Staging and prod only |
| `apps/<app>/scripts/promote.sh` (links: shortly, for a release other than the previous one) | In the app's checkout beside this one, from its `main`: `apps/<app>/scripts/promote.sh <env> <image>@<digest> --pr` (it verifies provenance again, and refuses a prod digest staging never ran) |
| Neither (rust-hello, app-template apps, ops environments) | A branch `rollback/<app>-<env>-<version>` from the app's `main`; set `image.digest` (and `image.repository` if the release names another), comment `# <app> vX.Y.Z, rolled back`; nothing else. Title "deploy: <app> <env> rolls back to <version>" |

`--dry-run` stops here: print the env file's line before and after, the release, its
provenance result and the migrations found, and open nothing.

The description names the release rolled back from and to, both digests, why (the owner's
words), and the migrations check. Staging and ops: `gh pr merge <n> -R <org>/<repo> --auto --squash`
(the rollback workflow's PR does this itself). **Prod: no auto-merge**: tell the owner it is
ready, with the link. Bad in both: prod's PR first, then staging's.

## 4. Check it

After the merge, Argo CD applies it within one or two minutes:
`scripts/app-status.sh <app>-<env> --expect <digest>` exits 0 (Synced, Healthy, every pod
Ready and on the digest). Rerun before calling it stuck; then quote the Application's
conditions. A canary that aborted showed Degraded; the rollback makes it Healthy again.

Healthy isn't fixed: check the symptom that started it is gone, and quote the check (the
owner's failing request tried again, or the app hostname's 5xx at the front door over the
last 5 minutes, queried as `/platform-request-trace` does), and the alerts firing in its
namespace, `scripts/alerts-firing.sh <app>-<env>` (none, or none from the trouble; it covers
what isn't HTTP). Still there: the release
wasn't the cause; say so rather than rolling back further.

Report the environment, from and to (versions and digests), the PR, the times (trouble
began, rollback dispatched, every pod ready, symptom gone), the migrations check and the
symptom check. For prod, propose an issue in the app's repo for the bad release, with
those times and the evidence: its fix is the app's, in its repo. The rolled-back release
stays bad until a fixed one ships: say so, and that rolling forward is the guide's "Roll
forward again".

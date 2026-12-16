---
name: platform-pod-refused
scope: platform
stage: run
description: Diagnose a pod an admission policy refused in an app's namespace, read only. Find the denial, name the policy and rule under deploy/policies/ with its message quoted, and say who fixes it, the app (its values, in its repo) or the platform (a PR here, naming the images it newly admits). Use when the owner says "a webhook denied the request", "my pod was refused", "no new pods in aipostit-staging", "the sync failed, denied", "why won't links-prod roll out" or "kind e2e failed with admission webhook".
---

# A refused pod

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<space>` is `atlassian.space`, `<context>` is `cluster.context`.

The steps are the `<space>` guide "My pod was refused"
(find it by title: `searchConfluence` with `space = "<space>" AND type = page AND title = "My pod was refused"`, cloudId `atlassian.cloudId`),
and the messages, causes and break glass are `docs/RUNBOOK.md`, "Admission policy refuses
pods". Read both from `main`; don't copy them here.

Read only. Run every command with `--context <context>` and quote what you see. Never
`kubectl apply`, `edit`, `patch`, `delete` or `rollout restart`: a fix is a PR, and a
restart or break glass is proposed and waits for the owner's yes.

## 1. Find the denial

The namespace is `<app>-<env>` (or the kind e2e's, from its log).

```bash
kubectl --context <context> -n <ns> get events --sort-by=.lastTimestamp | grep -i -E 'denied|webhook' | tail
kubectl --context <context> -n argocd get application <app>-<env> -o jsonpath='{.status.operationState.message}'
kubectl --context <context> get imagevalidatingpolicy,validatingpolicy
kubectl --context <context> -n kyverno get pods
```

An event older than an hour is gone from the API: find it in the logs (Logs, Kubernetes
events: `involvedObject.namespace:=<ns> reason:=FailedCreate`). No denial at all means
it isn't a refusal: say so and stop (`scripts/app-status.sh <app>-<env>` shows the rest).
A kind e2e failure: the message is in the run's log (`gh run view <id> --log-failed`).

Then the impact, before the cause:

- **One app or all:** `kubectl --context <context> get events -A --sort-by=.lastTimestamp | grep -i -E 'denied|failed calling webhook' | tail`.
  The same refusal in several namespaces is the platform's (a policy change, Kyverno
  down): lead with that, every app's rollout is blocked.
- **Still serving:** `scripts/app-status.sh <app>-<env>`. A refusal blocks new pods only;
  the running ones keep serving. Ready pods falling (old ones replaced and refused) is an
  outage: say so first, and the fastest fix wins (step 3).

## 2. Name the policy and rule

Match the quoted message to its source in `deploy/policies/` on `origin/main`
(`git grep -n '<a few words of it>' origin/main -- deploy/policies`):

| Message starts | Policy | Rule |
| --- | --- | --- |
| `image not allowed in the namespaces of app` | `app-allowed-images` (`allowed-images.yaml`) | the `refused` images |
| `our images must be a release digest` | `require-release-provenance` | signed provenance from the repo's `release.yml` |
| `does not have a digest` | `require-release-provenance` | `verifyDigest: true` (Kyverno's own message, not in the file) |
| `provenance names a different repository` | `require-release-provenance` | provenance's repo is the image's |
| `an app image must be ghcr.io/<org>/<repo>/<app>` | `require-release-provenance` | the app's own `<app>/vX.Y.Z` tag |
| `provenance is not from a GitHub Actions workflow build` | `require-release-provenance` | build type |
| `failed to evaluate policy: failed to get imagedata` | `require-release-provenance` | it errored, it didn't refuse: Kyverno couldn't reach `ghcr.io` or Sigstore |
| `failed calling webhook`, `context deadline exceeded` | none: Kyverno itself | fails closed |

A `SuccessfulCreate` for the same object after the denial means a retry got through (a
network blip, often after the laptop slept): say so, nothing to fix. A message the table
doesn't have: name the file and the `message` it came from. For a
provenance refusal, `scripts/verify-image.sh <ref>` says why the image fails.

## 3. Who fixes it

- **The app:** a tag, a CI build, a child digest instead of the release's index digest, or
  an unreleased image. The fix is the release digest in the app's values, in its own
  repo: describe the change, don't make it from here.
- **The platform:** an image the app really needs is outside the allowlist. The fix is a
  PR to `deploy/policies/allowed-images.yaml` that says which images it newly admits
  (`CLAUDE.md`, This repo is an API). A policy changed shortly before the first denial
  (`git log origin/main --since=<a day before it> -- deploy/policies`) and now refuses what
  it admitted: the platform broke the contract, and the fix is reverting or widening that
  change, not the app's values. Kyverno down or unable to reach `ghcr.io` or
  Sigstore: the RUNBOOK's restart, proposed.
- **Suspicious:** provenance from another repo, an app image from another app's tag, a
  non-workflow build. Don't fix it: report who pushed the image (`gh api` on the
  package's versions) and stop for the owner.

## 4. Check the fix

Once the fix is merged (or the restart done), `scripts/app-status.sh <app>-<env>` exits 0
and step 1's events show no new denial, and `scripts/alerts-firing.sh <app>-<env>` shows no
alert left from it (a Deployment short of replicas, a CronJob that didn't run). Quote all
three; a fix not seen working is a guess.

## 5. Report

The namespace, the refused object and image, the message quoted, the policy and rule with
their file, the impact (one app or all, still serving or not), who fixes it, and the fix (a
PR here, or the change the app needs). Say what you couldn't see (an expired event, the
logs not reachable).

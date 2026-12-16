# This repo's part of /platform-ideas

`/platform-ideas` is generic; this file holds what only this platform knows. The skill
loads it after `platform.yaml`, so `<context>` means the same here.

## More evidence

- **Radar:** the latest six rows of `docs/radar/scores.json` (`score`, `gaps`, `next`) and
  the rubric in its `meta`. The goal is 5 on every axis under the stricter rubric of
  2026-12-15 (a 5 is proven on a scheduled cloud run); the lowest axis counts most. Each
  idea names the radar axis it raises.
- **Docs:** `docs/DESIGN.md` and `docs/RUNBOOK.md`: TODO, "later", "not yet", "by hand".
- **Cluster** (if up): `kubectl --context <context> get pods -A`: restarts, pending pods,
  memory pressure.

## The goal

A platform its apps can rely on, that takes more apps and clusters without more hand work,
and that one engineer can keep changing safely: proven on scheduled kind and cloud runs,
not only on the laptop. Weigh ideas by what they do for those three, then by the lowest
radar axis (name it in the evidence). Laptop-only conveniences (sleep, local speed) rank
low unless they block one of the three.

Practices this platform doesn't have yet are good candidates, for example: error budgets
and burn-rate alerts per app, PodDisruptionBudgets and topology spread, backup restore
tests, progressive delivery for every app, per-namespace resource quotas, autoscaling,
upgrade automation with version-skew checks, contract tests for the reusable workflows and
the chart. Check each against the board and `origin/main` first.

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

A fast loop on a laptop cluster. Laptop-sleep and production-grade HA rank low unless the
evidence is strong. Mix the ideas: one that raises the lowest radar axis, one that removes
a hand step, one that teaches a new practice (SLO alerting, policy tests, chaos drills,
SBOM diffing, preview environments, cost or resource budgets).

# This repo's part of /platform-ticket

`/platform-ticket` and its house format are generic; this file holds this repo's examples.
The skill loads it after `platform.yaml`.

## Examples

- **A wrong premise:** "File a ticket for the Kyverno policy migration" (2026-12-01) had
  nothing to migrate; the real gap became PT-134.
- **A duplicate of shipped work:** PT-296 repeated PT-190's cooldown, shipped six days
  before, because only open tickets were searched.
- **Evidence that covers less than asked:** PT-121's caveat line, "2 days, not 7".
- **A Done ticket that was a decision:** PT-197 (an EKS run's cost per run) was closed as
  won't do: it needs advanced AWS features, which would remove the spend limit. A new
  ticket for the same gap would reopen that decision.
- **A gap read from the code only:** PT-309's Problem says so, and its first "Done when"
  confirms it on a real run.
- **Good models of the house format:** PT-134, PT-135 and PT-145; epics named as outcomes,
  PT-114 and PT-136; a Problem ending with where it was found, "Found while writing
  PT-138's tests (#451)".

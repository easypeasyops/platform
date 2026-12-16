# This repo's part of /platform-board

`/platform-board` is generic; this file holds what only this platform knows. The skill
loads it after `platform.yaml`, so `<context>` means the same here.

## Evidence

- **Done when**, besides files and CI: `kubectl --context <context> get ...` and Argo CD
  sync, read only.
- **By hand now:** a dispatched cloud run (say its cost) or a drill
  (`scripts/oncall-drill.py`: it breaks oncall-drill's staging while it runs), one cluster
  load at a time.
- **Not built yet:** PT-248, for the agent's shipped and reverted fixes.
- **May never happen:** PT-140's red reaper.

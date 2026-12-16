---
paths:
  - ".claude/skills/**"
  - ".claude/agents/**"
  - ".claude/project/**"
---

# Skills and agents

After a change under `.claude/skills` or `.claude/agents`, regenerate `.claude/catalog.json`
in the same PR (`scripts/gen_skill_catalog.py`).

Give every skill and agent a `scope:` in its frontmatter: `generic` when it would work in
another repo with its own `platform.yaml`, `platform` when it knows this platform.

A `scope: generic` skill holds no platform specifics: what only this repo needs goes in
`.claude/project/<skill>.md`, which the skill loads with `!`cat``. The catalog counts that
file as part of the skill.

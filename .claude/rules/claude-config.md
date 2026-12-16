---
paths:
  - ".claude/skills/**"
  - ".claude/agents/**"
---

# Skills and agents

After a change under `.claude/skills` or `.claude/agents`, regenerate `.claude/catalog.json`
in the same PR (`scripts/gen_skill_catalog.py`).

Give every skill and agent a `scope:` in its frontmatter: `generic` when it would work in
another repo with its own `platform.yaml`, `platform` when it knows this platform.

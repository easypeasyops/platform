---
paths:
  - "scripts/gen_slo_rules.py"
  - "scripts/test-slo-generator.sh"
  - "tests/test_gen_slo_rules.py"
  - "**/slo-rules.values.yaml"
---

# SLO rules generator

After any `scripts/gen_slo_rules.py` output change or PyYAML bump, regenerate the
`slo-rules.values.yaml` fixtures in the same PR (`scripts/test-slo-generator.sh`).

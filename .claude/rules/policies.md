---
paths:
  - "deploy/policies/**"
  - "scripts/verify-image.sh"
  - "tests/test_admission_policies.py"
---

# Admission policies

- Change `deploy/policies/` and `scripts/verify-image.sh` together, in the same PR
  (`tests/test_admission_policies.py`).
- A policy change says in the PR which images it newly admits or refuses.

---
paths:
  - "deploy/argocd/**"
---

# Argo CD

The `platform` root Application syncs from git (`deploy/argocd/root/`, rendered by the
`platform-bootstrap` Application that `cluster.sh` applies): a change to it lands on merge.
Only a change to `deploy/argocd/platform-bootstrap.yaml` itself waits for the next `up`.

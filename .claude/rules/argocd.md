---
paths:
  - "deploy/argocd/**"
---

# Argo CD

The `platform` root Application syncs from git (`deploy/argocd/root/`, rendered by the
`platform-bootstrap` Application that `cluster.sh` applies): a change to it lands on merge.
So does one to `deploy/argocd/platform-bootstrap.yaml`, which the same chart renders (PT-352),
less the cluster's own values; a field removed from it waits for the next `up`. A parameter every cluster gets goes in the root chart's
`fixedParameters` as well as `cluster.sh`'s `root_params`; one a cluster chooses is in
`root_params` alone and waits for the next `up`.

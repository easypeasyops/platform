{{/*
Everything a platform child Application shares. `wave` orders the root's sync: Argo CD
applies a wave, waits until its Applications are Healthy (argocd-cm's Application health
check, deploy/kind/argocd-values.yaml), then starts the next.
  wave -2: the platform's AppProject, so a change to what the children may use is in
           place before them; the priority classes, which the other waves' pods name
  wave -1: External Secrets, so the Secrets wave 0's charts read can be made from git;
           cert-manager, so the Certificates wave 0's Barman Cloud plugin makes can be issued
  wave 0: the charts and the CRDs they ship; the secret store; also what needs only a fast chart's CRDs
          (the Gateway, the tool routes: the sync retry covers the few seconds' race)
  wave 1: what needs a slow chart running (the Kyverno policies: Kyverno's webhook; the
          platform's alerts: kube-prometheus-stack's CRDs)
On a fresh cluster the waves overlap: Argo CD waits only for children that report
Progressing, and a child that has never synced reports Missing, so the next wave's children
are created at once (CI, links #113). What orders them then is the sync retry below.
*/}}
{{- define "platform.meta" -}}
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: {{ .name }}
  namespace: argocd
  labels:
    app.kubernetes.io/part-of: platform
  annotations:
    argocd.argoproj.io/sync-wave: {{ .wave | quote }}
    # Diff against what the API server would store, not against the raw manifest: API
    # defaults and fields other controllers own (webhook caBundles, aggregated ClusterRole
    # rules) are not drift.
    argocd.argoproj.io/compare-options: ServerSideDiff=true
  # No resources-finalizer, on purpose: deleting a child Application (or the root) orphans
  # its resources instead of deleting the monitoring stack or the admission webhook. Remove
  # a component by deleting its resources, then its Application.
{{- end }}

{{/*
Automated sync with pruning and self-heal, like the app's environments. Server-side apply:
several of these charts ship CRDs too large for client-side apply's last-applied
annotation (kube-prometheus-stack, Kyverno, Envoy Gateway). `labels` become the
namespace's labels (Pod Security levels), set by Argo CD when it creates the namespace.
*/}}
{{- define "platform.syncPolicy" -}}
syncPolicy:
  automated: { prune: true, selfHeal: true }
  syncOptions:
    - CreateNamespace=true
    - ServerSideApply=true
  {{- with .labels }}
  managedNamespaceMetadata:
    labels:
      {{- toYaml . | nindent 6 }}
  {{- end }}
  # A webhook that isn't serving yet (Kyverno's, External Secrets') or a CRD that doesn't
  # exist yet refuses the first apply: retry instead of failing the sync. Often, and capped
  # at 30 s: a child that depends on another (secret-store on External Secrets' webhook,
  # backups on the store) starts at most 30 s after it could, not up to 2 minutes, and a
  # chain of them adds up (CI, links #113). 20 tries cover about 9 minutes.
  retry:
    limit: 20
    backoff: { duration: 5s, factor: 2, maxDuration: 30s }
{{- end }}

{{/* A chart from an OCI registry, pinned by digest, with its values file from git and,
with a `profile`, the profile's file of the same name over it (most charts have none);
`extra`: one more file from git synced with it (the ExternalSecret it reads), or a
`{a.yaml,b.yaml}` set of them in one directory. */}}
{{- define "platform.chartSources" -}}
sources:
  - repoURL: {{ .chart.repo }}
    targetRevision: {{ .chart.digest }} # {{ .chart.version }}
    path: .
    helm:
      releaseName: {{ .release }} # the name scripts/cluster.sh's helm install used
      valueFiles:
        - $values/{{ .values }}
        {{- with .root.Values.profile }}
        - $values/deploy/profiles/{{ . }}/{{ base $.values }}
        {{- end }}
      {{- if .root.Values.profile }}
      ignoreMissingValueFiles: true
      {{- end }}
      {{- with .valuesObject }}
      valuesObject:
        {{- toYaml . | nindent 8 }}
      {{- end }}
  - repoURL: {{ .root.Values.repoURL }}
    targetRevision: {{ .root.Values.revision }}
    ref: values
  {{- with .extra }}
  - repoURL: {{ $.root.Values.repoURL }}
    targetRevision: {{ $.root.Values.revision }}
    path: {{ dir . }}
    directory: { include: {{ base . | quote }} }
  {{- end }}
{{- end }}

{{- /*
A file from files/ with its runbook links made absolute: the alert rules and dashboards link
docs/RUNBOOK.md#<heading> relative to this repo (so the files and their promtool tests name no
org), and the on-call opens it on this repo's main, from repoURL (platform.yaml's, PT-275).
*/}}
{{- define "platform.file" -}}
{{- $runbook := printf "%s/blob/main/docs/RUNBOOK.md#" (trimSuffix ".git" .root.Values.repoURL) -}}
{{- .root.Files.Get .name | replace ": docs/RUNBOOK.md#" (printf ": %s" $runbook) | replace "\"docs/RUNBOOK.md#" (printf "\"%s" $runbook) -}}
{{- end }}

{{/*
Signing in through GitHub (components.githubLogin, PT-382; docs/DESIGN.md, Signing in to the
tools): Argo CD's values over deploy/kind/argocd-values.yaml. Both the client ID and the secret
come from the Secret argocd-github-login (deploy/github-login/); Argo CD fills in `$...`.
Everyone Dex lets in is in the org and gets the default role; the admin team, role:admin.
The default role is not the built-in role:readonly: that one also reads every pod's logs.
*/}}
{{- define "platform.argocdLogin" -}}
dex:
  enabled: true
  # Not measured yet (RUNBOOK, Node memory, says how): argocd-server, the same binary, plus
  # Dex. Its init container only copies a file.
  resources:
    requests: { cpu: 5m, memory: 96Mi }
    limits: { memory: 256Mi }
configs:
  cm:
    # The chart's preset is https; the front door serves plain HTTP on 127.0.0.1. GitHub's
    # callback and the session cookie's Secure flag follow it.
    url: http://{{ "{{ .Values.global.domain }}" }}
    dex.config: |
      connectors:
        - type: github
          id: github
          name: GitHub
          config:
            clientID: $argocd-github-login:client-id
            clientSecret: $argocd-github-login:client-secret
            teamNameField: slug
            orgs:
              - name: {{ .Values.org }}
      # GitHub is asked at sign-in only, so this is how long someone taken out of the org or
      # the team keeps what they had (Grafana: login_maximum_lifetime_duration, below).
      expiry: { idTokens: 24h }
  rbac:
    policy.default: role:org-reader
    policy.csv: |
      p, role:org-reader, applications, get, */*, allow
      p, role:org-reader, applicationsets, get, */*, allow
      p, role:org-reader, projects, get, *, allow
      p, role:org-reader, repositories, get, *, allow
      p, role:org-reader, clusters, get, *, allow
      g, {{ .Values.org }}:{{ .Values.githubLogin.adminTeam }}, role:admin
{{- end }}

{{/*
Grafana's values for the same. Its client ID and secret come from the environment: Grafana
starts without them (`optional`), where a file it can't read would stop it.
The team gets the org role Admin, not server admin: that would add managing users and the
login itself, which git and GitHub decide here. The break glass login has it.
*/}}
{{- define "platform.grafanaLogin" -}}
grafana.ini:
  auth:
    # As Argo CD's `expiry` above. It holds for every login, the admin's too.
    login_maximum_lifetime_duration: 1d
  auth.github:
    enabled: true
    allowed_organizations: {{ .Values.org }}
    role_attribute_path: "contains(groups[*], '@{{ .Values.org }}/{{ .Values.githubLogin.adminTeam }}') && 'Admin' || 'Viewer'"
    allow_assign_grafana_admin: false
envValueFrom:
  GF_AUTH_GITHUB_CLIENT_ID:
    secretKeyRef: { name: grafana-github-login, key: client-id, optional: true }
  GF_AUTH_GITHUB_CLIENT_SECRET:
    secretKeyRef: { name: grafana-github-login, key: client-secret, optional: true }
{{- end }}

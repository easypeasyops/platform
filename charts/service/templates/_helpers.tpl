{{- define "service.fullname" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* The app's name: its pods' app.kubernetes.io/name label, and so their selector. */}}
{{- define "service.name" -}}
{{- required "app.name: the app's name (its pods' app.kubernetes.io/name)" .Values.app.name -}}
{{- end -}}

{{/* app.kubernetes.io/part-of on every pod of the chart: app.partOf, else the app's name. */}}
{{- define "service.partOf" -}}
{{- .Values.app.partOf | default (include "service.name" .) -}}
{{- end -}}

{{- define "service.labels" -}}
app.kubernetes.io/name: {{ include "service.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ include "service.version" . | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "service.selectorLabels" -}}
app.kubernetes.io/name: {{ include "service.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/* Labels of a scheduled job's or a worker's pods, (dict "root" $ "name" <cronJobs or
     workers key>). Deliberately NOT the selector labels: a pod matching those is counted by
     the HPA (its CPU skews the average) and the PodDisruptionBudget. part-of ties every pod
     of the chart together for the database's network policy. */}}
{{- define "service.jobSelectorLabels" -}}
app.kubernetes.io/name: {{ include "service.name" .root }}-{{ .name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/part-of: {{ include "service.partOf" .root }}
{{- end -}}

{{/* Egress every pod of the chart needs: DNS, the database, and the app's Redis if it has
     one. Nothing else. DNS is kube-dns, or on GKE (Dataplane V2) the node's NodeLocal
     DNSCache pod, which answers what is sent to kube-dns's address. */}}
{{- define "service.egress" -}}
- to:
    - namespaceSelector:
        matchLabels: { kubernetes.io/metadata.name: kube-system }
      podSelector:
        matchLabels: { k8s-app: kube-dns }
    - namespaceSelector:
        matchLabels: { kubernetes.io/metadata.name: kube-system }
      podSelector:
        matchLabels: { k8s-app: node-local-dns }
  ports:
    - { port: 53, protocol: UDP }
    - { port: 53, protocol: TCP }
- to:
    {{- toYaml .Values.networkPolicy.databaseTo | nindent 4 }}
    {{- if .Values.database.cluster.enabled }}
    - podSelector: # the app's own Postgres (templates/database.yaml)
        matchLabels: { cnpg.io/cluster: {{ include "service.fullname" . }}-db }
    {{- end }}
  ports:
    - { port: {{ .Values.networkPolicy.databasePort }}, protocol: TCP }
{{- if .Values.redis.enabled }}
- to: # the app's Redis (templates/redis.yaml)
    - podSelector:
        matchLabels:
          {{- include "service.jobSelectorLabels" (dict "root" . "name" "redis") | nindent 10 }}
  ports:
    - { port: 6379, protocol: TCP }
{{- end }}
{{- if .Values.otel.endpoint }}
- to: # the platform's OpenTelemetry collector, where otel.endpoint sends the spans
    {{- toYaml .Values.networkPolicy.otelTo | nindent 4 }}
  ports:
    {{- range .Values.networkPolicy.otelPorts }}
    - { port: {{ . }}, protocol: TCP }
    {{- end }}
{{- end }}
{{- with .Values.networkPolicy.extraEgress }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* The URL of the app's Redis (redis.enabled), database 0. Env entries template it. */}}
{{- define "service.redisUrl" -}}
redis://{{ include "service.fullname" . }}-redis:6379/0
{{- end -}}

{{/* Image reference: digest wins over tag. Fails the render if neither is set. */}}
{{- define "service.image" -}}
{{- if .Values.image.digest -}}
{{ required "image.repository" .Values.image.repository }}@{{ .Values.image.digest }}
{{- else if .Values.image.tag -}}
{{ required "image.repository" .Values.image.repository }}:{{ .Values.image.tag }}
{{- else -}}
{{- fail "set image.digest (preferred) or image.tag" -}}
{{- end -}}
{{- end -}}

{{/*
Version for the app.kubernetes.io/version label. Label values allow only [A-Za-z0-9_.-],
max 63 chars — so a digest must lose its "sha256:" prefix (":" is illegal).
*/}}
{{- define "service.version" -}}
{{- if .Values.image.tag -}}
{{- .Values.image.tag | trunc 63 | trimSuffix "-" | trimSuffix "." -}}
{{- else -}}
{{- .Values.image.digest | trimPrefix "sha256:" | trunc 12 -}}
{{- end -}}
{{- end -}}

{{/* Renders an env list from values (`env`, or a scheduled job's own `env`), in order.
     Each string is a template (it may read other values, such as config.*, which env files
     override); an entry with `when` is rendered only if `when` renders to something other
     than "", "0" or "false". Call with (dict "root" $ "env" <list>). */}}
{{- define "service.envList" -}}
{{- $root := .root }}
{{- range .env }}
{{- if or (not (hasKey . "when")) (not (has (tpl (toString .when) $root) (list "" "0" "false"))) }}
- name: {{ .name }}
{{- if .secret }}
  valueFrom:
    secretKeyRef:
      name: {{ tpl .secret.name $root }}
      key: {{ tpl .secret.key $root }}
{{- else }}
  value: {{ tpl (toString .value) $root | quote }}
{{- end }}
{{- end }}
{{- end }}
{{- end -}}

{{/* The app's environment, shared by the app, the migration Job and the scheduled jobs. */}}
{{- define "service.env" -}}
{{- include "service.envList" (dict "root" . "env" .Values.env) }}
{{- end -}}

{{/* Restricted Pod Security Standard: what every container in this chart runs with. */}}
{{- define "service.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "service.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/* The fewest replicas that can be running: the HPA floor, or the fixed count. */}}
{{- define "service.minReplicas" -}}
{{- if .Values.autoscaling.enabled }}{{ .Values.autoscaling.minReplicas }}{{ else }}{{ .Values.replicaCount }}{{ end }}
{{- end -}}

{{/* "true" when a canary is judged by Prometheus analysis: only where Prometheus scrapes
     the app (the ServiceMonitor's condition). Empty otherwise: no metrics, no analysis. */}}
{{- define "service.canaryAnalysis" -}}
{{- if and .Values.canary.enabled (not .Values.suspended) .Values.monitoring.enabled (.Capabilities.APIVersions.Has "monitoring.coreos.com/v1/ServiceMonitor") }}true{{ end -}}
{{- end -}}

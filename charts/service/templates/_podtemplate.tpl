{{/* The app's pod template, shared by the Deployment and (canary.enabled) the Rollout, so
     the two can never drift. The Rollout adds rollouts-pod-template-hash itself. */}}
{{- define "service.podTemplate" -}}
metadata:
  labels:
    {{- include "service.selectorLabels" . | nindent 4 }}
    app.kubernetes.io/version: {{ include "service.version" . | quote }}
    app.kubernetes.io/part-of: {{ include "service.partOf" . }}
  annotations:
    prometheus.io/scrape: "true"
    prometheus.io/port: {{ .Values.config.metricsPort | quote }}
    prometheus.io/path: /metrics
spec:
  {{- with include "service.imagePullSecrets" . }}
  {{- . | nindent 2 }}
  {{- end }}
  {{- if .Values.rbac.clusterRead }}
  serviceAccountName: {{ include "service.fullname" . }} # templates/rbac.yaml
  automountServiceAccountToken: true
  {{- else }}
  automountServiceAccountToken: false # the app never talks to the Kubernetes API
  {{- end }}
  terminationGracePeriodSeconds: {{ .Values.terminationGracePeriodSeconds }}
  securityContext:
    {{- include "service.podSecurityContext" . | nindent 4 }}
  # Spread replicas across nodes so one node failure isn't an outage.
  topologySpreadConstraints:
    - maxSkew: 1
      topologyKey: kubernetes.io/hostname
      whenUnsatisfiable: ScheduleAnyway
      labelSelector:
        matchLabels:
          {{- include "service.selectorLabels" . | nindent 10 }}
  {{- with include "service.priorityClass" . }}
  {{- . | nindent 2 }}
  {{- end }}
  containers:
    - name: app
      image: {{ include "service.image" . }}
      imagePullPolicy: {{ .Values.image.pullPolicy }}
      ports:
        - name: http
          containerPort: 8000
        - name: metrics
          containerPort: {{ .Values.config.metricsPort }}
      env:
        {{- include "service.env" . | trim | nindent 8 }}
      securityContext:
        {{- include "service.containerSecurityContext" . | nindent 8 }}
      # startupProbe gates the other two, so a slow start isn't killed by liveness.
      startupProbe:
        httpGet: { path: /healthz, port: http }
        periodSeconds: 2
        failureThreshold: 30
      # Both probes are answered on the event loop, outside the request threadpool, so
      # an overloaded pod is still "alive" and still reports its DB reachability. 2 s
      # of timeout (default 1 s) absorbs CPU contention without hiding a wedged process.
      livenessProbe: # "restart me if wedged" — never checks the DB (see api.py)
        httpGet: { path: /healthz, port: http }
        periodSeconds: 10
        timeoutSeconds: 2
        failureThreshold: 3
      readinessProbe: # "send me traffic?" — DB down ⇒ out of rotation, not restarted
        httpGet: { path: /readyz, port: http }
        periodSeconds: 5
        timeoutSeconds: 2
        failureThreshold: 2
      lifecycle:
        preStop:
          # Kubernetes sends SIGTERM and removes the pod from endpoints *concurrently*.
          # Sleeping first lets routers stop sending traffic before uvicorn drains.
          sleep:
            seconds: {{ .Values.preStopSleepSeconds }}
      resources:
        {{- toYaml .Values.resources | nindent 8 }}
      {{- include "service.tmpMount" . | nindent 6 }}
  {{- include "service.podVolumesAndPlacement" . | nindent 2 }}
  {{- with .Values.affinity }}
  affinity:
    {{- toYaml . | nindent 4 }}
  {{- end }}
{{- end -}}


{{/* The pod-level settings of the app's pods, the migration Job's and the CronJobs'
     (PT-327): the same image, the same read-only root filesystem. Three pieces, as each sits at its own place
     in a pod spec. The pull secrets are empty unless imagePullSecrets is set: include them
     with `with`, so an empty one leaves no blank line. */}}
{{- define "service.imagePullSecrets" -}}
{{- with .Values.imagePullSecrets -}}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end -}}
{{- end -}}

{{/* The container's writable /tmp, from service.podVolumesAndPlacement's volume. */}}
{{- define "service.tmpMount" -}}
volumeMounts:
  - name: tmp
    mountPath: /tmp
{{- end -}}

{{/* The pod's priority class, by the environment's name (PT-380): prod's pods may evict staging's
     when a node is full. A tool's `ops` counts as staging, as no app's users wait for it. Any
     other name gets none: the platform has no class for it, and the API server refuses a pod
     that names one it doesn't have. */}}
{{- define "service.priorityClass" -}}
{{- with get (dict "prod" "prod" "staging" "staging" "ops" "staging") .Values.environment -}}
priorityClassName: {{ . }}
{{- end }}
{{- end -}}

{{/* The pod's /tmp volume, node selector and tolerations. */}}
{{- define "service.podVolumesAndPlacement" -}}
volumes:
  - name: tmp # read-only root FS; give Python a writable /tmp
    emptyDir:
      sizeLimit: 16Mi
{{- with .Values.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

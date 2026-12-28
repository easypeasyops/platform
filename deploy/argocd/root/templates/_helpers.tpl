{{/*
The bootstrap as git has it (deploy/argocd/platform-bootstrap.yaml, through a link: a chart
reads only its own files), as YAML.
*/}}
{{- define "root.bootstrap" -}}
{{- required "files/platform-bootstrap.yaml: missing" (.Files.Get "files/platform-bootstrap.yaml") }}
{{- end }}

{{/* This repo's URL: git's once the bootstrap manages itself, else what cluster.sh passed. */}}
{{- define "root.repoURL" -}}
{{- if .Values.selfManaged -}}
{{- (include "root.bootstrap" . | fromYaml).spec.source.repoURL }}
{{- else -}}
{{- required "repoURL: none set; scripts/cluster.sh passes this repo's URL from platform.yaml" .Values.repoURL }}
{{- end }}
{{- end }}

{{/*
The platform chart's parameters, as {"parameters": [...]}: what cluster.sh passed and, once
the bootstrap manages itself, git's own values over it, by name (`fixedParameters`, and the
org and repoURL from the bootstrap's URL). A parameter keeps its place, so the root only
changes when a value does.
*/}}
{{- define "root.parameters" -}}
{{- $params := .Values.parameters }}
{{- if .Values.selfManaged }}
{{- $url := include "root.repoURL" . }}
{{- $git := concat .Values.fixedParameters (list
      (dict "name" "org" "value" (index (splitList "/" $url) 3) "forceString" true)
      (dict "name" "repoURL" "value" $url "forceString" true)) }}
{{- $byName := dict }}
{{- range $git }}{{ $_ := set $byName .name . }}{{ end }}
{{- $merged := list }}
{{- $seen := dict }}
{{- range $params }}
{{- $merged = append $merged (get $byName .name | default .) }}
{{- $_ := set $seen .name true }}
{{- end }}
{{- range $git }}
{{- if not (hasKey $seen .name) }}{{ $merged = append $merged . }}{{ end }}
{{- end }}
{{- $params = $merged }}
{{- end }}
{{- dict "parameters" $params | toYaml }}
{{- end }}

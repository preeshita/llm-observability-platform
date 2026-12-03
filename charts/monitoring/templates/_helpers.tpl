{{/*
Labels for one component. Usage:
  {{- include "monitoring.labels" (dict "component" "prometheus" "root" $) | nindent 4 }}
"app: <component>" is kept: it is the existing selector and must not change.
*/}}
{{- define "monitoring.labels" -}}
app: {{ .component }}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/part-of: llm-observability
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version | replace "+" "_" }}
{{- end }}

{{/* Environment variables from a map, sorted by name. */}}
{{- define "monitoring.env" -}}
{{- range $key, $value := . }}
- name: {{ $key }}
  value: {{ $value | quote }}
{{- end }}
{{- end }}

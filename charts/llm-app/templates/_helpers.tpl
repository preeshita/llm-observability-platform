{{/*
Common labels for every resource.
"app" is kept because Prometheus discovers the Pods by the label app=llm-app.
*/}}
{{- define "llm-app.labels" -}}
app: {{ .Values.name }}
app.kubernetes.io/name: {{ .Values.name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end }}

{{/*
Selector labels. These must NOT change: a Deployment's selector cannot be
modified after creation, and the existing one is app=llm-app.
*/}}
{{- define "llm-app.selectorLabels" -}}
app: {{ .Values.name }}
{{- end }}

{{/* Common labels */}}
{{- define "entstack.labels" -}}
app.kubernetes.io/part-of: entstack
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{/* Selector labels for one component */}}
{{- define "entstack.selector" -}}
app.kubernetes.io/name: {{ . }}
app.kubernetes.io/part-of: entstack
{{- end }}

{{/* Env var sourced from the platform Secret */}}
{{- define "entstack.secretEnv" -}}
- name: {{ .name }}
  valueFrom:
    secretKeyRef:
      name: {{ .secret }}
      key: {{ .key | default .name }}
{{- end }}

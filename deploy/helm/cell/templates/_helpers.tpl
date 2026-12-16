{{- define "cell.name" -}}
fif-{{ .Values.cell.id }}
{{- end -}}

{{- define "cell.labels" -}}
app.kubernetes.io/part-of: finditfrenzy
app.kubernetes.io/instance: {{ .Release.Name }}
finditfrenzy/cell: {{ .Values.cell.id | quote }}
{{- end -}}

{{- define "cell.secret" -}}
{{- if .Values.existingSecret -}}
{{ .Values.existingSecret }}
{{- else -}}
{{ include "cell.name" . }}-secrets
{{- end -}}
{{- end -}}

{{- define "cell.image" -}}
{{ .root.Values.image.registry }}/{{ .name }}:{{ .root.Values.image.tag }}
{{- end -}}

{{- define "cell.envFrom" -}}
- configMapRef:
    name: {{ include "cell.name" . }}-config
- secretRef:
    name: {{ include "cell.secret" . }}
{{- end -}}

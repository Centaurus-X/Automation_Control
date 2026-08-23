{{/* Common helpers for the AFC chart */}}
{{- define "afc.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "afc.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name (include "afc.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "afc.labels" -}}
app.kubernetes.io/name: {{ include "afc.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end -}}

{{- define "afc.selectorLabels" -}}
app.kubernetes.io/name: {{ include "afc.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "afc.secretName" -}}
{{- if .Values.secrets.existingSecret -}}
{{- .Values.secrets.existingSecret -}}
{{- else -}}
{{- printf "%s-secrets" (include "afc.fullname" .) -}}
{{- end -}}
{{- end -}}

{{/* Environment shared by active and standby pods */}}
{{- define "afc.env" -}}
- name: AFC_AFC__INSTANCE_ID
  valueFrom:
    fieldRef:
      fieldPath: metadata.name
- name: AFC_SERVER__WEB__TLS__ENABLED
  value: {{ .Values.tls.controlWeb.enabled | quote }}
- name: AFC_SERVER__WSS__TLS__ENABLED
  value: {{ .Values.tls.wss.enabled | quote }}
{{- if .Values.ingress.websocketPublicUrl }}
- name: AFC_SERVER__WSS__PUBLIC_URL
  value: {{ .Values.ingress.websocketPublicUrl | quote }}
{{- end }}
{{- if or .Values.secrets.existingSecret .Values.secrets.proxyPassword .Values.secrets.proxyBearer .Values.secrets.accessToken .Values.secrets.readonlyToken }}
- name: AFC_PROXY_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ include "afc.secretName" . }}
      key: AFC_PROXY_PASSWORD
      optional: true
- name: AFC_PROXY_BEARER
  valueFrom:
    secretKeyRef:
      name: {{ include "afc.secretName" . }}
      key: AFC_PROXY_BEARER
      optional: true
- name: AFC_SERVER__ACCESS_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ include "afc.secretName" . }}
      key: AFC_ACCESS_TOKEN
      optional: true
- name: AFC_SERVER__READONLY_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ include "afc.secretName" . }}
      key: AFC_READONLY_TOKEN
      optional: true
{{- end }}
{{- end -}}

{{/* Volumes shared by active and standby pods */}}
{{- define "afc.volumes" -}}
- name: config
  configMap:
    name: {{ include "afc.fullname" . }}-config
- name: tmp
  emptyDir: {}
{{- if .Values.tls.controlWeb.enabled }}
- name: tls-control-web
  secret:
    secretName: {{ .Values.tls.controlWeb.secretName }}
    items:
      - {key: tls.crt, path: server.crt}
      - {key: tls.key, path: server.key}
      - {key: ca.crt, path: ca.crt}
{{- end }}
{{- if .Values.tls.wss.enabled }}
- name: tls-wss
  secret:
    secretName: {{ .Values.tls.wss.secretName }}
    items:
      - {key: tls.crt, path: server.crt}
      - {key: tls.key, path: server.key}
      - {key: ca.crt, path: ca.crt}
{{- end }}
{{- if .Values.tls.upstreamCa.enabled }}
- name: upstream-ca
  secret:
    secretName: {{ .Values.tls.upstreamCa.secretName }}
    items:
      - {key: ca.crt, path: ca.crt}
{{- end }}
{{- if .Values.plants.existingConfigMap }}
- name: plants
  configMap:
    name: {{ .Values.plants.existingConfigMap }}
{{- end }}
{{- end -}}

{{- define "afc.volumeMounts" -}}
- name: config
  mountPath: /app/cfg/afc_config.yaml
  subPath: afc_config.yaml
  readOnly: true
- name: tmp
  mountPath: /tmp
{{- if .Values.tls.controlWeb.enabled }}
- name: tls-control-web
  mountPath: /app/cfg/certs/control_web
  readOnly: true
{{- end }}
{{- if .Values.tls.wss.enabled }}
- name: tls-wss
  mountPath: /app/cfg/certs/wss
  readOnly: true
{{- end }}
{{- if .Values.tls.upstreamCa.enabled }}
- name: upstream-ca
  mountPath: /app/cfg/certs/upstream
  readOnly: true
{{- end }}
{{- if .Values.plants.existingConfigMap }}
- name: plants
  mountPath: /app/cfg/plants/extra
  readOnly: true
{{- end }}
{{- end -}}

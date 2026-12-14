{{- define "flowiq.labels" -}}
app.kubernetes.io/part-of: flowiq
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{/* Short hash that changes when the bootstrap inputs change; names the Job and the "trained" marker. */}}
{{- define "flowiq.bootstrapHash" -}}
{{- printf "%s|%s|%s" .Values.image.app .Values.image.trainer (toString .Values.bootstrap.revision) | sha256sum | trunc 8 -}}
{{- end -}}

{{- define "flowiq.podSecurity" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "flowiq.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/* Runs once as root to hand a hostPath-backed volume to uid 10001 (kind's local-path ignores fsGroup).
     Context: dict "root" $ "paths" "/data" "mounts" (list of volumeMounts yaml) */}}
{{- define "flowiq.fixPerms" -}}
- name: fix-perms
  image: {{ .root.Values.image.app }}
  imagePullPolicy: {{ .root.Values.image.pullPolicy }}
  command: ["sh", "-c", "chown -R 10001:10001 {{ .paths }}"]
  securityContext:
    runAsUser: 0
    runAsNonRoot: false
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities:
      drop: ["ALL"]
      add: ["CHOWN", "DAC_OVERRIDE", "FOWNER"]
  volumeMounts:
{{ .mounts | indent 4 }}
{{- end -}}

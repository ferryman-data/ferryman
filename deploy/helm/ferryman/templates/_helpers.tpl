{{- define "ferryman.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 52 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 52 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "ferryman.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end -}}

{{/* A component's selector: (dict "root" . "component" "worker"). */}}
{{- define "ferryman.selector" -}}
app.kubernetes.io/name: {{ .root.Chart.Name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/* An image's name: (dict "root" . "image" "api"). */}}
{{- define "ferryman.image" -}}
{{- printf "%s/ferryman-%s:%s" .root.Values.image.registry .image (.root.Values.image.tag | default .root.Chart.AppVersion) -}}
{{- end -}}

{{- define "ferryman.secretName" -}}
{{- required "existingSecret is required: the name of the Secret holding FERRYMAN_DB_URL, FERRYMAN_SECRET_KEY and FERRYMAN_API_SESSION_SECRET" .Values.existingSecret -}}
{{- end -}}

{{/* What every engine process reads from the Secret, then extraEnv. */}}
{{- define "ferryman.engineEnv" -}}
- name: FERRYMAN_DB_URL
  valueFrom:
    secretKeyRef:
      name: {{ include "ferryman.secretName" . }}
      key: FERRYMAN_DB_URL
- name: FERRYMAN_SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ include "ferryman.secretName" . }}
      key: FERRYMAN_SECRET_KEY
{{- with .Values.extraEnv }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* The images' own users, by number: a pod that must not run as root can't check a name. */}}
{{- define "ferryman.containerSecurity" -}}
runAsNonRoot: true
runAsUser: {{ . }}
allowPrivilegeEscalation: false
capabilities:
  drop: [ALL]
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/* The pods' shared annotations: a changed setting restarts the processes that read it. */}}
{{- define "ferryman.podAnnotations" -}}
checksum/config: {{ include (print $.Template.BasePath "/configmap.yaml") . | sha256sum }}
{{- with .Values.podAnnotations }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Where each engine process serves its probes and metrics: FERRYMAN_OPS_PORT, when config moves it. */}}
{{- define "ferryman.opsPort" -}}
{{- .Values.config.FERRYMAN_OPS_PORT | default "9110" -}}
{{- end -}}

{{/* The probes of the guide's Health probes section: (dict "port" "ops"). */}}
{{- define "ferryman.probes" -}}
livenessProbe:
  httpGet:
    path: /livez
    port: {{ .port }}
  periodSeconds: 10
  # Kubernetes waits 1 second unless told: a worker busy with a batch can take longer to answer,
  # and three late answers restart it with its run.
  timeoutSeconds: 10
  failureThreshold: 3
readinessProbe:
  httpGet:
    path: /readyz
    port: {{ .port }}
  periodSeconds: 10
  # The database check waits up to 3 seconds to connect before it answers 503.
  timeoutSeconds: 5
{{- end -}}

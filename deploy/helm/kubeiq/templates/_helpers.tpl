{{- define "kubeiq.fullname" -}}
{{- if contains "kubeiq" .Release.Name -}}
{{- .Release.Name | trunc 40 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-kubeiq" .Release.Name | trunc 40 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{/* Not just "kubeiq": connect.sh creates a service account of that name in the namespace "kubeiq". */}}
{{- define "kubeiq.serviceAccount" -}}
{{- include "kubeiq.fullname" . }}-app
{{- end -}}

{{/* Cluster-wide names hold the namespace: another KubeiQ, or connect.sh, may use this cluster too. */}}
{{- define "kubeiq.clusterName" -}}
{{- printf "%s-%s" .Release.Namespace (include "kubeiq.fullname" .) -}}
{{- end -}}

{{- define "kubeiq.selector" -}}
app.kubernetes.io/name: kubeiq
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "kubeiq.labels" -}}
{{ include "kubeiq.selector" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end -}}

{{/* The address people open KubeiQ at, or nothing when it is only reached by port-forward. */}}
{{- define "kubeiq.url" -}}
{{- if .Values.url -}}
{{- .Values.url | trimSuffix "/" -}}
{{- else if .Values.ingress.enabled -}}
{{- printf "%s://%s" (ternary "https" "http" (ne .Values.ingress.tlsSecret "")) .Values.ingress.host -}}
{{- else if .Values.httpRoute.enabled -}}
{{- printf "%s://%s" (ternary "https" "http" .Values.httpRoute.https) .Values.httpRoute.host -}}
{{- end -}}
{{- end -}}

{{/* The rules of the ClusterRole in a file of deploy/rbac: one source of truth for what KubeiQ may do. */}}
{{- define "kubeiq.rules" -}}
{{- range splitList "\n---\n" (.root.Files.Get (printf "files/rbac/%s" .file)) -}}
{{- $object := fromYaml . -}}
{{- if eq (toString $object.kind) "ClusterRole" }}
{{- toYaml $object.rules }}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* What the "restricted" Pod Security Standard asks of every container, and a read-only disk. */}}
{{- define "kubeiq.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: [ALL]
{{- end -}}

{{/* Settings that would lose data or do nothing, refused with a sentence instead of a broken pod. */}}
{{- define "kubeiq.check" -}}
{{- $v := .Values -}}
{{- if and (not $v.persistence.enabled) (not (and $v.database.existingSecret $v.keys.encryption.existingSecret $v.keys.master.existingSecret)) -}}
{{- fail "persistence.enabled=false needs database.existingSecret, keys.encryption.existingSecret and keys.master.existingSecret: without a volume KubeiQ would lose its database and keys with every restart" -}}
{{- end -}}
{{- if and $v.ingress.enabled (not $v.ingress.host) -}}
{{- fail "ingress.enabled needs ingress.host" -}}
{{- end -}}
{{- if and $v.httpRoute.enabled (not (and $v.httpRoute.host $v.httpRoute.parentRefs)) -}}
{{- fail "httpRoute.enabled needs httpRoute.host and httpRoute.parentRefs" -}}
{{- end -}}
{{- range list "KUBEIQ_SECRET_KEY" "KUBEIQ_MASTER_KEY" "KUBEIQ_DATABASE_URL" "KUBEIQ_DATA_DIR" "KUBEIQ_APP_URL" "KUBEIQ_IN_CLUSTER_NAME" -}}
{{- if hasKey $v.env . -}}
{{- fail (printf "env.%s: the chart sets this one. Use keys, database, url or cluster" .) -}}
{{- end -}}
{{- end -}}
{{- if and $v.cluster.changes (not $v.cluster.enabled) -}}
{{- fail "cluster.changes needs cluster.enabled" -}}
{{- end -}}
{{- end -}}

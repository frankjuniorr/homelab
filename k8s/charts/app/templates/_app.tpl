{{- define "app.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
{{- end -}}

{{- define "app.all" -}}
{{- $image := required "image is required" .Values.image -}}
{{- $resources := required "resources is required" .Values.resources -}}
{{- range $kind := list "requests" "limits" -}}
{{- range $unit := list "cpu" "memory" -}}
{{- $_ := required (printf "resources.%s.%s is required" $kind $unit) (dig $kind $unit "" $resources) -}}
{{- end -}}
{{- end -}}
{{- $port := .Values.port | default 8080 -}}
{{- $health := .Values.healthPath | default "/healthz" -}}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ .Release.Name }}
  labels:
    {{- include "app.labels" . | nindent 4 }}
spec:
  replicas: {{ .Values.replicas | default 1 }}
  selector:
    matchLabels:
      {{- include "app.labels" . | nindent 6 }}
  template:
    metadata:
      labels:
        {{- include "app.labels" . | nindent 8 }}
      {{- with .Values.podAnnotations }}
      annotations:
        {{- toYaml . | nindent 8 }}
      {{- end }}
    spec:
      {{- if .Values.serviceAccount }}
      serviceAccountName: {{ .Release.Name }}
      {{- end }}
      automountServiceAccountToken: {{ .Values.serviceAccount | default false }}
      enableServiceLinks: false
      {{- with .Values.pullSecretName }}
      imagePullSecrets:
        - name: {{ . }}
      {{- end }}
      securityContext:
        runAsNonRoot: true
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: {{ .Chart.Name }}
          image: "{{ required "image.repository is required" $image.repository }}:{{ required "image.tag is required" $image.tag }}"
          ports:
            - name: http
              containerPort: {{ $port }}
          {{- with .Values.env }}
          env:
            {{- range $name, $value := . }}
            - name: {{ $name }}
              value: {{ $value | quote }}
            {{- end }}
          {{- end }}
          {{- with .Values.secretName }}
          envFrom:
            - secretRef:
                name: {{ . }}
          {{- end }}
          volumeMounts:
            - name: tmp
              mountPath: /tmp
          readinessProbe:
            httpGet:
              path: {{ $health }}
              port: http
          livenessProbe:
            httpGet:
              path: {{ $health }}
              port: http
            periodSeconds: 20
          resources:
            {{- toYaml $resources | nindent 12 }}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: [ALL]
      volumes:
        - name: tmp
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ .Release.Name }}
spec:
  selector:
    {{- include "app.labels" . | nindent 4 }}
  ports:
    - name: http
      port: {{ $port }}
      targetPort: http
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: {{ .Release.Name }}
  {{- with .Values.homepage }}
  annotations:   # Homepage discovers the card from here
    gethomepage.dev/enabled: "true"
    gethomepage.dev/group: Cluster
    gethomepage.dev/name: {{ .name | quote }}
    gethomepage.dev/description: {{ .description | default "" | quote }}
    gethomepage.dev/icon: {{ .icon | default "mdi-application" | quote }}
    gethomepage.dev/href: "https://{{ $.Values.hostname }}"
    gethomepage.dev/pod-selector: "app.kubernetes.io/name={{ $.Chart.Name }}"
  {{- end }}
spec:
  parentRefs:
    - name: homelab
      namespace: gateway
      sectionName: https
  hostnames:
    - {{ required "hostname is required" .Values.hostname | quote }}
  rules:
    - backendRefs:
        - name: {{ .Release.Name }}
          port: {{ $port }}
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ .Release.Name }}
spec:
  podSelector:
    matchLabels:
      {{- include "app.labels" . | nindent 6 }}
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: envoy-gateway-system
      ports:
        - port: {{ $port }}
{{- end -}}

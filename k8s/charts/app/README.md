# `app` library chart

One `Deployment`, `Service`, `HTTPRoute` and `NetworkPolicy` (only the gateway reaches the pod) for a stateless app.
The image must run as a non-root numeric user and work with a read-only root filesystem (`/tmp` is writable).

`k8s/<app>/Chart.yaml`:

```yaml
apiVersion: v2
name: <app>
version: 0.1.0
dependencies:
  - name: app
    version: 0.1.0
    repository: file://../charts/app
```

`k8s/<app>/templates/app.yaml`:

```
{{ include "app.all" . }}
```

`k8s/<app>/values.yaml` (`image`, `hostname` and every `resources` value are required; the rest has defaults):

```yaml
image:
  repository: ghcr.io/frankjuniorr/<app>
  tag: "0.1.0"
hostname: <app>.frank.lab.io
resources:
  requests: {cpu: 20m, memory: 32Mi}
  limits: {cpu: 500m, memory: 128Mi}
# port: 8080            # container port
# healthPath: /healthz  # readiness and liveness
# replicas: 1
# serviceAccount: true  # mounts the token of a ServiceAccount named after the app; declare it and its RBAC in the app chart
# env: {NAME: value}
# homepage: {name: App, description: "…", icon: mdi-application}   # card in the Homepage; left out for backend-only apps
# secretName: <app>-env # Secret loaded as environment; ship it as a SealedSecret in the app chart
# pullSecretName: ghcr-pull # private image: dockerconfigjson Secret, also sealed in the app chart
```

A `Secret` is sealed in the app chart, not here (a library chart cannot read the app's files). Add the
`checksum/secrets` annotation through `podAnnotations` if a new secret must restart the pod.

# Deploy

[Choose your path](#choose-your-path) · [OpenShift](#openshift) · [Kubernetes](#kubernetes) · [Air-gapped](#air-gapped) ·
[Build and publish](#build-and-publish) · [Upgrade and remove](#upgrade-and-remove) · Reference: [install.sh](#installsh),
[Helm values](#helm-values), [Manual install](#manual-install), [Parameters](#parameters), [Alertmanager](#alertmanager),
[Overlays](#overlays), [Grafana](#grafana)

## Choose your path

| Platform | Method | Command | Details |
| --- | --- | --- | --- |
| OpenShift | install.sh | `./install.sh` | [OpenShift](#openshift-with-installsh) |
| OpenShift | Helm | `helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace` | [OpenShift](#openshift-with-helm) |
| OpenShift air-gapped | either | add `--registry REG` (install.sh) or `--set global.imageRegistry=REG` (Helm) | [Air-gapped](#air-gapped) |
| Kubernetes | install.sh | `./install.sh --platform kubernetes` | [Kubernetes](#kubernetes-with-installsh) |
| Kubernetes | Helm | `helm install ... --set platform=kubernetes` | [Kubernetes](#kubernetes-with-helm) |
| Kubernetes air-gapped | either | as above, plus `imagePullSecrets` if the registry needs one | [Air-gapped](#air-gapped) |

`install.sh` detects the platform, storage class, GPU Operator, Kueue and LokiStack, then runs a health check. The Helm
chart detects nothing: its defaults fit a typical OpenShift AI cluster, and you set the rest in
[values](#helm-values). Both deploy the same objects (`make check` compares them). Use one method per namespace.

### Prerequisites

- OpenShift 4.20 and OpenShift AI 3.x, or any Kubernetes ([Platforms](#platforms)); cluster-admin for the install.
- NVIDIA GPU Operator with the DCGM exporter running (the source of all GPU metrics).
- A storage class that makes `ReadWriteOnce` volumes (50 Gi for Prometheus A, 10 Gi for B by default).
- An internal registry holding the images in `images.txt` ([Mirror](#mirror)).
- Optional: Loki (log panels), an Alertmanager (alert delivery), Red Hat build of Kueue (quota panels), a CSI
  snapshot driver (backup), OpenShift AI Models-as-a-Service (MaaS panels and alerts).
- Workstation: `oc` (OpenShift), `kubectl` (for `kubectl kustomize`, and the cluster CLI on Kubernetes), `jq`.
- Helm path: Helm 3.8 or newer.

### Platforms

`manifests/base` is the same everywhere; a platform overlay adds the sign-in. `install.sh` picks OpenShift when the
`route.openshift.io` API exists, else Kubernetes (`--platform` overrides), and uses `oc` or `kubectl` accordingly.

| | `manifests/overlays/openshift` (tested daily) | `manifests/overlays/kubernetes` |
| --- | --- | --- |
| Sign-in | oauth-proxy sidecar, OpenShift login | Grafana login: user `admin`, password in Secret `grafana-admin` (generated) |
| Access | Route (re-encrypt, service-ca certificate) | `kubectl port-forward`, or an Ingress with `--ingress-host` |
| UIDs | assigned by the restricted-v2 SCC | `runAsUser` 65534 and `fsGroup` for the volumes |
| Loki CA | OpenShift service CA | system CAs (or plain http) |

Both detect the GPU Operator namespace (`nvidia-gpu-operator` on OpenShift, usually `gpu-operator` upstream) and the
Kueue namespace from where the dcgm-exporter and the Kueue controller run. The backup and profiling overlays work on
both; on Kubernetes the backup image (`ose-cli` from `registry.redhat.io`) needs a pull secret or `--registry`.

## OpenShift

### OpenShift with install.sh

```bash
./install.sh --registry registry.internal.example:5000 --alertmanager <host:port>
```

Flags: [install.sh](#installsh). Recommended extras: `--with-profiling` ([DCGM profiling](#dcgm-profiling-recommended))
and `--with-backup` ([backup](#back-up-prometheus-b)).

### OpenShift with Helm

```bash
helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace \
  --set alertmanager=<host:port>          # optional: --set backup.enabled=true --set backup.snapshotClass=<class>
```

The `helm install` output lists the checks that `install.sh` runs (targets up, rule errors, unlabelled GPU
namespaces) as commands to paste. DCGM profiling is not in the chart (it patches the GPU Operator): apply its
[overlay](#dcgm-profiling-recommended) separately.

## Kubernetes

### Kubernetes with install.sh

```bash
./install.sh --platform kubernetes --ingress-host grafana.example.com   # without --ingress-host: port-forward
```

### Kubernetes with Helm

```bash
helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace \
  --set platform=kubernetes --set gpuOperatorNamespace=gpu-operator --set ingress.host=grafana.example.com
```

The chart makes Secret `grafana-admin` with a random password (or set `grafana.adminSecret` to your own Secret).
The Loki defaults point at OpenShift Logging: set `loki.url` and `loki.appUrl`, or ignore the empty log panels.

## Air-gapped

Three steps: mirror the images, carry the package in, install from your registry.

<a id="mirror"></a>
### Mirror the images

`images.txt` lists every image the manifests use, pinned by digest. Neither package contains the images.
`ose-oauth-proxy` and `ose-cli` (used only by the backup overlay) come from `registry.redhat.io` and need a pull
secret on the connected side. Neither option below has been run yet; both follow the documentation.

Option 1, `oc-mirror` v2 (mirror to disk, carry the disk in, mirror to the registry):

```bash
{ printf 'kind: ImageSetConfiguration\napiVersion: mirror.openshift.io/v2alpha1\nmirror:\n  additionalImages:\n'
  sed 's/^/    - name: /' images.txt; } > imageset-config.yaml
oc-mirror -c imageset-config.yaml file://./mirror-out --v2                            # connected side
oc-mirror -c imageset-config.yaml --from file://./mirror-out docker://REGISTRY --v2   # closed side
```

`oc-mirror` writes an ImageDigestMirrorSet into its results directory. If you apply it, the cluster pulls the pinned
images from your registry and `--registry` is not needed.

Option 2, `oc image mirror`, one image at a time (REGISTRY is for example `registry.internal.example:5000`):

```bash
while read -r img; do
  repo=${img%@*}; repo=${repo%:*}      # drop digest and tag
  oc image mirror --keep-manifest-list=true "${repo}@${img#*@}=REGISTRY/${repo#*/}"
done < images.txt
```

If the registry needs a pull secret, link it to the service accounts in `ai-infra-monitoring`.

`images.txt` is also in the chart (`tar -xzOf ai-infra-dashboard-<chart-version>.tgz ai-infra-dashboard/images.txt`),
and the repository has the oc-mirror file ready: [examples/airgap/imageset-config.yaml](../examples/airgap/imageset-config.yaml)
(generated by `make chart`). `oc image mirror` works against any registry, no OpenShift cluster needed.

### Carry the package in

Copy the tarball (install.sh) or the chart `.tgz` with their `.sha256` files and [verify them](#build-and-publish).
For the chart you can also use an OCI registry inside the network:

```bash
helm push ai-infra-dashboard-<chart-version>.tgz oci://registry.internal.example:5000/charts
helm install aid oci://registry.internal.example:5000/charts/ai-infra-dashboard --version <chart-version> ...
```

### Install from the mirror

```bash
./install.sh --registry registry.internal.example:5000                               # install.sh
helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace \
  --set global.imageRegistry=registry.internal.example:5000                            # Helm
```

Both map `quay.io/prometheus/prometheus` to `REGISTRY/prometheus/prometheus` and keep the digests. Helm: add
`--set 'imagePullSecrets[0].name=<secret>'` if the registry needs a pull secret. With the oc-mirror
ImageDigestMirrorSet applied, neither option is needed. Nothing in the stack calls the internet at run time: Grafana
has update checks, news, analytics, plugin downloads, external snapshots and Gravatar turned off, and Prometheus
scrapes only in-cluster targets.

### Rehearse it

`tests/test-airgap.sh` runs the three steps on a laptop: a local registry (`registry:2`) that a kind cluster pulls from,
`skopeo copy --all` of every image in `images.txt` with the digests checked, `helm push` of the chart to
`oci://localhost:5001/charts`, and a `helm install` from there with `global.imageRegistry` set. It then checks that every
pod image is on the mirror with the pinned digest and all pods are Ready. It needs podman (or `CTR=docker`), kind, skopeo,
helm, kubectl and jq, and pulls about 1 GB once; it is not part of `make check`.

```bash
KIND_EXPERIMENTAL_PROVIDER=podman bash tests/test-airgap.sh   # SKIP_REDHAT=1 without access to registry.redhat.io
```

## Build and publish

`make package` builds, from the committed state of the repository and without network calls:

- `ai-infra-dashboard-<version>.tar.gz`: `install.sh`, `manifests/`, `dashboards/`, `rules/`, `tools/`, the docs and
  `images.txt`. `<version>` is `git describe --tags --always`, for example `f7f620c`.
- `ai-infra-dashboard-<chart-version>.tgz`: the Helm chart. The chart version is `<version>` without the `v`
  (`v1.2.0` gives `1.2.0`; an untagged commit `f7f620c` gives `0.0.0-gf7f620c`).

Each comes with a `.sha256`. On a `v*` tag, CI attaches all four files to the GitHub release. Check them before you
carry them in:

```bash
shasum -a 256 -c ai-infra-dashboard-<version>.tar.gz.sha256      # or sha256sum -c
shasum -a 256 -c ai-infra-dashboard-<chart-version>.tgz.sha256
tar -xzf ai-infra-dashboard-<version>.tar.gz && cd ai-infra-dashboard-<version>
```

The chart in `charts/ai-infra-dashboard` is generated from `manifests/`, `rules/` and `dashboards/` by
`tools/gen-chart.py`: after changing them, run `make chart`. `make check` fails while the chart is out of date.

## Upgrade and remove

### Upgrade and re-apply

Re-run `install.sh` (same flags) or the manual apply. A change to the rules or Prometheus A's config restarts
`prometheus-raw-0`, which loses about a minute; an hour with more than one missing minute is published as incomplete,
and a restart across hh:00 loses that hour. So apply such changes at most once an hour, and not near hh:00. Each such
apply leaves the previous ConfigMaps (same name, other suffix); they are unused and safe to delete.

Helm: `helm upgrade aid <chart> -n ai-infra-monitoring -f my-values.yaml` (pass the same values as at install). A changed
value renames its ConfigMap, which restarts only the pods that use it, with the same timing rule as above. The chart
marks every ConfigMap `helm.sh/resource-policy: keep`, so the replaced ones stay: a pod of the old revision that restarts
during the rollout, or `helm rollback`, still finds its ConfigMap. They are unused afterwards and safe to delete
(`kubectl -n ai-infra-monitoring get cm`), and `helm uninstall` leaves them too (deleting the namespace removes them).
Releases installed before this marker lose their old ConfigMaps once, on the first upgrade. The upgrade path is tested
by `tests/test-helm-upgrade.sh` (kind; CI job `helm-upgrade`).

### Uninstall

**This deletes Prometheus A and B with their volumes, and the backup VolumeSnapshots in the namespace: all GPU-hour
history is lost.** Copy Prometheus B out of the cluster first ([operations.md](operations.md#back-up-and-restore-prometheus-b)).
Use the overlay you installed (`manifests/overlays/site` from `install.sh`):

```bash
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/overlays/site | oc delete --ignore-not-found -f -
```

This removes the namespace and the `ai-infra-monitoring-*` ClusterRoles and bindings. Revert the profiling overlay
separately (command in its header).

Helm: `helm uninstall aid -n ai-infra-monitoring` removes everything but the Prometheus volumes (claims from
StatefulSets stay) and the ConfigMaps; `kubectl delete namespace ai-infra-monitoring` then deletes the history.

# Reference

## install.sh

```bash
./install.sh [--platform openshift|kubernetes] [--ingress-host HOST] [--registry REG] [--storage-class SC] \
             [--alertmanager HOST:PORT] [--with-profiling] [--with-backup] [--dry-run]
```

| Flag | Effect | Without it |
| --- | --- | --- |
| `--platform P` | `openshift` or `kubernetes`. | Detected from the `route.openshift.io` API. |
| `--ingress-host HOST` | Kubernetes only: an Ingress for Grafana on `HOST` (TLS secret `grafana-ingress-tls`, default IngressClass). | Use the printed `kubectl port-forward` command. |
| `--registry REG` | Rewrites image names to `REG`; tags and digests stay, so images stay pinned. | Public image names (or your ImageDigestMirrorSet). |
| `--storage-class SC` | Storage class for both Prometheus volumes. | The cluster's default storage class. |
| `--alertmanager HOST:PORT` | Alertmanager address for Prometheus A and B. | Rules run, alerts go nowhere. |
| `--with-profiling` | Enables the [DCGM profiling overlay](#dcgm-profiling-recommended); patches the GPU Operator ClusterPolicy. | Busy falls back to `degraded="true"`. |
| `--with-backup` | Installs the [backup overlay](#back-up-prometheus-b) with the detected VolumeSnapshotClass. | No snapshots of Prometheus B. |
| `--dry-run` | Renders everything, applies nothing. | |

It checks the prerequisites and detects the platform, the GPU Operator namespace, the Kueue namespace and API version,
the Kuadrant (Limitador) namespace of MaaS and the LokiStack gateway (and creates the `loki-token` Secret, and `grafana-admin` on Kubernetes). It writes the result to `manifests/overlays/site/`, applies it, waits for the pods, runs a
health check and prints the Grafana URL. Re-running it is safe; re-run with the same flags, or the overlays you left
out are not updated.

### After install

`install.sh` ends with the namespaces that run GPU pods but have no `client` label, one line each with the
`label namespace <ns> client=<team>` command (on OpenShift the `openshift.io/requester` is shown and offered as the
value). It never labels anything itself; run the commands you agree with.

## Helm values

All values, with defaults and one line each: [charts/ai-infra-dashboard/values.yaml](../charts/ai-infra-dashboard/values.yaml).
The namespace is the release namespace (`-n`); the ClusterRoles are named `<namespace>-*`, so releases in different
namespaces do not collide. The chart adds what `install.sh` creates by hand: Secret `loki-token` (a long-lived token
of `loki-reader`, no renewal) and, on Kubernetes, `grafana-admin`.

The values you most often set:

| Value | Default | Meaning |
| --- | --- | --- |
| `platform` | `openshift` | `openshift` or `kubernetes`. |
| `gpuOperatorNamespace` | `nvidia-gpu-operator` | Namespace of the dcgm-exporter (upstream: usually `gpu-operator`). |
| `kueue.namespace` | `openshift-kueue-operator` | Namespace of the Kueue controller; `kueue.enabled=false` drops its scrape job. |
| `litellm.namespace` | `litellm` | Namespace of the LiteLLM gateway (the same default as `install.sh`). The scrape key stays in Secret `litellm-metrics-token` of the release namespace ([operations.md](operations.md#litellm-gateway)). |
| `alertmanager` | empty | Alertmanager `HOST:PORT`. |
| `global.imageRegistry` | empty | Registry that replaces the registry of every image ([Air-gapped](#air-gapped)). |

## Manual install

Without `install.sh`: point the images at your registry in an overlay, edit the [parameters](#parameters), then
apply. Create `manifests/overlays/my-site/kustomization.yaml`:

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ../openshift        # or ../kubernetes; add ../agg-backup for the backup overlay
images:
  - {name: docker.io/grafana/grafana, newName: REGISTRY/grafana/grafana}
  - {name: registry.redhat.io/openshift4/ose-oauth-proxy-rhel9, newName: REGISTRY/openshift4/ose-oauth-proxy-rhel9}
  - {name: registry.k8s.io/kube-state-metrics/kube-state-metrics, newName: REGISTRY/kube-state-metrics/kube-state-metrics}
  - {name: quay.io/prometheus/prometheus, newName: REGISTRY/prometheus/prometheus}
  # with ../agg-backup also:
  # - {name: registry.redhat.io/openshift4/ose-cli-rhel9, newName: REGISTRY/openshift4/ose-cli-rhel9}
```

```bash
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/overlays/my-site | oc apply --server-side -f -
oc -n ai-infra-monitoring get pods   # prometheus-raw-0, prometheus-agg-0, kube-state-metrics, grafana
```

`--server-side`: the rules and dashboards are large ConfigMaps, and a client-side apply would store each in a
`last-applied-configuration` annotation, which may not exceed 256 KiB. `--load-restrictor=LoadRestrictionsNone`:
the manifests read `rules/` and `dashboards/` from outside `manifests/`. Then create the [Loki token](#loki-token).

## Parameters

`install.sh` fills these in. For a manual install, edit `manifests/base/params.env`:

| Name | Default | Meaning |
| --- | --- | --- |
| `RETENTION_RAW` | `30d` | Prometheus A keeps raw data this long. |
| `RETENTION_AGG` | `180d` | Prometheus B keeps the finalized hourly series this long. |
| `STORAGE_RAW`, `STORAGE_AGG` | `50Gi`, `10Gi` | Volume sizes. |
| `STORAGE_CLASS` | `gp3-csi` | **Change this** (the sandbox's AWS class). Use one from `oc get sc`, or the volumes stay unbound. |
| `LOKI_URL`, `LOKI_TENANT` | `openshift-logging` LokiStack gateway, `infrastructure` | Read-only Loki data source. |
| `LOKI_APP_URL`, `LOKI_APP_TENANT` | same gateway, `application` | Second data source (`loki-application`): vLLM, llm-d, GPU Operator and OpenShift AI logs. |

Volume claims cannot change after the first install: to grow a volume, edit the PVC
(`oc -n ai-infra-monitoring edit pvc data-prometheus-raw-0`). Changing `STORAGE_CLASS` later has no effect.

Lines marked `PARAM` in `manifests/base/config/`:

- `prometheus-raw.yml`: Alertmanager address (`targets: []` by default); the model-pod label selectors of the
  `vllm`, `llm-d` and `llm-d-epp` jobs; the Kueue namespace (`openshift-kueue-operator`); the Kuadrant namespace of the `maas-limitador` and
  `maas-authorino` jobs (`kuadrant-system, rh-connectivity-link`) and the MaaS gateway name of the `maas-gateway` job
  (`maas-default-gateway`); also the namespace of the `dcgm-exporter` job (`nvidia-gpu-operator`). `install.sh` sets
  the dcgm-exporter and Kuadrant namespaces to the detected ones.
- `prometheus-agg.yml`: the same Alertmanager block. `make check` fails if the two differ.
- `ksm-crs.yaml`: the Kueue API version (`kueue.x-k8s.io/v1beta2` on the sandbox).

Alert thresholds: [operations.md, thresholds](operations.md#thresholds-to-tune).

### Loki token

The token lives in Secret `loki-token`, not in `params.env`. It belongs to the service account `loki-reader`, which
the install creates with ClusterRole `ai-infra-monitoring-loki-reader` (`manifests/base/loki-reader.yaml`): `get` on
`logs` in the `application` and `infrastructure` tenants (API group `loki.grafana.com`) and `list` on namespaces
(without it the gateway answers 403 for the application tenant). `install.sh` creates the Secret. To create or renew
it by hand (`kubectl create token` caps the duration at the API server's maximum; renew before it expires):

```bash
oc -n ai-infra-monitoring delete secret loki-token --ignore-not-found
kubectl -n ai-infra-monitoring create token loki-reader --duration=8760h \
  | oc -n ai-infra-monitoring create secret generic loki-token --from-file=token=/dev/stdin
oc -n ai-infra-monitoring rollout restart deploy/grafana
```

Check Loki against the gateway route (`oc -n openshift-logging get route logging-loki`); both tenants must show
HTTP 200: `LOKI_TOKEN=<token> tools/loki-preflight.sh https://<route-host> infrastructure`.

## Alertmanager

Prometheus A and B send to the same Alertmanager. `--alertmanager HOST:PORT` sets it; by hand, put the same
`alerting` block in `manifests/base/config/prometheus-raw.yml` and `prometheus-agg.yml` (`make check` compares them):

```yaml
alerting:
  alertmanagers:
    - static_configs:
        - targets: [alertmanager:9093]   # host:port; add scheme, path_prefix, tls_config or authorization as needed
```

Check both: `oc -n ai-infra-monitoring exec prometheus-raw-0 -- wget -qO- localhost:9090/api/v1/alertmanagers`
(and `prometheus-agg-0`) must list the URL under `activeAlertmanagers`.

- Test Alertmanager: `oc -n ai-infra-monitoring apply -f examples/alertmanager/alertmanager.yaml` (pinned upstream
  image, the inhibit rules, receivers that deliver nowhere), then read `/api/v2/alerts` on port 9093.
- Inhibit rules: add the list in [promql-guide.md](promql-guide.md#alertmanager-inhibit-rules-recommended) to your
  Alertmanager. Never inhibit `AiInfraWatchdog` (A) or `AiInfraWatchdogAgg` (B); route both to a dead man's switch
  and check each on its own.
- Runbook links: every alert's `runbook_url` points to [runbooks.md](runbooks.md) on GitHub; on a closed network,
  rewrite the prefix as shown at the top of that file.

### OpenShift built-in Alertmanager

`alertmanager-main` in `openshift-monitoring` answers only on HTTPS (`:9094`, kube-rbac-proxy; plain HTTP gets 400,
no token 401) and checks the bearer token against `alertmanagers/api` named `main`. Checked only up to the 401. It
needs a RoleBinding in a namespace that is not yours, our alerts share its routes and are visible to
cluster-monitoring users, and the inhibit rules can only be added by editing the `alertmanager-main` secret.

1. A cluster-admin runs `oc -n openshift-monitoring create rolebinding ai-infra-alertmanager --role=monitoring-alertmanager-edit --serviceaccount=ai-infra-monitoring:prometheus`.
2. In both Prometheus configs (the token and service CA are already mounted):

```yaml
alerting:
  alertmanagers:
    - scheme: https
      authorization:
        credentials_file: /var/run/secrets/kubernetes.io/serviceaccount/token
      tls_config:
        ca_file: /var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt
        server_name: alertmanager-main.openshift-monitoring.svc
      static_configs:
        - targets: [alertmanager-main.openshift-monitoring.svc:9094]
```

## Overlays

### DCGM profiling (recommended)

The DCGM exporter does not publish profiling fields by default. Without them the efficiency and per-GPU limits
panels are empty and busy falls back to `DCGM_FI_DEV_GPU_UTIL_RATIO` (`degraded="true"`). The overlay also enables
the thermal margin (temperature basis for GPUs without a slowdown temperature), Fabric Manager status
(`GpuFabricManagerDown`), ECC, PCIe and NVLink counters. It adds a metrics ConfigMap in `nvidia-gpu-operator` (change
the namespace if your GPU Operator lives elsewhere) and patches the GPU Operator ClusterPolicy, so read the header of
`manifests/overlays/dcgm-profiling/kustomization.yaml` first; the revert command is there too. `--with-profiling`
does this, or:

```bash
oc get clusterpolicy                                   # note the name
oc apply -k manifests/overlays/dcgm-profiling
oc patch clusterpolicy gpu-cluster-policy --type merge -p "$(cat manifests/overlays/dcgm-profiling/clusterpolicy-patch.yaml)"
```

### Back up Prometheus B

Prometheus B holds the only copy of up to six months of billing numbers. With a CSI snapshot driver
(`oc get volumesnapshotclass`), use `--with-backup`, or add `../agg-backup` to your overlay's resources after setting `SNAPSHOT_CLASS` and `KEEP` (default 14) in its `params.env`. It adds CronJob `prometheus-agg-backup`:
a daily snapshot of `data-prometheus-agg-0` at 02:30 cluster time, keeping the newest `KEEP` (it deletes only
snapshots labelled `app.kubernetes.io/managed-by=prometheus-agg-backup`). Take the first snapshot now:

```bash
oc -n ai-infra-monitoring create job --from=cronjob/prometheus-agg-backup prometheus-agg-backup-first
oc -n ai-infra-monitoring get volumesnapshot -l app.kubernetes.io/managed-by=prometheus-agg-backup
```

Restore, backups without snapshots and re-sync: [operations.md](operations.md#back-up-and-restore-prometheus-b).

## Grafana

On Kubernetes: `install.sh` prints the URL (Ingress or port-forward) and how to read the `admin` password from Secret
`grafana-admin`. On OpenShift: `oc -n ai-infra-monitoring get route grafana` (`install.sh` prints it). Sign in with your OpenShift login: anyone who
can `get` the `grafana` service in `ai-infra-monitoring` gets in (for example the `view` role there). Scripts use a
bearer token under the same rule: `curl -H "Authorization: Bearer $(oc whoami -t)" https://<route>/api/search`; no
access gives 403. Dashboards are in folder "GPU usage". The Serving and platform dashboard keeps install-time settings
as hidden variables. The operator namespaces (GPU Operator, NFD, OpenShift AI operator and applications) are detected
from the pods that run there, with the OpenShift names as fallback. The Loki tenants, LogQL label names (ViaQ defaults
from OpenShift Logging: `kubernetes_namespace_name`, `kubernetes_pod_name`, `kubernetes_host`, `log_type`) and the
llm-d scheduler pod regex are fixed values: for another log collector change them in `tools/gen-dashboards.py` and
regenerate, or override one in the URL (`&var-ns_label=namespace`).
Every Grafana restart signs users out.

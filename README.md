# ai-infra-dashboard

GPU usage per client on OpenShift AI. Two Prometheus instances (A: raw data, 30 days; B: finalized hourly per-client numbers, 180 days), kube-state-metrics, Grafana with three dashboards, recording and alert rules. It runs in namespace `ai-infra-monitoring`. It does not change cluster-wide monitoring settings.

## Unverified

Tested only on the sandbox: OpenShift 4.20, one NVIDIA L4. Not tested:

- Other GPU models (L40, RTX 6000, B300). Dashboards read hardware from metrics, but nobody has looked at them on these cards.
- More than one GPU or GPU node, and shared GPUs (time-slicing, MIG). With one GPU, the two test clients ran one after the other.
- `ClientGpuIdle` firing. On the sandbox it was seen only as pending (its `for:` is 2h); the firing case is covered by the `promtool` test in `rules/tests/alerts.test.yaml`.
- Loki queries (the log panels) against a real production Loki. The sandbox has no Loki, so the Loki data source and the log panels have never returned data. Run `tools/loki-preflight.sh` first (below).
- llm-d metric names (OpenShift AI 3.4.2). The `llm-d` scrape job and its panels are a guess.
- Your own Alertmanager. Delivery was checked against a test Alertmanager (`examples/alertmanager/`) only; the OpenShift built-in Alertmanager option below was checked up to its 401 and not tried further.
- Real usernames. Emails and other odd names are handled by rules and unit tests only.
- Kueue layouts other than one ClusterQueue per client.
- Quota set directly on a Kueue Cohort object is not counted: only ClusterQueue nominal quota is.
- Mirroring: the `oc image mirror` and `oc-mirror` commands below follow the documentation but were not run.
- The Prometheus B backup and re-sync commands below were not run.
- Not seen live: `kube_pod_status_unschedulable` (KueueReservedNotAllocated) and MIG or `nvidia.com/gpu.shared` capacity in `kube_node_status_capacity` (GpuResourceNotCounted) follow the kube-state-metrics documentation; an alert from Prometheus B arriving in Alertmanager (B's `FinalizedHourMissingInAgg` never fired; only B's Alertmanager target status was seen).
- Signing in to Grafana with a browser. Only a human can do it: the OpenShift login and the redirect back to Grafana have not been walked through. The checks that were made are bearer-token requests and the unauthenticated redirect.
- Pod churn and completeness: an hour is complete for a client only if all its requested GPUs were counted in 59 of 60 minutes. Whether pod starts and stops leave a minute in which kube-state-metrics and DCGM disagree has not been measured; a client with many short pods may see more incomplete hours.

## Prerequisites

- OpenShift 4.20 and OpenShift AI 3.x.
- NVIDIA GPU Operator with the DCGM exporter running (it is the source of all GPU metrics).
- A storage class that can make `ReadWriteOnce` volumes (50 Gi for A and 10 Gi for B by default). Find it with `oc get sc`.
- Cluster-admin for the install.
- An internal registry holding the images in `images.txt` (see "Mirror the images").
- Optional: an existing Loki (log panels), an Alertmanager (alert delivery), Red Hat build of Kueue (quota panels).
- On the workstation: `oc` and `kubectl` (for `kubectl kustomize`).

## Mirror the images

`images.txt` lists every image the manifests use, pinned by digest. The tarball does not contain the images. One of them (`ose-oauth-proxy`) is on `registry.redhat.io` and needs a pull secret on the connected side.

Option 1, `oc-mirror` (v2). Build an ImageSetConfiguration from `images.txt`, mirror to disk, carry the disk in, mirror to the internal registry:

```bash
{ printf 'kind: ImageSetConfiguration\napiVersion: mirror.openshift.io/v2alpha1\nmirror:\n  additionalImages:\n'
  sed 's/^/    - name: /' images.txt; } > imageset-config.yaml
oc-mirror -c imageset-config.yaml file://./mirror-out --v2                       # connected side
oc-mirror -c imageset-config.yaml --from file://./mirror-out docker://REGISTRY --v2   # closed side
```

`oc-mirror` writes an ImageDigestMirrorSet into its results directory. If you apply it, the cluster pulls the pinned images from your registry and you can skip "Point the manifests at the registry".

Option 2, `oc image mirror`, one image at a time (REGISTRY is for example `registry.internal.example:5000`):

```bash
while read -r img; do
  repo=${img%@*}; repo=${repo%:*}      # drop digest and tag
  oc image mirror --keep-manifest-list=true "${repo}@${img#*@}=REGISTRY/${repo#*/}"
done < images.txt
```

### Point the manifests at the registry

Make an overlay that overrides the image names. Tags and digests stay as they are, so the images stay pinned. Create `manifests/overlays/my-site/kustomization.yaml`:

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ../../base
images:
  - {name: docker.io/grafana/grafana, newName: REGISTRY/grafana/grafana}
  - {name: registry.redhat.io/openshift4/ose-oauth-proxy-rhel9, newName: REGISTRY/openshift4/ose-oauth-proxy-rhel9}
  - {name: registry.k8s.io/kube-state-metrics/kube-state-metrics, newName: REGISTRY/kube-state-metrics/kube-state-metrics}
  - {name: quay.io/prometheus/prometheus, newName: REGISTRY/prometheus/prometheus}
```

Use `manifests/overlays/my-site` instead of `manifests/base` in the commands below. If the registry needs a pull secret, link it to the service accounts in `ai-infra-monitoring`.

## Install

```bash
shasum -a 256 -c ai-infra-dashboard-<version>.tar.gz.sha256      # or sha256sum -c
tar -xzf ai-infra-dashboard-<version>.tar.gz && cd ai-infra-dashboard-<version>
# edit manifests/base/params.env and the PARAM lines first (next section)
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/base | oc apply --server-side -f -
```

Why `--server-side`: the rules and dashboards are large ConfigMaps. A normal `oc apply` stores a copy of each object in the `last-applied-configuration` annotation, and an annotation may not exceed 256 KiB, so the apply would fail. Server-side apply does not write that annotation. `--load-restrictor=LoadRestrictionsNone` is needed because the manifests read `rules/` and `dashboards/` from outside `manifests/`.

`<version>` is the commit the tarball was built from, for example `ai-infra-dashboard-f7f620c.tar.gz`.

Check: `oc -n ai-infra-monitoring get pods` (expect `prometheus-raw-0`, `prometheus-agg-0`, `kube-state-metrics`, `grafana`). Re-running the install after editing is safe.

A re-apply that changes the rules or the Prometheus A config restarts `prometheus-raw-0`. On the sandbox the restart lost one minute of data. An hour with more than one missing minute is published as incomplete, and a restart across hh:00 loses that hour's finalized numbers. So apply such changes at most once an hour, and not in the minutes around hh:00. Each such apply also leaves the previous ConfigMaps (same name, different suffix) in the namespace. They are not used; you can delete them.

## Parameters

`manifests/base/params.env`:

| Name | Default | Meaning |
| --- | --- | --- |
| `RETENTION_RAW` | `30d` | Prometheus A keeps raw data this long. |
| `RETENTION_AGG` | `180d` | Prometheus B keeps the finalized hourly series this long. |
| `STORAGE_RAW`, `STORAGE_AGG` | `50Gi`, `10Gi` | Volume sizes. |
| `STORAGE_CLASS` | `gp3-csi` | **Change this.** `gp3-csi` is the sandbox's class (AWS). Use one from `oc get sc`, or the install will hang with unbound volumes. |
| `LOKI_URL` | gateway of the `openshift-logging` LokiStack, infrastructure tenant | Existing Loki, read-only data source. |
| `LOKI_TENANT` | `infrastructure` | Loki tenant. |

The Loki token goes in a Secret, not in `params.env`: `oc -n ai-infra-monitoring create secret generic loki-token --from-literal=token=<token>`. Restart `grafana` after creating it. To check Loki before you rely on the log panels: `LOKI_TOKEN=<token> tools/loki-preflight.sh <loki-base-url> <tenant>`.

Volume claims cannot be changed after the first install. To grow a volume later, edit the PVC (`oc -n ai-infra-monitoring edit pvc data-prometheus-raw-0`), not `params.env`. Changing `STORAGE_CLASS` later has no effect on existing volumes.

Lines marked `PARAM` in `manifests/base/config/`:

- `prometheus-raw.yml`: Alertmanager address (`alerting.alertmanagers`, `targets: []` by default: rules run, alerts go nowhere; see "Alertmanager"); the model-pod label selectors for the `vllm` and `llm-d` jobs; the Kueue namespace (`openshift-kueue-operator`).
- `prometheus-agg.yml`: the same Alertmanager block as in `prometheus-raw.yml` (B sends one alert, `FinalizedHourMissingInAgg`). `make check` fails if the two differ.
- `ksm-crs.yaml`: the Kueue API version (`kueue.x-k8s.io/v1beta2` on the sandbox).

Thresholds: `ClientGpuIdle` uses `idle_threshold` 0.05 and `idle_for` 2h. They are placeholders for the team to decide; they are in `rules/alerts.rules.yaml` and, for the tests, `rules/tests/alerts.test.yaml`.

## Label namespaces by client

Usage is attributed to a client in this order: namespace label `client`, else annotation `openshift.io/requester` on the namespace, else `client="unattributed"`. Set the label on every namespace that runs GPU workloads:

```bash
oc label namespace <name> client=<client-name>
```

To see what you have and backfill from the requester annotation (needs `oc` and `jq`, logged in with rights to read and label namespaces):

```bash
tools/attribute-namespaces.sh            # dry run: lists namespaces by source, changes nothing
tools/attribute-namespaces.sh --apply    # labels namespaces that have only the requester annotation
```

`--apply` never overwrites a label, and it skips requester values that are not valid label values (for example an email); label those by hand. Add `--include-system` to include `openshift-*` and `kube-*` namespaces.

## DCGM profiling overlay (recommended)

By default the DCGM exporter does not publish profiling fields. Without them, efficiency (`DCGM_FI_PROF_SM_UTIL_RATIO`-based) and the per-GPU limits panels are empty, and busy falls back to `DCGM_FI_DEV_GPU_UTIL_RATIO`, marked `degraded="true"`. The overlay adds a metrics file to the GPU Operator's exporter. It does touch the GPU Operator ClusterPolicy, so read `manifests/overlays/dcgm-profiling/kustomization.yaml` first. Steps are in that file's header; in short:

```bash
oc get clusterpolicy                                   # note the name
oc apply -k manifests/overlays/dcgm-profiling
oc patch clusterpolicy gpu-cluster-policy --type merge -p "$(cat manifests/overlays/dcgm-profiling/clusterpolicy-patch.yaml)"
```

The overlay's namespace is `nvidia-gpu-operator`; change it if your GPU Operator lives elsewhere. Revert command is in the same header.

## GPU Operator: driver upgrades on KServe clusters

Set `upgradePolicy.podDeletion.deleteEmptyDir=true` in the GPU Operator ClusterPolicy (`spec.driver.upgradePolicy.podDeletion.deleteEmptyDir: true`). KServe model pods use `emptyDir` volumes. Without this setting the driver upgrade cannot evict them and gets stuck. This happened on the sandbox. It is a change to your GPU Operator, not to this package, so it is not applied for you.

## Known issue

RHAIIS vLLM 3.2.4 images crash with CUDA error 803 on driver 595.x. This is not caused by this package. If model pods crash after a driver upgrade, check the driver version against the image first.

## Back up Prometheus B

Prometheus B (`prometheus-agg-0`, volume `data-prometheus-agg-0`) holds the only copy of up to six months of billing numbers. If its volume is lost, the history is gone. Raw data in A cannot rebuild it after 30 days. Back it up on a schedule using your storage's tools:

- CSI snapshot, if the storage class supports it:

  ```bash
  cat <<'EOF' | oc create -f -
  apiVersion: snapshot.storage.k8s.io/v1
  kind: VolumeSnapshot
  metadata:
    name: prometheus-agg-backup-1
    namespace: ai-infra-monitoring
  spec:
    source:
      persistentVolumeClaimName: data-prometheus-agg-0
  EOF
  ```

- Or copy the data out: `oc -n ai-infra-monitoring exec prometheus-agg-0 -- tar cf - -C /prometheus . > prometheus-agg-backup.tar`

Keep copies outside the cluster. Practice a restore once before you rely on it.

Prometheus A is not the long-term record, but it is not disposable either: for `RETENTION_RAW` (30 days) it holds its own copy of every finalized hour, and it is the only place to recover an hour that never reached B (next section). Do not delete A's volume while B is missing hours; back A up too if you cannot re-sync within 30 days.

### Re-sync Prometheus B from A

Unverified: these commands follow the `promtool` documentation and were not run.

When `FinalizedHourMissingInAgg` fires on B but `FinalizedHourMissing` does not fire on A, A evaluated the hour but the sample never reached B (B was down at hh:00 and A restarted before it could resend). Copy the finalized series of the missing range from A to B while A still has them. Times are Unix milliseconds; take a range a little wider than the gap.

```bash
NS=ai-infra-monitoring; FROM=<start-ms>; TO=<end-ms>
oc -n $NS exec prometheus-raw-0 -- promtool tsdb dump-openmetrics \
  --match='{__name__=~"client:.*_v1:1h"}' --min-time=$FROM --max-time=$TO /prometheus > finalized.om
oc -n $NS cp finalized.om prometheus-agg-0:/prometheus/finalized.om
oc -n $NS exec prometheus-agg-0 -- promtool tsdb create-blocks-from openmetrics /prometheus/finalized.om /prometheus
oc -n $NS exec prometheus-agg-0 -- rm /prometheus/finalized.om
```

B loads the new blocks by itself (overlapping blocks are merged at the next compaction). Samples that B already has are written again with the same values, so a range wider than the gap does no harm. Check in Grafana that the hour is back on the GPU clients dashboard.

## Grafana

Open the route (`oc -n ai-infra-monitoring get route grafana`) and sign in with your OpenShift login. Access goes through an OAuth proxy; a user may enter if they can `get` the `grafana` service in `ai-infra-monitoring` (for example, with the `view` role in that namespace).

For scripts, the same rule applies to a bearer token (`--openshift-delegate-urls`): `curl -H "Authorization: Bearer $(oc whoami -t)" https://<route>/api/search`. A user or service account without that access gets 403; a request with no token is sent to the OpenShift login. The proxy needs `tokenreviews` and `subjectaccessreviews` for this; `manifests/base/rbac.yaml` grants both to the `grafana` service account. Dashboards are in the folder "GPU usage": GPU fleet, GPU clients, Serving and platform.

## Alertmanager

Prometheus A and B send alerts to the same Alertmanager. Set the address in both `manifests/base/config/prometheus-raw.yml` and `prometheus-agg.yml`: the `alerting` blocks must be identical (`make check` compares them), then apply as usual. For an Alertmanager in this namespace:

```yaml
alerting:
  alertmanagers:
    - static_configs:
        - targets: [alertmanager:9093]
```

For one elsewhere, use `host:port` and add `scheme`, `path_prefix`, `tls_config` or `authorization` to the same block. Check both instances: `oc -n ai-infra-monitoring exec prometheus-raw-0 -- wget -qO- localhost:9090/api/v1/alertmanagers` (and `prometheus-agg-0`) must list the URL under `activeAlertmanagers`.

To try the delivery without a real Alertmanager, `examples/alertmanager/alertmanager.yaml` is a test Alertmanager (upstream image pinned by digest, the inhibit rules below, receivers that deliver nowhere): `oc -n ai-infra-monitoring apply -f examples/alertmanager/alertmanager.yaml`, then read `/api/v2/alerts` on port 9093. It is not part of `manifests/base`.

### Option: the OpenShift built-in Alertmanager

`alertmanager-main` in `openshift-monitoring` can be the target, but it is not open to the namespace. It answers only on HTTPS (`alertmanager-main.openshift-monitoring.svc:9094`, a kube-rbac-proxy; plain HTTP gets 400, no token gets 401) and authorizes the caller's bearer token against `alertmanagers/api` named `main` in `openshift-monitoring`. The `prometheus` service account here has no such right. Needed:

1. A cluster-admin binds the role `monitoring-alertmanager-edit` to it, in `openshift-monitoring` (this adds a RoleBinding to a namespace that is not yours): `oc -n openshift-monitoring create rolebinding ai-infra-alertmanager --role=monitoring-alertmanager-edit --serviceaccount=ai-infra-monitoring:prometheus`
2. The same block in both Prometheus configs (the service account token and the service CA are already mounted in the pod):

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

Not tried: step 1 changes `openshift-monitoring`. Our alerts would also share that Alertmanager's routes, and cluster-monitoring users would see them; its configuration is managed by the cluster, so the inhibit rules below cannot be added there without editing the `alertmanager-main` secret.

## Alertmanager inhibit rules

Some alerts describe the same incident from two sides. Alertmanager is yours, so nothing is shipped, but add these inhibit rules to its configuration (the full list with the YAML is in [docs/promql-guide.md, "Alertmanager inhibit rules (recommended)"](docs/promql-guide.md#alertmanager-inhibit-rules-recommended)):

- `DcgmExporterDown` inhibits `GpuNodeWithoutMetrics` on the same `node`.
- `KueueQuotaIdle` inhibits `ClientGpuIdle` (and `KueueQuotaUsage`) for the same `client`. `GpuFleetFullButIdle` has no client label and inhibits only `GpuModelCapacity`; keep it next to `ClientGpuIdle`, which names whom to ask.
- `VllmMetricsMissing` inhibits `GpuMemoryUsage` on the same `namespace` and `pod` (a guard: the memory alert already skips vLLM scrape targets).
- `RemoteWriteToAggFailing` inhibits `FinalizedHourMissing` and `FinalizedHourMissingInAgg`.

Never inhibit `Watchdog`; route it to a dead man's switch receiver.

## PromQL guide

`docs/promql-guide.md` explains every recording rule and how the dashboard queries read the finalized series, with examples to paste into Grafana Explore or Prometheus. Use it before writing your own queries.

## Package contents

`manifests/`, `dashboards/`, `rules/`, `tools/`, `docs/promql-guide.md`, `images.txt`, this file, all from the committed state of the repository. `tools/` also holds the generators and checks (`gen-*.py`, `check-alerts.py`) that you only need to change rules or dashboards. Check the tarball with the `.sha256` file next to it before you carry it in: `shasum -a 256 -c ai-infra-dashboard-<version>.tar.gz.sha256` (or `sha256sum -c`).

<div align="center">

# AI Infra Dashboard

**GPU usage per client on OpenShift AI.**<br/>
Who holds each GPU, how much of it they really use, what it costs in GPU-hours,<br/>
and whether the hardware, the serving stack and the scheduler are healthy.

![OpenShift 4.20](https://img.shields.io/badge/OpenShift-4.20-EE0000?logo=redhatopenshift&logoColor=white)
![OpenShift AI 3.x](https://img.shields.io/badge/OpenShift%20AI-3.x-EE0000?logo=redhat&logoColor=white)
![NVIDIA DCGM](https://img.shields.io/badge/NVIDIA-DCGM-76B900?logo=nvidia&logoColor=white)
![Prometheus](https://img.shields.io/badge/Prometheus-30d%20raw%20%2B%20180d%20hourly-E6522C?logo=prometheus&logoColor=white)
![Grafana](https://img.shields.io/badge/Grafana-3%20dashboards-F46800?logo=grafana&logoColor=white)
![Alerts](https://img.shields.io/badge/alerts-59%20in%207%20layers-blue)
![Air-gapped](https://img.shields.io/badge/install-air--gapped%20tarball-555)

[Architecture](docs/architecture.md) ·
[PromQL guide](docs/promql-guide.md) ·
[Install](#install) ·
[Parameters](#parameters) ·
[What is not verified](#unverified)

</div>

---

Two Prometheus instances (A: raw data, 30 days; B: finalized hourly per-client numbers, 180 days), kube-state-metrics, Grafana with three dashboards, recording and alert rules. It runs in namespace `ai-infra-monitoring` and does not change cluster-wide monitoring settings. Target hardware: L40, RTX 6000 and B300 with the NVIDIA GPU Operator, vLLM (KServe) and llm-d, Kueue and Loki.

## What it answers

| Question | Where |
|----------|-------|
| Which user, namespace and model is on each GPU right now, and is it busy? | **GPU fleet** dashboard |
| How many GPU-hours did each client hold, use and waste this month? | **GPU clients** dashboard (finalized hours, 180 days) |
| Who holds GPUs without using them? | `ClientGpuIdle` alert and the idle ranking |
| Is the fleet, a GPU model or a Kueue quota at 80% / 90%? | `GpuModelCapacity`, `KueueQuotaUsage` alerts |
| When will a GPU model reach 80% / 90%? | **GPU fleet** dashboard, Capacity forecast row (30-day linear projection) |
| Are models answering in time (TTFT, inter-token latency, errors)? | **Serving and platform** dashboard, SLO burn-rate alerts |
| Is a GPU failing (Xid, ECC, row remap, PCIe, heat), or missing? | Hardware alerts with a link to the panel that explains each |

## Dashboards

**GPU fleet**: every GPU, who holds it (user, namespace, pod, served model), how busy it is, power, temperature and Xid.

![GPU fleet dashboard](docs/images/gpu-fleet.png)

<table>
<tr>
<td width="50%"><b>GPU clients</b>: finalized GPU-hours per client (allocated, busy, idle), also split by GPU model, coverage and the idle ranking.<br/><br/><img src="docs/images/gpu-clients.png" alt="GPU clients dashboard"/></td>
<td width="50%"><b>Serving and platform</b>: vLLM and llm-d request rate, TTFT, inter-token latency, queue and KV cache, plus kernel and operator logs from Loki.<br/><br/><img src="docs/images/serving-platform.png" alt="Serving and platform dashboard"/></td>
</tr>
</table>

<sub>Screenshots from the test sandbox: 9 GPUs (1x L4, 4x T4, 4x L4), five demo clients, a Qwen 2.5 0.5B model on KServe and on llm-d.</sub>

## At a glance

```mermaid
flowchart LR
  classDef src fill:#76B900,stroke:#4a7300,color:#fff
  classDef prom fill:#E6522C,stroke:#a3381e,color:#fff
  classDef graf fill:#F46800,stroke:#a84700,color:#fff
  classDef out fill:#4a5568,stroke:#2d3748,color:#fff

  dcgm["dcgm-exporter<br/>per-GPU metrics"]:::src
  serve["vLLM / llm-d<br/>tokens, latency, queue"]:::src
  kueue["Kueue<br/>quota, admission"]:::src
  ksm["kube-state-metrics<br/>pod → namespace → client"]:::src
  promA[("Prometheus A<br/>raw · 30 days<br/>all rules")]:::prom
  promB[("Prometheus B<br/>finalized hourly · 180 days")]:::prom
  graf["Grafana<br/>3 dashboards<br/>OpenShift sign-in"]:::graf
  loki[("Loki<br/>kernel, Xid, operator logs")]:::out
  am["Alertmanager"]:::out

  dcgm & serve & kueue & ksm -->|scrape| promA
  promA -->|"remote write<br/>client:*_v1:1h, client:*_v2:1h"| promB
  promA & promB --> graf
  loki --> graf
  promA & promB -->|alerts| am
```

### How a GPU becomes a client's GPU-hour

```mermaid
flowchart LR
  classDef step fill:#2b6cb0,stroke:#1a4971,color:#fff
  classDef ok fill:#2f855a,stroke:#1c5236,color:#fff
  classDef gap fill:#c05621,stroke:#7b341e,color:#fff

  a["GPU UUID<br/>busy, power, memory"]:::step --> b["pod that requested it"]:::step
  b --> c["namespace label client=<br/>or requester annotation"]:::step
  c --> d["every minute:<br/>allocated, busy, idle per client"]:::step
  d --> e{"hh:00 · counted in<br/>59 of 60 minutes?"}
  e -->|yes| f["complete hour<br/>kept 180 days"]:::ok
  e -->|no| g["incomplete hour<br/>shown as a gap, never as zero"]:::gap
```

### Alerts by layer

```mermaid
pie showData title 59 alerts
  "hardware" : 15
  "monitoring" : 14
  "serving" : 9
  "accounting" : 8
  "scheduling" : 5
  "platform" : 5
  "workload" : 3
```

Every alert carries `layer`, `severity` and a `dashboard` link. Correlation is done only with Alertmanager inhibit rules on the same GPU, node or pod ([list below](#alertmanager-inhibit-rules)), so no rule hides another signal, and states that are normal by design (vLLM preallocating memory, a team inside its own Kueue quota, Xids NVIDIA marks IGNORE) never alert. Details and the full diagrams: [docs/architecture.md](docs/architecture.md).

## Quick start

```bash
shasum -a 256 -c ai-infra-dashboard-<version>.tar.gz.sha256
tar -xzf ai-infra-dashboard-<version>.tar.gz && cd ai-infra-dashboard-<version>
vi manifests/base/params.env        # storage class, retention, Loki, Alertmanager
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/base | oc apply --server-side -f -
oc label namespace <ns> client=<team>   # who pays for the GPUs in <ns>
```

Read [Prerequisites](#prerequisites), [Mirror the images](#mirror-the-images) and [Parameters](#parameters) first on an air-gapped cluster. To change rules or dashboards: edit `rules/` or `tools/gen-dashboards.py`, then `make check` (promtool tests, kustomize, drift checks) and `make package`.

## Contents

- [Unverified](#unverified) · [Prerequisites](#prerequisites) · [Mirror the images](#mirror-the-images) · [Install](#install) · [Parameters](#parameters)
- [Label namespaces by client](#label-namespaces-by-client) · [DCGM profiling overlay](#dcgm-profiling-overlay-recommended) · [GPU models](#gpu-models) · [GPU Operator driver upgrades](#gpu-operator-driver-upgrades-on-kserve-clusters)
- [Back up Prometheus B](#back-up-prometheus-b) · [Grafana](#grafana) · [Alertmanager](#alertmanager) · [Inhibit rules](#alertmanager-inhibit-rules) · [PromQL guide](#promql-guide) · [Package contents](#package-contents)

## Unverified

Tested only on the sandbox: OpenShift 4.20, three GPU nodes (1x L4, 4x T4, 4x L4). Not tested:

- Other GPU models (L40, RTX 6000 Ada or RTX PRO 6000 Blackwell Server Edition, B300). Rules, dashboards and the overlay were checked against NVIDIA documentation and run on synthetic series in `rules/tests/gpu-models.test.yaml`, but nobody has looked at them on these cards. "GPU models" below lists what only the hardware can confirm and a day-one checklist.
- NVLink on B300 (unverified on hardware): the overlay's NVLink fields (`DCGM_FI_DEV_NVLINK_TX_BYTES_TOTAL`, `_RX_BYTES_TOTAL`, `_CRC_ERROR_TOTAL`, `_REPLAY_TOTAL`, `_RECOVERY_TOTAL`, `_RECOVERY_SUCCESSFUL_TOTAL`, `_RECOVERY_FAILED_TOTAL`), the GPU fleet NVLink row, and `GpuNvlinkErrors` / `GpuNvlinkRecoveryFailed`. Names come from dcgm-exporter 4.9.0 and go-dcgm v1.4712.2; whether a B300 reports the Hopper data-link counters, and the size of the per-link copies, are unknown. There is no link up/down alert: dcgm-exporter 4.9 has no per-link status field (it only reads links that were up at start), so a failed recovery stands in for it. Day-one checklist step 11.
- Not seen live: the thermal margin fallback for `GpuTemperature`, `GpuFabricManagerDown` (Fabric Manager status), MIG detection from the DCGM `GPU_I_ID` label (`GpuResourceNotCounted`), and the XID codes 137 and 144-150. They follow the DCGM field reference and the NVIDIA XID catalog only.
- Shared GPUs (time-slicing, MIG). Several GPUs per node and several GPU nodes were tested, with four clients at once.
- The alerts added from the best-practice review (docs/best-practices-gaps-2026-12-15.md: serving SLO burn rate, Kueue wait and evictions, lost GPU, ECC, row remap, PCIe, Prometheus meta alerts) were seen evaluating without errors but not firing on real faults; they are covered by promtool tests.
- `PrometheusAggBackupStale` live. The `agg-backup` CronJob ran on the sandbox (snapshot `readyToUse`, retention deleted the older snapshot, a PVC restored from it bound), but the kube-state-metrics there was not redeployed with `cronjobs`, so the alert was not seen evaluating; it is covered by promtool tests.
- `ClientGpuIdle` firing. On the sandbox it was seen only as pending (its `for:` is 2h); the firing case is covered by the `promtool` test in `rules/tests/alerts.test.yaml`.
- Loki against the production LokiStack. The log panels were verified only on a sandbox LokiStack: Red Hat OpenShift Logging 6.6.3 and Loki Operator 6.6.3, size `1x.demo`, ViaQ data model, MinIO storage (`examples/loki/`). Every Loki panel query returned data through Grafana there, except the node-error panels, which are empty because the node logged no matching errors in the window. Run `tools/loki-preflight.sh` first (below).
- XID lines in Loki. No XID happened on the sandbox, so none was seen in Loki. Kernel messages do reach the infrastructure tenant (node journal, `"TRANSPORT":"kernel"`), including the NVIDIA driver's `NVRM:` lines, so an XID line should arrive the same way. The Xid and PCI address parsers were checked only on a sample line in the NVIDIA format.
- llm-d on OpenShift AI 3.4.2. The `llm-d` and `llm-d-epp` scrape jobs, metric names (`fixtures/llm-d.prom`), labels and panels were checked on OpenShift AI 3.5.6 only (`examples/llm-d/`: one vLLM replica, no prefill/decode split, so no routing sidecar was seen). On 3.5.6 the vLLM engine serves HTTPS on port 8000 and the scheduler (EPP) checks a bearer token on port 9090; 3.4.2 may differ. Also checked on OpenShift AI 3.6.0-ea.2 with two replicas on a 4xL4 node: same jobs and metric names, the router split requests about evenly, per-client tokens and per-GPU attribution correct. 3.6 adds a NetworkPolicy per LLMInferenceService that admits only the built-in monitoring namespaces; apply `examples/llm-d/networkpolicy.yaml` in each llm-d namespace, or the two jobs time out (`up=0`).
- Your own Alertmanager. Delivery was checked against a test Alertmanager (`examples/alertmanager/`) only; the OpenShift built-in Alertmanager option below was checked up to its 401 and not tried further.
- Real usernames. Emails and other odd names are handled by rules and unit tests only.
- Kueue layouts other than one ClusterQueue per client.
- Quota set directly on a Kueue Cohort object is not counted: only ClusterQueue nominal quota is.
- Mirroring: the `oc image mirror` and `oc-mirror` commands below follow the documentation but were not run.
- The Prometheus B backup and re-sync commands below were not run.
- Not seen live: `kube_pod_status_unschedulable` (KueueReservedNotAllocated) and MIG or `nvidia.com/gpu.shared` capacity in `kube_node_status_capacity` (GpuResourceNotCounted) follow the kube-state-metrics documentation; an alert from Prometheus B arriving in Alertmanager (B's `FinalizedHourMissingInAgg` never fired; only B's Alertmanager target status was seen).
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

`images.txt` lists every image the manifests use, pinned by digest. The tarball does not contain the images. Two of them (`ose-oauth-proxy`, and `ose-cli` used only by the `agg-backup` overlay) are on `registry.redhat.io` and need a pull secret on the connected side.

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

With the [backup overlay](#back-up-prometheus-b), use `../agg-backup` instead of `../../base` and add `- {name: registry.redhat.io/openshift4/ose-cli-rhel9, newName: REGISTRY/openshift4/ose-cli-rhel9}`.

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
| `LOKI_APP_URL` | same gateway, application tenant | Second Loki data source (`loki-application`): vLLM, llm-d, GPU Operator and OpenShift AI logs are application logs. |
| `LOKI_APP_TENANT` | `application` | Loki tenant of that data source. |

The Loki token goes in a Secret, not in `params.env`. It must belong to a service account that may read both tenants: `get` on `application` and `infrastructure` (API group `loki.grafana.com`, resource name `logs`) cluster-wide, and `list` on namespaces. Without `list` on namespaces, the gateway answers 403 for the application tenant. Logging 6.6 has no ready-made reader role for this, so the install creates the service account `loki-reader` and the ClusterRole `ai-infra-monitoring-loki-reader` (`manifests/base/loki-reader.yaml`). After the install, create the Secret (`kubectl create token` caps the token at the API server's maximum; renew it before it expires):

```bash
kubectl -n ai-infra-monitoring create token loki-reader --duration=8760h \
  | oc -n ai-infra-monitoring create secret generic loki-token --from-file=token=/dev/stdin
oc -n ai-infra-monitoring rollout restart deploy/grafana
```

To check Loki before you rely on the log panels, from a workstation, against the gateway route (`oc -n openshift-logging get route logging-loki`): `LOKI_TOKEN=<token> tools/loki-preflight.sh https://<route-host> infrastructure`. Both tenants must show HTTP 200.

Volume claims cannot be changed after the first install. To grow a volume later, edit the PVC (`oc -n ai-infra-monitoring edit pvc data-prometheus-raw-0`), not `params.env`. Changing `STORAGE_CLASS` later has no effect on existing volumes.

Lines marked `PARAM` in `manifests/base/config/`:

- `prometheus-raw.yml`: Alertmanager address (`alerting.alertmanagers`, `targets: []` by default: rules run, alerts go nowhere; see "Alertmanager"); the model-pod label selectors for the `vllm`, `llm-d` and `llm-d-epp` jobs; the Kueue namespace (`openshift-kueue-operator`).
- `prometheus-agg.yml`: the same Alertmanager block as in `prometheus-raw.yml` (B sends `FinalizedHourMissingInAgg` and its heartbeat `AiInfraWatchdogAgg`). `make check` fails if the two differ.
- `ksm-crs.yaml`: the Kueue API version (`kueue.x-k8s.io/v1beta2` on the sandbox).

Thresholds: `ClientGpuIdle` uses `idle_threshold` 0.05 and `idle_for` 2h. They are placeholders for the team to decide; they are in `rules/alerts.rules.yaml` and, for the tests, `rules/tests/alerts.test.yaml`.

Serving alerts are in `rules/serving.rules.yaml`. The success target (`serving:slo:ratio`, 99%) and the latency target (`serving:latency_slo:ratio`, 95%; the 2.5 s and 0.1 s limits are `le` literals in the two `*_good` records) are constants at the top of that file. `VllmMetricsMissing` also finds Ready vLLM and llm-d pods that have no `up` series, by image name: change the `vllm|llm-d` image regex in `rules/health.rules.yaml` if your runtime image has another name. The `llm-d-epp` job drops the request-body label `model_name` and fails the scrape above 5000 series.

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

By default the DCGM exporter does not publish profiling fields. Without them, efficiency (`DCGM_FI_PROF_SM_UTIL_RATIO`-based) and the per-GPU limits panels are empty, and busy falls back to `DCGM_FI_DEV_GPU_UTIL_RATIO`, marked `degraded="true"`. The overlay also enables the thermal margin (the temperature basis for GPUs that leave the slowdown temperature blank) and the Fabric Manager status (`GpuFabricManagerDown`, NVSwitch nodes such as HGX B300). The overlay adds a metrics file to the GPU Operator's exporter. It does touch the GPU Operator ClusterPolicy, so read `manifests/overlays/dcgm-profiling/kustomization.yaml` first. Steps are in that file's header; in short:

```bash
oc get clusterpolicy                                   # note the name
oc apply -k manifests/overlays/dcgm-profiling
oc patch clusterpolicy gpu-cluster-policy --type merge -p "$(cat manifests/overlays/dcgm-profiling/clusterpolicy-patch.yaml)"
```

The overlay's namespace is `nvidia-gpu-operator`; change it if your GPU Operator lives elsewhere. Revert command is in the same header.

## GPU models

Rules and dashboards hold no model names: models, limits and profiling support come from each GPU's own DCGM series. `rules/tests/gpu-models.test.yaml` runs the rules on synthetic series shaped like the target cards: an 8-GPU B300 node with one multi-GPU pod and one GPU missing, an L40, and both RTX 6000 variants. Seen live on the sandbox (2026-12-15): an L4 node plus a second node with 4x Tesla T4 (`modelName` "Tesla T4", no "NVIDIA" prefix): one pod holding 2 GPUs, one idle pod and one free GPU were attributed per GPU, every client counted complete, busy read from `DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO` on both models. On a new GPU node dcgm-exporter restarted 3 times before the node's DCGM hostengine was up, then ran normally.

Finalized hours per GPU model: `client:*_v1:1h` adds all models of a client together; `client:*_v2:1h` (same meaning plus `modelName`) keeps them apart, so an L4 hour and a B300 hour are never summed. A client's hour on one model is complete on its own (59/60 rule per model). `_v2` starts on its deploy date and both are sent to Prometheus B; the **GPU clients** table "Per client and GPU model totals" reads `_v2`, the other panels `_v1`.

What NVIDIA documents for the target (checked 2026-12-14; `modelName` is the nvidia-smi name, the node label is that name with dashes):

| `modelName` | Memory, power limit | Profiling (`DCGM_FI_PROF_*`) | Slowdown temperature | Other |
|---|---|---|---|---|
| `NVIDIA L40` | 48 GB, 300 W | Datacenter Ada: supported (DCGM supports profiling on datacenter GPUs from Volta) | Expected, as on the L4 | PCIe, no NVLink, no MIG |
| `NVIDIA RTX 6000 Ada Generation` | 48 GB, 300 W | Not a datacenter product; one cloud reports some profiling fields missing on it. Missing busy falls back to `degraded="true"` | Expected | Workstation card, not in the GPU Operator supported list |
| `NVIDIA RTX PRO 6000 Blackwell Server Edition` | 96 GB, 400-600 W (the power cable can cap it at 450 W) | Not stated | May be blank: newer GPUs report a T.Limit margin instead | In the GPU Operator supported list; MIG up to 4 instances |
| `NVIDIA B300 SXM6 AC` (some boards `... SXM6 PC`) | 275040 MiB (288 GB), 1100 W | Not stated. Keep `DCGM_FI_PROF_NVLINK_TX/RX_BYTES` off: DCGM Exporter 4.9.0 crashloops on B200 with them | May be blank, as above | 8 GPUs per HGX node, NVSwitch, Fabric Manager and nvlsm in the driver pod, MIG up to 7 |

"RTX 6000" is probably the RTX PRO 6000 Blackwell Server Edition: it is the passive server card, it is in the GPU Operator supported list, and the target runs current drivers next to L40 and B300. Both variants are handled the same way.

What the rules do for these models:

- Temperature: a GPU without `DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS` uses current + `DCGM_FI_DEV_GPU_TEMP_MARGIN_CELSIUS` (distance to the nearest slowdown threshold) as its slowdown temperature, so `GpuTemperature` and the panel keep their 80/90% levels.
- `GpuFabricManagerDown`: a GPU whose Fabric Manager status is neither 0 (not supported, PCIe cards) nor 3 (success) for 15 minutes. Without the NVLink fabric, B300 GPUs lose peer-to-peer.
- XIDs follow NVIDIA's catalog: 13, 31, 43, 45, 137 (NVLink privilege error, an illegal peer access), 94 (contained ECC, restart the application) and 109 (context switch timeout, read with 154) hit one application and only warn (`GpuXidApplication`); 108 and 147 are IGNORE and never alert. 144-150 except 147 (NVLink5 errors, which replace 74 on Blackwell), 154 and 155 stay hardware or driver, like every other code, and an unknown code pages as hardware.
- Alerts on the overlay's new fields: `GpuEccDoubleBit` (ECC DBE), `GpuPcieLinkDegraded` (PCIe link width against the widest GPU of the same model). `DCGM_FI_DEV_ROW_REMAP_PENDING` is not in the exporter's default counters and stays off. NVLink counters are enabled: `GpuNvlinkErrors` (a steady rate of CRC errors, replays or recoveries on any one counter; tunable placeholder 0.05 per second for 30 minutes) and `GpuNvlinkRecoveryFailed` (a link did not come back; critical). Bandwidth comes from the `DCGM_FI_DEV_NVLINK_TX/RX_BYTES_TOTAL` counters, not the profiling fields. PCIe cards report none of these and stay quiet.
- `GpuMissingFromNode` (capacity above allocatable) and `GpuMissingFromMetrics` (fewer GPUs in DCGM than the capacity) catch a single lost GPU; both skip nodes in maintenance and younger than 30 minutes. `GpuPcieReplays` uses a tunable placeholder rate (0.05 per second).
- MIG with the single strategy keeps the resource `nvidia.com/gpu`; `GpuResourceNotCounted` now also fires on DCGM series with a `GPU_I_ID` label.
- 8 GPUs per node and multi-GPU pods: allocation joins on GPU UUID, one share per GPU, and a GPU missing from DCGM shows in `pod:gpu_uncounted:count` and `GpuNodeWithoutMetrics`.
- Thresholds are shares of each GPU's own limits (memory, power, temperature), not L4 numbers. The "Idle allocated" stat on the GPU fleet dashboard turns orange at 0.5 GPUs for the whole fleet.

Only the hardware can confirm: the exact `modelName` strings; which profiling fields each card reports (and whether GR_ENGINE on B300 counts all of both dies); whether the slowdown field or the margin is reported, and whether the margin counts to the same threshold as the slowdown field (the two may differ by a few degrees); the Fabric Manager status values on B300; the XID series labels in dcgm-exporter 4.9; and per-instance labels in MIG mode.

### Day-one checklist (about 10 minutes, read-only)

Run on the target after installing the package and the overlay. All queries go to Prometheus A:

```bash
q() { oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool query instant http://localhost:9090 "$1"; }
```

1. The exporter runs with the overlay: `oc -n nvidia-gpu-operator get pods -l app=nvidia-dcgm-exporter` (Running, no restarts), then `oc -n nvidia-gpu-operator logs -l app=nvidia-dcgm-exporter --tail=300 | grep -i -E "profil|dcp|not supported|error"`.
2. Models and GPU counts: `q 'count by (modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO{job="dcgm-exporter"})'`. The total must equal `q 'sum(kube_node_status_capacity{resource="nvidia_com_gpu"})'`. Write the real `modelName` strings into the table above.
3. Every field per model. Each count must equal that model's GPU count from step 2:
   ```bash
   q 'count by (modelName, __name__) ({job="dcgm-exporter", __name__=~"DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO|DCGM_FI_PROF_SM_UTIL_RATIO|DCGM_FI_DEV_FB_USED_BYTES|DCGM_FI_DEV_FB_CAPACITY_BYTES|DCGM_FI_DEV_BOARD_POWER_WATTS|DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS|DCGM_FI_DEV_GPU_TEMP_CELSIUS|DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS|DCGM_FI_DEV_GPU_TEMP_MARGIN_CELSIUS|DCGM_FI_DEV_CLOCKS_EVENT_REASONS|DCGM_FI_DEV_FABRIC_MANAGER_STATUS"})'
   ```
   GR_ENGINE missing: busy for that model is `degraded="true"` (approximate). Slowdown and margin: at least one per GPU. Fabric Manager status: B300 only. `DCGM_FI_DEV_XID_ERROR` has no series until a first XID.
4. Derived series cover every GPU: `q 'count by (modelName, degraded) (gpu:busy:ratio)'` and `q 'count by (modelName) (gpu:temperature_to_slowdown:ratio)'`. A model missing from the second query has neither slowdown nor margin, and `GpuTemperature` is blind for it.
5. Limits look right: `q 'max by (modelName) (DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS)'` (B300 about 1100, RTX PRO 450 or 600, L40 and RTX 6000 Ada 300) and `q 'max by (modelName) (DCGM_FI_DEV_FB_CAPACITY_BYTES)'`.
6. Profiling is real: while a GPU job runs, `q 'max by (modelName) (DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO)'` is above 0 and below `q 'max by (modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO)'`.
7. B300 joins: `q 'count by (hostname, modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO)'` is 8 per B300 node. With a multi-GPU pod running, `q 'pod:gpu_uncounted:count > 0'` and `q 'gpu:allocated:share < 1'` are empty, and `q 'count by (namespace, pod) (gpu:allocated:share)'` equals its GPU request.
8. Fabric: `q 'DCGM_FI_DEV_FABRIC_MANAGER_STATUS != 0'` is 3 on every B300 GPU. On a B300 node, `oc -n nvidia-gpu-operator logs <driver pod> | grep -i -E "fabric|nvlsm"` shows both started.
9. MIG is off: `q 'count by (node) ({job="dcgm-exporter", GPU_I_ID!=""})'` is empty.
10. Pods are attached: `q 'count(DCGM_FI_DEV_GPU_UTIL_RATIO{pod!=""})'` equals `q 'sum(pod:gpu_requested:count)'`.
11. NVLink (B300): `q 'count by (modelName, __name__) ({job="dcgm-exporter", UUID!="", __name__=~"DCGM_FI_DEV_NVLINK_.*_TOTAL"})'` is 8 per B300 node for each field the card reports and returns nothing for L40 and RTX. Write down which of `_CRC_ERROR`, `_REPLAY`, `_RECOVERY` (Hopper fields) appear. While a multi-GPU job runs, `q 'max by (modelName) (rate(DCGM_FI_DEV_NVLINK_TX_BYTES_TOTAL{UUID!=""}[5m]))'` is above 0; the GPU fleet NVLink row shows lines for B300 and its text for the others. `q 'count by (__name__) ({job="dcgm-exporter", nvlink!=""})'` shows the per-link copies (up to 18 links per GPU); if the series count hurts, drop them in the scrape config. On a B300 node, `nvidia-smi nvlink -s` lists every link Active and `nvidia-smi nvlink -e` agrees with the counters.

Sources: DCGM field identifiers and feature overview (docs.nvidia.com/datacenter/dcgm/latest), `dcgm_structs.h` in github.com/NVIDIA/DCGM (Fabric Manager status values), NVIDIA XID catalog (docs.nvidia.com/deploy/xid-errors), GPU Operator platform support and 26.7 release notes, Fabric Manager user guide, NVIDIA product pages, Oracle OCI B300 quick start (nvidia-smi output), NVIDIA cluster-readiness-engine ADR 094 (B300 node label), DigitalOcean monitoring limits (RTX 6000 Ada profiling).

## GPU Operator: driver upgrades on KServe clusters

Set `upgradePolicy.podDeletion.deleteEmptyDir=true` in the GPU Operator ClusterPolicy (`spec.driver.upgradePolicy.podDeletion.deleteEmptyDir: true`). KServe model pods use `emptyDir` volumes. Without this setting the driver upgrade cannot evict them and gets stuck. This happened on the sandbox. It is a change to your GPU Operator, not to this package, so it is not applied for you.

## Known issue

RHAIIS vLLM 3.2.4 images crash with CUDA error 803 on driver 595.x. This is not caused by this package. If model pods crash after a driver upgrade, check the driver version against the image first.

## Back up Prometheus B

Prometheus B (`prometheus-agg-0`, volume `data-prometheus-agg-0`) holds the only copy of up to six months of billing numbers. If its volume is lost, the history is gone. Raw data in A cannot rebuild it after 30 days.

If the storage class has a CSI snapshot driver (`oc get volumesnapshotclass`), install the `agg-backup` overlay instead of the base. It is the base plus a CronJob `prometheus-agg-backup` that snapshots `data-prometheus-agg-0` every day at 02:30 (cluster time), waits until the snapshot is `readyToUse`, then deletes the oldest snapshots it made beyond `KEEP`. It only deletes snapshots with the label `app.kubernetes.io/managed-by=prometheus-agg-backup`. Set the snapshot class and `KEEP` (default 14) in `manifests/overlays/agg-backup/params.env`, then:

```bash
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/overlays/agg-backup | oc apply --server-side -f -
oc -n ai-infra-monitoring create job --from=cronjob/prometheus-agg-backup prometheus-agg-backup-first   # first snapshot now
oc -n ai-infra-monitoring get volumesnapshot -l app.kubernetes.io/managed-by=prometheus-agg-backup
```

From then on, re-apply the overlay rather than the base, or the CronJob is not updated with the rest. `PrometheusAggBackupStale` (warning) fires when the CronJob has no successful run in the last 26 hours. Without the overlay there is no CronJob and the alert stays quiet. To restore after the volume is lost: scale `prometheus-agg` to 0, create the PVC `data-prometheus-agg-0` (same size and storage class) with `dataSource: {apiGroup: snapshot.storage.k8s.io, kind: VolumeSnapshot, name: <snapshot>}`, scale back to 1. Tested on the sandbox: a PVC made from a snapshot binds and holds B's blocks and WAL; the full swap was not run.

Without snapshot support, back up on a schedule using your storage's tools, or copy the data out: `oc -n ai-infra-monitoring exec prometheus-agg-0 -- tar cf - -C /prometheus . > prometheus-agg-backup.tar`

A snapshot stays in the same cloud account or storage array as the volume, so it is not an off-site copy. Keep copies outside the cluster too. Practice a restore once before you rely on it.

Prometheus A is not the long-term record, but it is not disposable either: for `RETENTION_RAW` (30 days) it holds its own copy of every finalized hour, and it is the only place to recover an hour that never reached B (next section). Do not delete A's volume while B is missing hours; back A up too if you cannot re-sync within 30 days.

### Re-sync Prometheus B from A

Unverified: these commands follow the `promtool` documentation and were not run.

When `FinalizedHourMissingInAgg` fires on B but `FinalizedHourMissing` does not fire on A, A evaluated the hour but the sample never reached B (B was down at hh:00 and A restarted before it could resend). Copy the finalized series of the missing range from A to B while A still has them. Times are Unix milliseconds; take a range a little wider than the gap.

```bash
NS=ai-infra-monitoring; FROM=<start-ms>; TO=<end-ms>
oc -n $NS exec prometheus-raw-0 -- promtool tsdb dump-openmetrics \
  --match='{__name__=~"client:.*_v[12]:1h"}' --min-time=$FROM --max-time=$TO /prometheus > finalized.om
oc -n $NS cp finalized.om prometheus-agg-0:/prometheus/finalized.om
oc -n $NS exec prometheus-agg-0 -- promtool tsdb create-blocks-from openmetrics /prometheus/finalized.om /prometheus
oc -n $NS exec prometheus-agg-0 -- rm /prometheus/finalized.om
```

B loads the new blocks by itself (overlapping blocks are merged at the next compaction). Samples that B already has are written again with the same values, so a range wider than the gap does no harm. Check in Grafana that the hour is back on the GPU clients dashboard.

## Grafana

Open the route (`oc -n ai-infra-monitoring get route grafana`) and sign in with your OpenShift login. Access goes through an OAuth proxy; a user may enter if they can `get` the `grafana` service in `ai-infra-monitoring` (for example, with the `view` role in that namespace).

For scripts, the same rule applies to a bearer token (`--openshift-delegate-urls`): `curl -H "Authorization: Bearer $(oc whoami -t)" https://<route>/api/search`. A user or service account without that access gets 403; a request with no token is sent to the OpenShift login. The proxy needs `tokenreviews` and `subjectaccessreviews` for this; `manifests/base/rbac.yaml` grants both to the `grafana` service account. Dashboards are in the folder "GPU usage": GPU fleet, GPU clients, Serving and platform. The Serving and platform dashboard keeps its install-time settings (operator namespaces, Loki tenants, LogQL label names, llm-d scheduler pod regex) as hidden variables: change the defaults in `tools/gen-dashboards.py` and regenerate, or override one in the URL (`&var-gpu_operator_ns=gpu-operator`). Every Grafana restart (including a dashboard change) signs users out: the proxy cookie secret is new per start.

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

Every alert has a `runbook_url` annotation that points to its section in [docs/runbooks.md](docs/runbooks.md) on GitHub. The file also ships in the tarball. On a closed network, point the links at an internal mirror with one command (GNU sed; on macOS `sed -i ''`), then apply as usual:

```bash
sed -i 's|https://github.com/Liranmoyal/ai-infra-dashboard/blob/main/docs/runbooks.md|https://git.example.internal/ai-infra-dashboard/docs/runbooks.md|' rules/*.rules.yaml rules/agg/*.rules.yaml rules/tests/*.test.yaml tools/check-alerts.py
```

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

- `DcgmExporterDown` inhibits `GpuNodeWithoutMetrics` and `GpuMissingFromMetrics` on the same `node`.
- `GpuNvlinkRecoveryFailed` and `GpuXidHardware` (XID 144-150 are NVLink5) inhibit `GpuNvlinkErrors` on the same `UUID`.
- `KueueQuotaIdle` inhibits `ClientGpuIdle` (and `KueueQuotaUsage`) for the same `client`. `GpuFleetFullButIdle` has no client label and inhibits only `GpuModelCapacity`; keep it next to `ClientGpuIdle`, which names whom to ask.
- `VllmMetricsMissing` inhibits `GpuMemoryUsage` on the same `namespace` and `pod` (a guard: the memory alert already skips vLLM scrape targets).
- `RemoteWriteToAggFailing` inhibits `FinalizedHourMissing` and `FinalizedHourMissingInAgg`.

Never inhibit `AiInfraWatchdog` (Prometheus A) or `AiInfraWatchdogAgg` (Prometheus B); route both to a dead man's switch receiver, and check each heartbeat on its own. They are not called `Watchdog`, so they never mix with OpenShift's own `Watchdog` in a shared Alertmanager.

## PromQL guide

`docs/promql-guide.md` explains every recording rule and how the dashboard queries read the finalized series, with examples to paste into Grafana Explore or Prometheus. Use it before writing your own queries.

## Package contents

`manifests/`, `dashboards/`, `rules/`, `tools/`, `docs/promql-guide.md`, `docs/runbooks.md`, `images.txt`, this file, all from the committed state of the repository. `tools/` also holds the generators and checks (`gen-*.py`, `check-alerts.py`) that you only need to change rules or dashboards. Check the tarball with the `.sha256` file next to it before you carry it in: `shasum -a 256 -c ai-infra-dashboard-<version>.tar.gz.sha256` (or `sha256sum -c`).

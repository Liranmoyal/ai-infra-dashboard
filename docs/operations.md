# Operations

[Label namespaces](#label-namespaces-by-client) · [GPU models](#gpu-models) · [Day-one checklist](#day-one-checklist) ·
[Driver upgrades](#gpu-operator-driver-upgrades) · [Back up Prometheus B](#back-up-and-restore-prometheus-b) ·
[Thresholds](#thresholds-to-tune) · Alerts: [runbooks.md](runbooks.md)

## Label namespaces by client

A GPU's usage goes to the client in the namespace label `client`, else the namespace annotation
`openshift.io/requester`, else `client="unattributed"` (alert `NamespaceWithoutOwner`). Label every namespace that runs
GPU workloads:

```bash
oc label namespace <name> client=<client-name>
tools/attribute-namespaces.sh            # dry run: lists namespaces by source, changes nothing
tools/attribute-namespaces.sh --apply    # labels namespaces that have only the requester annotation
```

`attribute-namespaces.sh` needs `oc`, `jq` and rights to read and label namespaces. `--apply` never overwrites a label
and skips requester values that are not valid label values (for example an email); label those by hand.
`--include-system` adds `openshift-*` and `kube-*` namespaces.

## GPU models

Rules and dashboards hold no model names: models, limits and profiling support come from each GPU's own DCGM series,
and thresholds are shares of each GPU's own memory, power and temperature limits. Seen live on the sandbox: L4 and
Tesla T4 (`modelName` "Tesla T4", no "NVIDIA" prefix), a 2-GPU pod, an idle pod and a free GPU, all attributed per
GPU. On a new GPU node dcgm-exporter restarted 3 times until the node's DCGM hostengine was up, then ran normally.

What NVIDIA documents for the target cards (checked 2026-12-14; the node label is `modelName` with dashes):

| `modelName` | Memory, power limit | Profiling (`DCGM_FI_PROF_*`) | Slowdown temperature | Other |
|---|---|---|---|---|
| `NVIDIA L40` | 48 GB, 300 W | Supported (datacenter Ada) | Expected | PCIe, no NVLink, no MIG |
| `NVIDIA RTX 6000 Ada Generation` | 48 GB, 300 W | Some fields reported missing; busy then falls back to `degraded="true"` | Expected | Workstation card, not in the GPU Operator supported list |
| `NVIDIA RTX PRO 6000 Blackwell Server Edition` | 96 GB, 400-600 W (the power cable can cap it at 450 W) | Not stated | May be blank (margin instead) | GPU Operator supported; MIG up to 4 |
| `NVIDIA B300 SXM6 AC` (some boards `... SXM6 PC`) | 275040 MiB (288 GB), 1100 W | Not stated. Keep `DCGM_FI_PROF_NVLINK_TX/RX_BYTES` off: dcgm-exporter 4.9.0 crashloops on B200 with them | May be blank | 8 GPUs per HGX node, NVSwitch, Fabric Manager and nvlsm in the driver pod, MIG up to 7 |

"RTX 6000" is probably the RTX PRO 6000 Blackwell Server Edition; both variants are handled the same way.

What the rules do for them:

- Temperature: without `DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS`, the slowdown temperature is current +
  `DCGM_FI_DEV_GPU_TEMP_MARGIN_CELSIUS`, so `GpuTemperature` keeps its 80/90% levels.
- `GpuFabricManagerDown`: Fabric Manager status neither 0 (not supported, PCIe cards) nor 3 (success) for 15 minutes.
  Without the NVLink fabric, B300 GPUs lose peer-to-peer.
- XIDs follow NVIDIA's catalog: 13, 31, 43, 45, 94, 109 and 137 hit one application and only warn
  (`GpuXidApplication`); 108 and 147 are IGNORE and never alert; 144-150 (NVLink5, replacing 74 on Blackwell), 154,
  155 and any unknown code page as hardware.
- `GpuEccDoubleBit`, `GpuPcieLinkDegraded` (link width below the widest GPU of the same model), `GpuPcieReplays`,
  `GpuNvlinkErrors` and `GpuNvlinkRecoveryFailed` (critical) use the overlay's fields; PCIe cards report no NVLink
  counters and stay quiet. `DCGM_FI_DEV_ROW_REMAP_PENDING` stays off (not in the exporter's default counters).
- `GpuMissingFromNode` (capacity above allocatable) and `GpuMissingFromMetrics` (fewer GPUs in DCGM than capacity)
  catch one lost GPU; both skip nodes in maintenance or younger than 30 minutes.
- MIG (single strategy keeps `nvidia.com/gpu`): `GpuResourceNotCounted` fires on DCGM series with a `GPU_I_ID` label.
- 8 GPUs per node and multi-GPU pods: allocation joins on GPU UUID, one share per GPU; a GPU missing from DCGM shows in
  `pod:gpu_uncounted:count` and `GpuNodeWithoutMetrics`.

Only the hardware can confirm: the exact `modelName` strings; which profiling fields each card reports (and whether
GR_ENGINE on B300 counts both dies); whether the slowdown field or the margin is reported, and whether both count to
the same threshold; the Fabric Manager status values on B300; the XID series labels in dcgm-exporter 4.9; and
per-instance labels in MIG mode.

Sources: DCGM field identifiers and feature overview, `dcgm_structs.h` in github.com/NVIDIA/DCGM, the NVIDIA XID
catalog, GPU Operator platform support and 26.7 release notes, the Fabric Manager user guide, NVIDIA product pages,
the Oracle OCI B300 quick start, NVIDIA cluster-readiness-engine ADR 094, DigitalOcean monitoring limits.

### Day-one checklist

About 10 minutes, read-only, on the target after installing with the profiling overlay. Queries go to Prometheus A:

```bash
q() { oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool query instant http://localhost:9090 "$1"; }
```

1. Exporter runs with the overlay: `oc -n nvidia-gpu-operator get pods -l app=nvidia-dcgm-exporter` (Running, no
   restarts), then `oc -n nvidia-gpu-operator logs -l app=nvidia-dcgm-exporter --tail=300 | grep -i -E "profil|dcp|not supported|error"`.
2. Models and counts: `q 'count by (modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO{job="dcgm-exporter"})'` totals
   `q 'sum(kube_node_status_capacity{resource="nvidia_com_gpu"})'`. Write the real `modelName` strings into the table above.
3. Every field per model; each count equals that model's GPU count from step 2:
   ```bash
   q 'count by (modelName, __name__) ({job="dcgm-exporter", __name__=~"DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO|DCGM_FI_PROF_SM_UTIL_RATIO|DCGM_FI_DEV_FB_USED_BYTES|DCGM_FI_DEV_FB_CAPACITY_BYTES|DCGM_FI_DEV_BOARD_POWER_WATTS|DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS|DCGM_FI_DEV_GPU_TEMP_CELSIUS|DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS|DCGM_FI_DEV_GPU_TEMP_MARGIN_CELSIUS|DCGM_FI_DEV_CLOCKS_EVENT_REASONS|DCGM_FI_DEV_FABRIC_MANAGER_STATUS"})'
   ```
   GR_ENGINE missing: busy for that model is `degraded="true"`. Slowdown or margin: at least one per GPU. Fabric
   Manager status: B300 only. `DCGM_FI_DEV_XID_ERROR` has no series until a first XID.
4. Derived series cover every GPU: `q 'count by (modelName, degraded) (gpu:busy:ratio)'` and
   `q 'count by (modelName) (gpu:temperature_to_slowdown:ratio)'`. A model missing from the second has neither
   slowdown nor margin, and `GpuTemperature` is blind for it.
5. Limits: `q 'max by (modelName) (DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS)'` (B300 about 1100, RTX PRO 450 or
   600, L40 and RTX 6000 Ada 300) and `q 'max by (modelName) (DCGM_FI_DEV_FB_CAPACITY_BYTES)'`.
6. Profiling is real: while a GPU job runs, `q 'max by (modelName) (DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO)'` is above 0
   and below `q 'max by (modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO)'`.
7. B300 joins: `q 'count by (hostname, modelName) (DCGM_FI_DEV_GPU_UTIL_RATIO)'` is 8 per B300 node. With a multi-GPU
   pod running, `q 'pod:gpu_uncounted:count > 0'` and `q 'gpu:allocated:share < 1'` are empty, and
   `q 'count by (namespace, pod) (gpu:allocated:share)'` equals its GPU request.
8. Fabric: `q 'DCGM_FI_DEV_FABRIC_MANAGER_STATUS != 0'` is 3 on every B300 GPU;
   `oc -n nvidia-gpu-operator logs <driver pod> | grep -i -E "fabric|nvlsm"` on a B300 node shows both started.
9. MIG is off: `q 'count by (node) ({job="dcgm-exporter", GPU_I_ID!=""})'` is empty.
10. Pods are attached: `q 'count(DCGM_FI_DEV_GPU_UTIL_RATIO{pod!=""})'` equals `q 'sum(pod:gpu_requested:count)'`.
11. NVLink (B300): `q 'count by (modelName, __name__) ({job="dcgm-exporter", UUID!="", __name__=~"DCGM_FI_DEV_NVLINK_.*_TOTAL"})'`
    is 8 per B300 node for each field the card reports, and empty for L40 and RTX. Note which of `_CRC_ERROR`,
    `_REPLAY`, `_RECOVERY` appear. While a multi-GPU job runs,
    `q 'max by (modelName) (rate(DCGM_FI_DEV_NVLINK_TX_BYTES_TOTAL{UUID!=""}[5m]))'` is above 0 and the GPU fleet
    "GPU-to-GPU links (NVLink)" row shows lines. `q 'count by (__name__) ({job="dcgm-exporter", nvlink!=""})'` shows the per-link copies
    (up to 18 links per GPU); drop them in the scrape config if the series count hurts. On the node,
    `nvidia-smi nvlink -s` lists every link Active and `nvidia-smi nvlink -e` agrees with the counters.

## GPU Operator driver upgrades

Set `spec.driver.upgradePolicy.podDeletion.deleteEmptyDir: true` in the GPU Operator ClusterPolicy. KServe model pods
use `emptyDir`; without it the driver upgrade cannot evict them and gets stuck (seen on the sandbox). It is your GPU
Operator's setting, so this package does not apply it.

Known issue: RHAIIS vLLM 3.2.4 images crash with CUDA error 803 on driver 595.x (not caused by this package). If model
pods crash after a driver upgrade, check the driver version against the image first.

## Back up and restore Prometheus B

Prometheus B (`prometheus-agg-0`, volume `data-prometheus-agg-0`) holds the only copy of up to six months of billing
numbers; A cannot rebuild it after 30 days. Install the [backup overlay](install.md#back-up-prometheus-b) if the
storage has CSI snapshots. `PrometheusAggBackupStale` (warning) fires when its CronJob has no successful run in 26
hours.

- Restore: scale `prometheus-agg` to 0, create PVC `data-prometheus-agg-0` (same size and storage class) with
  `dataSource: {apiGroup: snapshot.storage.k8s.io, kind: VolumeSnapshot, name: <snapshot>}`, scale back to 1. A PVC
  made from a snapshot was tested (binds, holds B's blocks and WAL); the full swap was not run.
- Without snapshots: use your storage's tools, or
  `oc -n ai-infra-monitoring exec prometheus-agg-0 -- tar cf - -C /prometheus . > prometheus-agg-backup.tar`.
- A snapshot stays in the same cloud account or array: keep copies outside the cluster too, and practise a restore.
- Prometheus A holds its own copy of every finalized hour for `RETENTION_RAW` (30 days) and is the only place to
  recover an hour that never reached B. Do not delete A's volume while B is missing hours.

### Re-sync Prometheus B from A

Not run yet; follows the `promtool` documentation. When `FinalizedHourMissingInAgg` fires on B but
`FinalizedHourMissing` does not fire on A, A evaluated the hour but it never reached B (B down at hh:00, then A
restarted). Copy the range from A while A still has it; times are Unix milliseconds, a little wider than the gap:

```bash
NS=ai-infra-monitoring; FROM=<start-ms>; TO=<end-ms>
oc -n $NS exec prometheus-raw-0 -- promtool tsdb dump-openmetrics \
  --match='{__name__=~"client:.*_v[12]:1h"}' --min-time=$FROM --max-time=$TO /prometheus > finalized.om
oc -n $NS cp finalized.om prometheus-agg-0:/prometheus/finalized.om
oc -n $NS exec prometheus-agg-0 -- promtool tsdb create-blocks-from openmetrics /prometheus/finalized.om /prometheus
oc -n $NS exec prometheus-agg-0 -- rm /prometheus/finalized.om
```

B loads the blocks by itself and merges overlaps at the next compaction; samples it already has are rewritten with
the same values. Check that the hour is back on the GPU clients dashboard.

## LiteLLM gateway

Optional. vLLM does not know who sends a request; LiteLLM, the gateway in front of vLLM and llm-d, does. When
LiteLLM runs, Prometheus A scrapes it (job `litellm`) and the Serving and platform dashboard's collapsed
"Gateway (LiteLLM)" row fills: per key requests, tokens, errors, 429 refusals and spend; served vs refused vs failed
traffic; backend failures and fallbacks. Alerts: LlmUserSpamming, LlmUserRateLimited, LlmBudgetNearlyExhausted,
LiteLLMDeploymentFailing, LiteLLMDown ([runbooks](runbooks.md#llmuserspamming)). Without LiteLLM nothing fires and
the panels say "LiteLLM not detected".

1. Turn on LiteLLM's Prometheus metrics in its `config.yaml`. `prometheus_exclude_labels` is optional: it keeps
   labels the rules do not use, set by the caller (`end_user`, `user_agent`, `client_ip`) or personal
   (`user_email`), out of Prometheus. Do not use `prometheus_metrics_config` for this: it emits only the metrics it
   lists.

   ```yaml
   litellm_settings:
     callbacks: ["prometheus"]
     prometheus_initialize_budget_metrics: true   # budget gauges for every key and team, not only active ones
     prometheus_exclude_labels: [end_user, user_agent, client_ip, user_email]
   ```

2. From LiteLLM v1.85.0, `/metrics` needs a LiteLLM API key. Create a dedicated virtual key and store it (the
   Secret is needed even with `require_auth_for_metrics_endpoint: false`; then any value works):

   ```bash
   oc -n ai-infra-monitoring create secret generic litellm-metrics-token --from-file=token=./litellm-key.txt
   ```

   The key is sent only to pods in the LiteLLM namespace. If the target stays down after a few minutes, restart
   `prometheus-raw-0` (an optional Secret volume created later can take a kubelet sync to appear).
3. `install.sh` finds the LiteLLM namespace from a Deployment labelled `app.kubernetes.io/name=litellm`;
   otherwise the job looks in namespace `litellm`. It scrapes container port 4000 (LiteLLM's default).

Licence: LiteLLM's docs mark the `prometheus` callback "Enterprise LiteLLM only" on some pages (the load-test guide)
and not on the Prometheus page itself. Check your licence before relying on it. Everything here uses only that
callback's metrics; the budget alert needs keys or teams with a `max_budget`.

Identity: alerts and panels are per LiteLLM key (with its team and user). A LiteLLM team is not the namespace
`client` label and nothing joins the two; name LiteLLM teams after clients to compare them by eye.

## Thresholds to tune

Placeholders for the team to decide. After a rule change, run `make check` and apply ([restart timing](install.md#upgrade-and-re-apply)).

| What | Where | Default |
| --- | --- | --- |
| `ClientGpuIdle` | `rules/alerts.rules.yaml` (and `rules/tests/alerts.test.yaml`) | `idle_threshold` 0.05, `idle_for` 2h |
| `WorkbenchGpuIdle` | `rules/rhoai.rules.yaml` (and `rules/tests/rhoai.test.yaml`) | busy below 0.05 for 2h, same as `ClientGpuIdle`; keep it at or below your workbench idle-culling timeout |
| `MaasRateLimited` | `rules/rhoai.rules.yaml` | more than 0.2 of the checked requests refused for 15m |
| `MaasGatewayErrors` | `rules/rhoai.rules.yaml` | more than 5% 5xx with more than 0.1 requests per second, for 10m |
| `RhoaiComponentNotReady`, `InferenceServiceNotReady` | `rules/rhoai.rules.yaml` | 15m; raise it if large models take longer to load |
| Serving success SLO | `serving:slo:ratio`, top of `rules/serving.rules.yaml` | 99% |
| Serving latency SLO | `serving:latency_slo:ratio`; the 2.5 s and 0.1 s limits are `le` literals in the two `*_good` records | 95%. The limits (2.5 s time to first token, 0.1 s inter-token) and the 95% target are starting defaults: set them per workload |
| `GpuNvlinkErrors` | `rules/alerts.rules.yaml` | 0.05 errors per second on one counter for 30 minutes |
| `GpuPcieReplays` | `rules/alerts.rules.yaml` | 0.05 replays per second |
| Capacity levels | `capacity:warning:ratio`, `capacity:critical:ratio` in `rules/capacity.rules.yaml` | 80%, 90% |
| `VllmMetricsMissing` image match | `vllm\|llm-d` regex in `rules/health.rules.yaml` | change if your runtime image has another name |
| "Reserved but doing nothing" stat colour | GPU fleet dashboard (`tools/gen-dashboards.py`) | orange at 0.5 GPUs fleet-wide |
| `LlmUserSpamming` | `rules/gateway.rules.yaml` (and `rules/tests/gateway.test.yaml`) | 10x the key's own daily average and above 1 request per second, for 10 minutes |
| `LlmUserRateLimited` | `rules/gateway.rules.yaml` | over 20% of a key's requests refused (429), above 0.05 requests per second, for 15 minutes |
| `LlmBudgetNearlyExhausted` | `rules/gateway.rules.yaml` | under 10% of the team or key budget left |
| `LiteLLMDeploymentFailing` | `rules/gateway.rules.yaml` | 0.05 failures per second from one deployment for 10 minutes |
| Price per GPU-hour (Cost row) | `gpu_hour_price` variable at the top of the GPU clients dashboard; to keep it, change its default in `tools/gen-dashboards.py` or save a copy of the dashboard | 0 (costs hidden) |
| `LlamaStackNotReady`, `GuardrailsOrchestratorNotReady` | `rules/llamastack.rules.yaml` | 15 minutes not Ready |

Llama Stack and the Guardrails Orchestrator publish no Prometheus metrics in 3.4 (Llama Stack: OpenTelemetry (OTLP) push; orchestrator: `OTLP_EXPORT` push), so only the custom resource phase is watched (kube-state-metrics,
`config/ksm-crs.yaml`; table in the Serving dashboard row "Llama Stack and Guardrails"). To see request and detector metrics, push OTLP
to a collector and add a scrape job. Detector models run as ordinary pods and are attributed by namespace like any other.

The `llm-d-epp` scrape job drops the request-body label `model_name` and fails the scrape above 5000 series. The
`litellm` job fails above 20000 series (LiteLLMDown fires); `prometheus_exclude_labels` above keeps it far below.

## OpenShift AI and Models-as-a-Service

What this stack adds, and what it leaves to OpenShift AI's own monitoring (the DSCInitialization `monitoring` stack:
Cluster Observability Operator, Tempo, OpenTelemetry; the MaaS usage dashboard in the OpenShift AI dashboard, which
reads Limitador through User Workload Monitoring). Neither is needed nor duplicated here: per-user usage history and
chargeback CSV stay in the MaaS usage dashboard; this stack correlates the same counters with GPUs and clients.

- **Suite state** (kube-state-metrics CustomResourceState, `manifests/base/config/ksm-crs.yaml`): the `<Component>Ready`
  conditions of the DataScienceCluster, InferenceService and LLMInferenceService `Ready`, RayCluster state.
  `rhoai_object:ready:bool` joins them with the client; the Serving dashboard row "OpenShift AI and MaaS" lists what
  is not ready. A CRD that is not installed is skipped by kube-state-metrics (it starts watching once the CRD
  appears), so the same config works with any subset of components.
- **What holds a GPU**: the Workload column of "Which GPUs each team holds" (GPU clients) now tells `workbench`,
  `inference`, `ray`, `training` and `other` apart, from pod labels (`notebook-name`, `ray.io/cluster`,
  `training.kubeflow.org/job-name`, `jobset.sigs.k8s.io/jobset-name`). `WorkbenchGpuIdle` names the idle workbench.
- **MaaS** (optional scrape jobs `maas-limitador`, `maas-authorino`, `maas-gateway`): tokens and requests per
  subscription from Limitador (`authorized_hits`, `authorized_calls`), refusals (`limited_calls`, per Limitador
  namespace only), and requests and 5xx at the `maas-default-gateway` Envoy. A user label appears only with the MaaS
  `captureUser` setting (off by default, GDPR); subscriptions are not mapped to clients (no clean join).
- Not covered: Data Science Pipelines, Model Registry, TrustyAI/Guardrails and Llama Stack (OGX) objects beyond their
  DataScienceCluster component condition; Training jobs and RayJobs beyond the GPUs their pods hold; Authorino's own
  latency metrics (scraped for `up` only).

If Limitador and Authorino run in a namespace with NetworkPolicies, allow ingress from `ai-infra-monitoring` to port
8080; the gateway pods need port 15090.

## Alert routing

Every alert has `severity` and `layer` labels. Suggested routes (as in `examples/alertmanager/alertmanager.yaml`):

| Match | Send to | Repeat |
| --- | --- | --- |
| `alertname=~"AiInfraWatchdog\|AiInfraWatchdogAgg"` | dead man's switch (alert when it stops) | 1m |
| `severity="critical"` | on-call pager | 1h |
| `severity="warning"` | team channel | 12h |

Add a `layer` match (for example `layer="hardware"` to the infrastructure team) if teams split by layer. Keep the [inhibit rules](promql-guide.md#alertmanager-inhibit-rules-recommended).

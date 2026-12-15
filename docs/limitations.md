# Limitations: what is not verified

Tested only on a sandbox: OpenShift 4.20 SNO on AWS, GPU Operator 26.7, dcgm-exporter 4.9, three GPU nodes (1x L4,
4x T4, 4x L4), four clients at once. Everything below is covered by docs and `promtool` tests only, unless it says
otherwise.

## Hardware

- **L40, RTX 6000 Ada / RTX PRO 6000 Blackwell, B300**: checked against NVIDIA docs and synthetic series
  (`rules/tests/gpu-models.test.yaml`). What only the cards can confirm: [operations.md](operations.md#gpu-models).
- **B300 NVLink**: the overlay's `DCGM_FI_DEV_NVLINK_*_TOTAL` fields (TX/RX bytes, CRC error, replay, recovery,
  recovery successful/failed), the NVLink row, `GpuNvlinkErrors` and `GpuNvlinkRecoveryFailed`. Names come from
  dcgm-exporter 4.9.0 and go-dcgm v1.4712.2; whether B300 reports the Hopper data-link counters, and how many per-link
  copies, is unknown. No link up/down alert: dcgm-exporter 4.9 has no per-link status (it reads only links up at
  start), so a failed recovery stands in. [Day-one step 11](operations.md#day-one-checklist).
- **Shared GPUs** (time-slicing, MIG) not tested; several GPUs per node and several GPU nodes were.

## Platform versions and layouts

- **Kubernetes other than OpenShift**: tested only on kind without GPUs (install, Grafana login, dashboards, rules
  without errors). No GPU Operator, Kueue, Loki, Ingress or backup there, so GPU attribution was not seen live.
- **llm-d on OpenShift AI 3.4.2**: checked on 3.5.6 (one replica, no prefill/decode split, so no routing sidecar;
  vLLM engine on HTTPS 8000, EPP checks a bearer token on 9090) and 3.6.0-ea.2 (two replicas on 4x L4: same jobs and
  names, even router split, tokens per client and per-GPU attribution correct). 3.4.2 may differ.
- **OpenShift AI 3.6+** adds a NetworkPolicy per LLMInferenceService that admits only the built-in monitoring
  namespaces: apply `examples/llm-d/networkpolicy.yaml` in each llm-d namespace, or the `llm-d` and `llm-d-epp` jobs
  time out (`up=0`).
- **Kueue**: only one ClusterQueue per client was tested. Quota set on a Cohort is not counted, only ClusterQueue
  nominal quota.
- **Usernames** such as emails: rules and unit tests only.
- **Pod churn**: an hour is complete only if all of a client's GPUs were counted in 59 of 60 minutes. Whether pod
  starts and stops leave a minute where kube-state-metrics and DCGM disagree is unmeasured; many short pods may mean
  more incomplete hours.

## Alerts not seen firing live

- `GpuTemperature` thermal-margin fallback, `GpuFabricManagerDown`, MIG via `GPU_I_ID` (`GpuResourceNotCounted`),
  XIDs 137 and 144-150: per the DCGM field reference and NVIDIA XID catalog.
- `KueueReservedNotAllocated` (`kube_pod_status_unschedulable`) and MIG or `nvidia.com/gpu.shared` capacity
  (`GpuResourceNotCounted`): per the kube-state-metrics docs.
- Alerts from the [best-practice review](dev/best-practices-gaps-2026-12-15.md) (serving SLO burn, Kueue wait and
  evictions, lost GPU, ECC, row remap, PCIe, Prometheus meta alerts): evaluated without errors, never fired on a real
  fault.
- `ClientGpuIdle`: seen only pending (`for: 2h`).
- `PrometheusAggBackupStale`: the CronJob, retention and a PVC restored from a snapshot worked, but the sandbox
  kube-state-metrics had no `cronjobs`, so the alert never evaluated.
- An alert from Prometheus B reaching Alertmanager: `FinalizedHourMissingInAgg` never fired; only B's target status
  was seen.

## Not covered by design

- **No owner label**: alerts and panels name the client (namespace owner), not a person or team on call; route by
  `client` in Alertmanager.
- **No host CPU, memory or disk I/O panels**: node-exporter belongs to the platform's own monitoring; these
  dashboards cover GPUs, serving and accounting only.
- **Node name = DCGM hostname**: Serving's per-pod panels get the node from `kube_pod_info` and link to GPU fleet
  `var-node`, which is filled from DCGM's `hostname`. Both are the Kubernetes node name on OpenShift and the sandbox;
  where DCGM reports another host name, the link opens GPU fleet with no matching node.

## Integrations and procedures

- **Production LokiStack**: verified on a sandbox LokiStack only (Logging and Loki Operator 6.6.3, `1x.demo`, ViaQ,
  MinIO, `examples/loki/`); every panel returned data except node errors (none logged). Run `tools/loki-preflight.sh`
  first ([install.md](install.md#loki-token)).
- **XID lines in Loki**: no XID happened. Kernel messages, including the driver's `NVRM:` lines, reach the
  infrastructure tenant (`"TRANSPORT":"kernel"`), so XIDs should too. The Xid and PCI address parsers were checked on a
  sample line only.
- **Your Alertmanager**: delivery checked against `examples/alertmanager/` only; the OpenShift built-in option only
  up to its 401.
- **Commands not run**: image mirroring, the Prometheus B restore swap and tar copy, and the re-sync from A.

# DCGM fixture notes (sandbox capture 2026-12-14)

`fixtures/dcgm.prom` is one scrape of the sandbox DCGM exporter, taken by `tools/capture-dcgm.sh`.
Recaptured in the live pass after the driver upgrade to 595.91.07: the GPU is allocated to a crashlooping
vLLM pod and idle (GPU_UTIL 0, GR_ENGINE 0, SM 0, FB used 0). The first capture (driver 580.82.07) was taken
while the GPU was busy (GPU_UTIL 0.97, GR_ENGINE 0.72, SM 0.67).

## Exporter

- GPU Operator `gpu-operator-certified.v26.7.3`, namespace `nvidia-gpu-operator`, ClusterPolicy `gpu-cluster-policy`.
- Image `nvcr.io/nvidia/k8s/dcgm-exporter:4.7.0-4.9.0-distroless@sha256:2490e1dfb5baaee6765ef2841813af7d978bb459a566c22c326a8fc27c64eea9`
  (DCGM 4.7.0, dcgm-exporter 4.9.0; the log line is `Starting dcgm-exporter Version=4.9.0`).
- Remote host engine `nvidia-dcgm:5555`. Service `nvidia-dcgm-exporter:9400`, ServiceMonitor `nvidia-dcgm-exporter`.
- Driver `595.91.07` (was `580.82.07` at the first capture), GPU `NVIDIA L4`, one GPU, no MIG.

## Metric names changed in dcgm-exporter 4.x

The 4.x default counters use new names with unit suffixes, and some units changed.
The 3.x names are gone. The image still ships `1.x-compatibility-metrics.csv`, which is deprecated, has
`dcgm_*` lowercase names and is not the 3.x set either. Rules and dashboards must use the names below.

| Assumed (3.x) name | Real name on the sandbox | Status | Unit change |
|---|---|---|---|
| `DCGM_FI_PROF_GR_ENGINE_ACTIVE` | `DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO` | present (default) | none, 0..1 |
| `DCGM_FI_PROF_SM_ACTIVE` | `DCGM_FI_PROF_SM_UTIL_RATIO` | present only with the overlay `manifests/overlays/dcgm-profiling/` (commented out in the defaults) | none, 0..1 |
| `DCGM_FI_DEV_GPU_UTIL` | `DCGM_FI_DEV_GPU_UTIL_RATIO` | present (default) | was percent 0..100, now 0..1 |
| `DCGM_FI_DEV_FB_USED` | `DCGM_FI_DEV_FB_USED_BYTES` | present (default) | was MiB, now bytes |
| `DCGM_FI_DEV_FB_FREE` | `DCGM_FI_DEV_FB_FREE_BYTES` | present (default) | was MiB, now bytes |
| (none) | `DCGM_FI_DEV_FB_CAPACITY_BYTES`, `DCGM_FI_DEV_FB_RESERVED_BYTES` | present (default) | bytes |
| `DCGM_FI_DEV_POWER_USAGE` | `DCGM_FI_DEV_BOARD_POWER_WATTS` | present (default) | W, same |
| `DCGM_FI_DEV_POWER_MGMT_LIMIT` | `DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS` | present only with the overlay (commented out in the defaults); 72 on the L4. `..._LIMIT_REQUESTED_WATTS` stays off | W |
| `DCGM_FI_DEV_GPU_TEMP` | `DCGM_FI_DEV_GPU_TEMP_CELSIUS` | present (default) | C, same |
| `DCGM_FI_DEV_SLOWDOWN_TEMP` | `DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS` | present only with the overlay (commented out in the defaults); 95 on the L4 | C |
| `DCGM_FI_DEV_XID_ERRORS` | `DCGM_FI_DEV_XID_ERROR` (singular) | enabled in the defaults but no series in the scrape: no XID since driver load, and the exporter skips blank values | value of the last XID |
| (none) | `DCGM_EXP_XID_ERRORS_COUNT` (gauge, window), `DCGM_EXP_XID_ERRORS_TOTAL` (counter) | absent: commented out in the defaults | count |

Other series in the scrape: `DCGM_FI_DEV_SM_CLOCK_HERTZ`, `DCGM_FI_DEV_MEMORY_CLOCK_HERTZ`,
`DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL`, `DCGM_FI_DEV_MEMORY_UTIL_RATIO`, `DCGM_FI_DEV_ENC_UTIL_RATIO`,
`DCGM_FI_DEV_DEC_UTIL_RATIO`, `DCGM_FI_DEV_PCIE_REPLAY_TOTAL`, `DCGM_FI_DEV_ROW_REMAP_*`,
`DCGM_FI_DEV_VGPU_LICENSE_STATUS`, `DCGM_FI_PROF_DRAM_UTIL_RATIO`, `DCGM_FI_PROF_TENSOR_UTIL_RATIO`,
`DCGM_FI_PROF_PCIE_TX_BYTES`, `DCGM_FI_PROF_PCIE_RX_BYTES`.
`DCGM_FI_DEV_MEMORY_TEMP_CELSIUS` and `DCGM_FI_DEV_NVLINK_THROUGHPUT_BYTES_PER_SECOND` are enabled but
the L4 reports nothing for them.

## Labels

- Hostname label: `hostname` (lowercase). There is no `Hostname` label.
- Full label set of a GPU series with a pod attached, in exporter order:

```
DCGM_FI_PROF_SM_UTIL_RATIO{gpu="0",UUID="GPU-ec622b5d-5c0a-1093-2c8a-702b10e17cf7",pci_bus_id="00000000:36:00.0",device="nvidia0",modelName="NVIDIA L4",hostname="ip-10-0-3-164.eu-central-1.compute.internal",DCGM_FI_SYSTEM_DRIVER_VERSION="595.91.07",container="kserve-container",namespace="my-first-model",pod="llama-32-3b-instruct-predictor-6c7fbd4c9c-ms4vh"} 0
```

- Every series, including the two limits, carries the same label set, so the limits also get `namespace`/`pod`
  while a pod holds the GPU. Join limits to usage on `UUID` (or `hostname`+`gpu`), not on `pod`.
- The driver version label is `DCGM_FI_SYSTEM_DRIVER_VERSION` (the 3.x name was `DCGM_FI_DRIVER_VERSION`).
- These are labels on the exporter page. After the ServiceMonitor scrape, Prometheus also adds target
  labels (`instance`, `job`, `endpoint`, `service`), and the exporter's `namespace`/`pod` become
  `exported_namespace`/`exported_pod` unless the ServiceMonitor sets `honorLabels: true`. The ClusterPolicy
  has `spec.dcgmExporter.serviceMonitor.honorLabels` for this; it is not set on the sandbox. Not checked
  against the cluster Prometheus in this task.

## GPU workload during the capture

Current capture: the single L4 is allocated to the KServe pod
`my-first-model/llama-32-3b-instruct-predictor-6c7fbd4c9c-ms4vh`, whose vLLM container crashloops with CUDA
error 803 after the driver upgrade, so the GPU is allocated but idle. Driver upgrade changed nothing in the
exporter page except values: same 26 series, same metric names, same label names, same HELP/TYPE lines
(`DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL` restarted from a low value with the driver reload).

First capture: the single L4 was allocated to the KServe pod `my-first-model/llama-32-3b-instruct-predictor-6c7fbd4c9c-dz244`
(vLLM, Llama 3.2 3B). A separate test pod requesting `nvidia.com/gpu: 1` cannot schedule, so none was
created. The GPU was loaded with completion requests to that model through `oc port-forward` while the
capture ran.

## LiteLLM fixture (synthetic)

`fixtures/litellm.prom` is not a capture: no LiteLLM runs on the sandbox. Names and labels follow
docs.litellm.ai/docs/proxy/prometheus (counters end in `_total`, as in the docs' PromQL examples). It holds four
keys in three teams: `batch-bot` sends most requests and gets many 429s, team `team-vision` has 4.4 of 100 left, and
deployment `llama-70b-b` fails (503, timeouts) with fallbacks to `llama-3-8b`. Replace it with a real scrape when
LiteLLM is available.

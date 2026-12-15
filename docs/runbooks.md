# Alert runbooks

One section per alert name, grouped by layer. A warning and a critical rule with the same name share a section.
Every alert links to its section through the `runbook_url` annotation; `tools/check-alerts.py` (run by `make check`)
fails if an alert has no `runbook_url` or its section is missing.

**Air-gapped.** This file also ships in the tarball (`docs/runbooks.md`). To point the links at an internal mirror,
rewrite the URL prefix in the rules, their tests and the linter (GNU sed; on macOS use `sed -i ''`), then apply the
manifests again ([install.md](install.md#upgrade-and-re-apply)):

```bash
sed -i 's|https://github.com/liranmoyal/ai-infra-dashboard/blob/main/docs/runbooks.md|https://git.example.internal/ai-infra-dashboard/docs/runbooks.md|' rules/*.rules.yaml rules/agg/*.rules.yaml rules/tests/*.test.yaml tools/check-alerts.py
```

**Conventions.** Dashboard paths are relative to the Grafana route; the alert's own `dashboard` annotation has the
filled-in variables. `q` runs PromQL on Prometheus A (the [day-one](operations.md#day-one-checklist) helper), `qb` on Prometheus B. GPU Operator
pods are in `nvidia-gpu-operator`; `<driver pod>` is the driver daemonset pod on the node, found with
`oc -n nvidia-gpu-operator get pods -o wide --field-selector spec.nodeName=<node>`. "Related" lists the recommended
Alertmanager inhibit rules ([promql-guide.md](promql-guide.md#alertmanager-inhibit-rules-recommended)).

```bash
q()  { oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool query instant http://localhost:9090 "$1"; }
qb() { oc -n ai-infra-monitoring exec prometheus-agg-0 -- promtool query instant http://localhost:9090 "$1"; }
```

## Contents

- [Hardware](#hardware): [GpuXidHardware](#gpuxidhardware), [GpuFabricManagerDown](#gpufabricmanagerdown), [GpuMissingFromNode](#gpumissingfromnode), [GpuMissingFromMetrics](#gpumissingfrommetrics), [GpuRowRemapFailed](#gpurowremapfailed), [GpuRowRemapUncorrectable](#gpurowremapuncorrectable), [GpuPcieReplays](#gpupciereplays), [GpuEccDoubleBit](#gpueccdoublebit), [GpuPcieLinkDegraded](#gpupcielinkdegraded), [GpuNvlinkErrors](#gpunvlinkerrors), [GpuNvlinkRecoveryFailed](#gpunvlinkrecoveryfailed), [GpuClockThrottle](#gpuclockthrottle), [GpuTemperature](#gputemperature)
- [Workload](#workload): [GpuXidApplication](#gpuxidapplication), [GpuMemoryUsage](#gpumemoryusage), [GpuPodRestarting](#gpupodrestarting)
- [Serving](#serving): [VllmMetricsMissing](#vllmmetricsmissing), [VllmSaturated](#vllmsaturated), [VllmPreempting](#vllmpreempting), [ServingErrorBudgetBurn](#servingerrorbudgetburn), [VllmTtftSlo](#vllmttftslo), [VllmInterTokenLatencySlo](#vllmintertokenlatencyslo), [LlmdEppNoReadyEndpoints](#llmdeppnoreadyendpoints), [LlmdEppErrors](#llmdepperrors), [LlmUserSpamming](#llmuserspamming), [LlmUserRateLimited](#llmuserratelimited), [LlmBudgetNearlyExhausted](#llmbudgetnearlyexhausted), [LiteLLMDeploymentFailing](#litellmdeploymentfailing), [LlamaStackNotReady](#llamastacknotready), [GuardrailsOrchestratorNotReady](#guardrailsorchestratornotready)
- [Scheduling](#scheduling): [KueueClientBlocked](#kueueclientblocked), [KueueAdmissionWaitHigh](#kueueadmissionwaithigh), [KueueWorkloadsEvicted](#kueueworkloadsevicted), [KueueQuotaUsage](#kueuequotausage), [KueueReservedNotAllocated](#kueuereservednotallocated), [GpuPodUnschedulable](#gpupodunschedulable)
- [Accounting](#accounting): [ClientGpuIdle](#clientgpuidle), [GpuSharedByMultiplePods](#gpusharedbymultiplepods), [GpuResourceNotCounted](#gpuresourcenotcounted), [NamespaceWithoutOwner](#namespacewithoutowner), [FinalizedHourMissing](#finalizedhourmissing), [GpuFleetFullButIdle](#gpufleetfullbutidle), [KueueQuotaIdle](#kueuequotaidle), [FinalizedHourMissingInAgg](#finalizedhourmissinginagg)
- [Platform](#platform): [GpuModelCapacity](#gpumodelcapacity), [GpuDriverUpgradeStuck](#gpudriverupgradestuck), [GpuNodeMaintenanceLong](#gpunodemaintenancelong)
- [Monitoring](#monitoring): [DcgmExporterDown](#dcgmexporterdown), [GpuNodeWithoutMetrics](#gpunodewithoutmetrics), [PrometheusStorage](#prometheusstorage), [KubeStateMetricsDown](#kubestatemetricsdown), [RemoteWriteToAggFailing](#remotewritetoaggfailing), [PrometheusRuleFailures](#prometheusrulefailures), [KueueMetricsMissing](#kueuemetricsmissing), [LiteLLMDown](#litellmdown), [PrometheusBadConfig](#prometheusbadconfig), [PrometheusNotificationsFailing](#prometheusnotificationsfailing), [PrometheusNotIngesting](#prometheusnotingesting), [PrometheusAggBackupStale](#prometheusaggbackupstale), [AiInfraWatchdog](#aiinfrawatchdog), [AiInfraWatchdogAgg](#aiinfrawatchdogagg), [InferenceServiceNotReady](#inferenceservicenotready), [MaasRateLimited](#maasratelimited), [MaasGatewayErrors](#maasgatewayerrors), [MaasPolicyEnforcerDown](#maaspolicyenforcerdown), [WorkbenchGpuIdle](#workbenchgpuidle), [RhoaiComponentNotReady](#rhoaicomponentnotready)

## Hardware

### GpuXidHardware

- **Means:** a GPU reported a new hardware or driver XID: any code except the application set (13, 31, 43, 45, 94, 109, 137) and the ignored 108 and 147. An unknown code counts as hardware.
- **Severity:** critical, no `for` (a code counts as new for 10 minutes).
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `q 'gpu:xid_new:code'` for the code and GPU; the node kernel log: `oc debug node/<node> -- chroot /host journalctl -k -b | grep -E 'NVRM|Xid'`.
- **Likely causes:** 48 double-bit ECC, 63/64 row remapping, 74 NVLink (before Blackwell), 79 GPU fell off the bus, 92 high single-bit ECC rate, 95 uncontained ECC, 119/120 GSP, 140, 144-150 NVLink5 on Blackwell, 154 recovery action changed.
- **What to do:** look up the code's recovery action in the NVIDIA XID catalog (docs.nvidia.com/deploy/xid-errors). If it needs a GPU reset or reboot, drain the node first (`oc adm drain <node> --ignore-daemonsets --delete-emptydir-data`). Open a hardware case for 79 or for a code that comes back after a reset; 64 with GpuRowRemapFailed means RMA.
- **Related:** inhibits GpuClockThrottle, GpuTemperature, GpuMemoryUsage, GpuXidApplication and GpuNvlinkErrors on the same `UUID`.

### GpuFabricManagerDown

- **Means:** the GPUs of a node report Fabric Manager status other than 3 (healthy): 1 not started, 2 starting, 4 failed, 5 unrecognized, 6 NVML too old. Without the NVLink fabric, peer-to-peer is lost and multi-GPU jobs fail or run slowly. Skipped while the node is in maintenance.
- **Severity:** critical, for 15m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>`.
  `q 'DCGM_FI_DEV_FABRIC_MANAGER_STATUS{job="dcgm-exporter"} != 3'`; `oc -n nvidia-gpu-operator logs <driver pod> | grep -i -E "fabric|nvlsm"`.
- **Likely causes:** nvidia-fabricmanager or nvlsm did not start or crashed (often after a driver upgrade); Fabric Manager and driver versions do not match (6); an NVSwitch fault (4 that stays).
- **What to do:** fix the error in the driver pod log; drain the node and restart its driver pod. If the status stays 4, open a hardware case.
- **Related:** none in the inhibit list.

### GpuMissingFromNode

- **Means:** the node has more `nvidia.com/gpu` in capacity than in allocatable for 10 minutes: the device plugin marked a GPU unhealthy or it fell off the bus. Pods cannot use it. Skipped in maintenance and for nodes younger than 30 minutes.
- **Severity:** critical, for 10m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<node>`.
  `oc describe node <node> | grep -E "nvidia.com/gpu"` (capacity vs allocatable); the kernel log for XID 79: `oc debug node/<node> -- chroot /host journalctl -k -b | grep -E 'NVRM|Xid'`; the device plugin pod log on the node.
- **Likely causes:** XID 79 (fallen off the bus), a GPU the device plugin marked unhealthy after an XID, a PCIe or power fault.
- **What to do:** drain the node and reboot it. If the GPU is still missing, open a hardware case.
- **Related:** none in the inhibit list; GpuXidHardware (79) usually fires for the same event.

### GpuMissingFromMetrics

- **Means:** DCGM reports fewer GPUs than the node's `nvidia.com/gpu` capacity for 15 minutes. A GPU that stops answering the driver disappears from the exporter first. Skipped in maintenance and for new nodes; wrong with MIG on.
- **Severity:** warning, for 15m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<node>`.
  `q 'count by (node) (gpu:busy:ratio)'`; `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -L`; the dcgm-exporter log on the node.
- **Likely causes:** a hung GPU or one off the bus; the exporter cannot read one GPU.
- **What to do:** if `nvidia-smi -L` lists every GPU, restart the dcgm-exporter pod on the node. If not, handle it as GpuMissingFromNode (drain, reboot, hardware case).
- **Related:** inhibited by DcgmExporterDown on the same `node`.

### GpuRowRemapFailed

- **Means:** the GPU has no spare memory rows left for a remap (`DCGM_FI_DEV_ROW_REMAP_FAILED` is 1, XID 64). The GPU needs replacing.
- **Severity:** critical, for 5m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d ROW_REMAPPER -i <gpu>` ("Remapping Failure Occurred: Yes").
- **Likely causes:** worn or faulty GPU memory.
- **What to do:** tell the owner (`namespace`, `pod`, `client` labels), drain the node, open an RMA for the GPU. Keep the node cordoned until the GPU is replaced.
- **Related:** none in the inhibit list; GpuRowRemapUncorrectable and GpuXidHardware (64) usually come first.

### GpuRowRemapUncorrectable

- **Means:** the GPU remapped memory rows after an uncorrectable error in the last hour.
- **Severity:** warning, no `for` (fires while the 1h increase is above 0).
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d ROW_REMAPPER -i <gpu>` ("Pending: Yes" means the remap waits for a reset).
- **Likely causes:** a memory cell failure; the job on the GPU may have hit it.
- **What to do:** reset the GPU when convenient (drain the node, `nvidia-smi --gpu-reset -i <gpu>` in the driver pod, or reboot) so the remap applies. Watch for more; a failed remap pages as GpuRowRemapFailed.
- **Related:** none in the inhibit list; leads to GpuRowRemapFailed.

### GpuPcieReplays

- **Means:** the GPU retries more than 0.05 PCIe transfers per second (15-minute rate) for 30 minutes. A bad link also costs speed.
- **Severity:** warning, for 30m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `q 'rate(DCGM_FI_DEV_PCIE_REPLAY_TOTAL{job="dcgm-exporter"}[15m]) > 0'` (one GPU or the whole node?); `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -i <gpu> | grep -i replay`.
- **Likely causes:** a card or riser not seated well, a bad slot or cable.
- **What to do:** at the next maintenance window drain the node, reseat the card or riser, check the slot and cable.
- **Related:** none in the inhibit list; GpuPcieLinkDegraded often has the same cause.

### GpuEccDoubleBit

- **Means:** the GPU counted uncorrectable (double-bit) ECC errors in the last hour. The running job may have read bad data. Needs `DCGM_FI_DEV_ECC_DBE_*_TOTAL` from the dcgm-profiling overlay.
- **Severity:** critical, no `for`.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d ECC -i <gpu>`; the kernel log for XID 48, 94 or 95.
- **Likely causes:** a GPU memory fault.
- **What to do:** tell the owner that the job's results may be wrong. Drain the node, reset the GPU, and open a hardware case if it repeats.
- **Related:** none in the inhibit list; GpuXidHardware (48, 95) and the row remap alerts often fire with it.

### GpuPcieLinkDegraded

- **Means:** the GPU's PCIe link has fewer lanes than the widest link of the same `modelName`, for 30 minutes. It costs host-to-GPU bandwidth. Needs `DCGM_FI_DEV_PCIE_LINK_WIDTH` from the dcgm-profiling overlay.
- **Severity:** warning, for 30m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi --query-gpu=index,pcie.link.width.current,pcie.link.width.max --format=csv`.
- **Likely causes:** a card or riser not seated well, a bad slot.
- **What to do:** reseat the card or riser at the next maintenance window. The alert cannot see a model whose GPUs are all degraded.
- **Related:** none in the inhibit list; see GpuPcieReplays.

### GpuNvlinkErrors

- **Means:** one NVLink counter (CRC errors, replays or link recoveries) grew faster than 0.05 per second for 30 minutes. Each recovery stalls peer-to-peer traffic, so multi-GPU jobs slow down. Needs the NVLink fields of the dcgm-profiling overlay.
- **Severity:** warning, for 30m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi nvlink -s -i <gpu>` and `nvidia-smi nvlink -e -i <gpu>`; the kernel log for XID 144-150.
- **Likely causes:** a marginal NVLink connection or NVSwitch port.
- **What to do:** if it continues, drain the node and open a hardware case.
- **Related:** inhibited by GpuNvlinkRecoveryFailed and GpuXidHardware on the same `UUID`.

### GpuNvlinkRecoveryFailed

- **Means:** the GPU counted failed NVLink recovery events in the last hour, so at least one link is probably down and peer-to-peer traffic runs degraded or fails. Needs the NVLink fields of the dcgm-profiling overlay.
- **Severity:** critical, no `for`.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi nvlink -s -i <gpu>` (links not Active); the kernel log for XID 144-150.
- **Likely causes:** a failed NVLink connection or NVSwitch port.
- **What to do:** drain the node, reset the GPU, and open a hardware case if the link stays down.
- **Related:** inhibits GpuNvlinkErrors on the same `UUID`.

### GpuClockThrottle

- **Means:** the GPU runs at reduced clocks for a fault reason (`reason` label). Critical: `hw_slowdown` or `hw_power_brake`, which point to a power supply, cooling or board fault. Warning: `sw_thermal_slowdown` or `hw_thermal_slowdown`. Running at the power limit (SW power cap) is normal and does not alert. Needs `DCGM_FI_DEV_CLOCKS_EVENT_REASONS` from the dcgm-profiling overlay.
- **Severity:** critical for 5m; warning for 5m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `q 'gpu:clocks_event_fault:info'`; `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d PERFORMANCE -i <gpu>`.
- **Likely causes:** critical: power supply, cooling or board fault. Warning: poor cooling or airflow.
- **What to do:** critical: drain the node and open a hardware case. Warning: check cooling and airflow of the node.
- **Related:** the critical one inhibits GpuTemperature on the same `UUID`; inhibited by GpuXidHardware on the same `UUID`.

### GpuTemperature

- **Means:** the GPU is at or above 90% (critical) or 80% (warning) of the temperature where it slows down.
- **Severity:** critical for 5m; warning for 10m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `q 'gpu:temperature_to_slowdown:ratio'` (one GPU or the whole node?); `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d TEMPERATURE -i <gpu>`.
- **Likely causes:** the whole node hot: room or rack airflow. One GPU hot: its fan, heatsink or a blocked slot.
- **What to do:** critical: check cooling and airflow now. Warning: hot under load is normal; check airflow if it stays.
- **Related:** inhibited by a critical GpuClockThrottle and by GpuXidHardware on the same `UUID`.

## Workload

### GpuXidApplication

- **Means:** a GPU reported an XID that hits only the application using it (13, 31, 43, 45, 94, 109, 137); the pod in the labels is the one affected.
- **Severity:** warning, no `for`.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `q 'gpu:xid_new:code'`; `oc -n <namespace> logs <pod> | grep -i -E "cuda|xid"`.
- **Likely causes:** 13 graphics engine exception, 31 memory page fault, 43 stopped processing, 45 preemptive cleanup, 94 contained ECC error, 109 context switch timeout, 137 NVLink privilege error (an illegal peer-to-peer access). 13, 31 and 43 usually come from the application.
- **What to do:** tell the owner (`client` label). For 94 or 109, reset the GPU when convenient (drain first). For 109, check whether 154 follows; a hardware XID pages as GpuXidHardware.
- **Related:** inhibited by GpuXidHardware on the same `UUID`.

### GpuMemoryUsage

- **Means:** GPU memory in use is at or above 90% (critical) or 80% (warning) for 15 minutes. vLLM and llm-d pods preallocate memory and are skipped; the critical rule also skips workbenches.
- **Severity:** critical for 15m; warning for 15m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `q 'gpu:fb_used:ratio'`; `oc -n <namespace> exec <pod> -- nvidia-smi` (processes and memory).
- **Likely causes:** a batch size or model too large for the GPU; a memory leak in a long-running job. Workbench frameworks such as TensorFlow reserve most memory at start.
- **What to do:** ask the owner to lower the batch size or move to a bigger GPU. A workbench warning alone is not a problem.
- **Related:** inhibited by GpuXidHardware on the same `UUID` and by VllmMetricsMissing on the same `namespace` and `pod`.

### GpuPodRestarting

- **Means:** a container of a pod that requests GPUs restarted 3 or more times in 30 minutes, or restarted in 30 minutes and its last termination reason is OOMKilled.
- **Severity:** warning, for 5m.
- **First checks:** `oc -n <namespace> describe pod <pod>` (last state, reason, limits); `oc -n <namespace> logs <pod> -c <container> --previous`.
- **Likely causes:** the container hit its memory limit (OOMKilled); a vLLM pod with `max_model_len` or `max_num_seqs` too large for the GPU memory; a crash in the application or a GPU error.
- **What to do:** for vLLM pods lower `max_model_len` or `max_num_seqs`, or give the pod a GPU with more memory. Check the memory limit and the previous logs. See GpuMemoryUsage and GpuXidApplication.
- **Related:** none in the inhibit list.

## Serving

### VllmMetricsMissing

- **Means:** a Ready serving pod sends no serving metrics (the scrape fails or the pod is not a scrape target). Its tokens, KV cache and latency, or for the llm-d scheduler its router panels, are not counted and its serving alerts cannot fire.
- **Severity:** warning, for 10m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform?var-serving_ns=<namespace>&var-vllm_pod=<pod>`.
  `q 'up{job=~"vllm|llm-d|llm-d-epp"} == 0'`; `oc -n <namespace> get pod <pod> -o jsonpath='{.metadata.annotations}'` (the `prometheus.io/*` annotations).
- **Likely causes:** missing or wrong `prometheus.io` annotations or metrics port; for llm-d, the HTTPS port 8000 of the engine, or the metrics-reader token for the scheduler.
- **What to do:** fix the annotations or port on the serving runtime, or the token, and check that the target turns up.
- **Related:** inhibits GpuMemoryUsage on the same `namespace` and `pod`.

### VllmSaturated

- **Means:** requests wait for capacity in a vLLM pod for 10 minutes. Users see slow answers.
- **Severity:** critical, for 10m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform?var-serving_ns=<namespace>&var-vllm_pod=<pod>`.
  `q 'pod:vllm_queued:count > 0'`; `oc -n <namespace> get inferenceservice`.
- **Likely causes:** more traffic than the replicas can serve; `max_num_seqs` set lower than the GPU allows.
- **What to do:** add replicas. Raise `max_num_seqs` only when KV cache usage is low and preemptions are 0 ("Model memory use per pod (KV cache)" panel, VllmPreempting); otherwise it makes preemption worse.
- **Related:** none in the inhibit list; VllmTtftSlo usually follows.

### VllmPreempting

- **Means:** a vLLM pod preempted requests in every 5 minutes for 15 minutes. The KV cache is too small for the load, so work is recomputed and answers slow down.
- **Severity:** warning, for 15m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform?var-serving_ns=<namespace>&var-vllm_pod=<pod>`.
  `q 'sum by (namespace, pod, model_name) (rate(vllm:num_preemptions_total[5m]))'`; the "Model memory use per pod (KV cache)" panel.
- **Likely causes:** too many parallel sequences or too long a context for the GPU memory.
- **What to do:** add replicas, lower `max_model_len` or `max_num_seqs`, or give the pod more GPU memory.
- **Related:** none in the inhibit list.

### ServingErrorBudgetBurn

- **Means:** requests of a model end with an engine error (`finished_reason="error"`). Critical: fast burn, at least 6 times the share the success target (`serving:slo:ratio`, 99%) allows. Warning: slow burn, at least 3 times over the last day and 2 hours, with at least 20 requests in the last hour; the monthly budget is gone in about 10 days. The warning is skipped while the critical one fires.
- **Severity:** critical for 2m; warning for 15m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform?var-serving_ns=<namespace>` (Answers: finished, cut short, failed).
  `q 'serving:request_errors:ratio_rate1d'`; `oc -n <namespace> logs <pod> | grep -i -E "cuda|out of memory|error"`.
- **Likely causes:** CUDA errors, out-of-memory, a broken model or runtime version ([operations.md](operations.md#gpu-operator-driver-upgrades): CUDA error 803 after a driver upgrade).
- **What to do:** fix the cause in the engine log; restart a pod stuck in a CUDA error; roll back a recent model or runtime change.
- **Related:** none in the inhibit list.

### VllmTtftSlo

- **Means:** fewer than 95% of the requests of a model got their first token within 2.5 seconds in the last 30 minutes.
- **Severity:** warning, for 15m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform?var-serving_ns=<namespace>`.
  `q 'serving:ttft_good:ratio_rate30m'`; `q 'pod:vllm_queued:count > 0'`.
- **Likely causes:** a request queue (VllmSaturated), long prompts, too few replicas.
- **What to do:** add replicas; if prompts are long, raise the limits with the owner or accept a slower first token.
- **Related:** none in the inhibit list; often follows VllmSaturated.

### VllmInterTokenLatencySlo

- **Means:** fewer than 95% of the tokens of a model came within 0.1 seconds of the previous token in the last 30 minutes.
- **Severity:** warning, for 15m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform?var-serving_ns=<namespace>`.
  `q 'serving:itl_good:ratio_rate30m'`.
- **Likely causes:** the GPU is overloaded by too many parallel requests.
- **What to do:** add replicas or lower max concurrency (`max_num_seqs`).
- **Related:** none in the inhibit list.

### LlmdEppNoReadyEndpoints

- **Means:** the router of an llm-d InferencePool sees no ready model server, so every request to the pool fails.
- **Severity:** critical, for 2m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform?var-llmd_ns=<namespace>`.
  `oc -n <namespace> get inferencepool <name> -o yaml` (the selector); `oc -n <namespace> get pods -l <selector>`.
- **Likely causes:** the engine pods are not Ready (crash, loading, no GPU) or do not match the pool selector.
- **What to do:** get the engine pods Ready, or fix the selector.
- **Related:** none in the inhibit list.

### LlmdEppErrors

- **Means:** more than 5% of the requests to the llm-d router failed with a server-side error code in the last 10 minutes (client errors are not counted; needs more than 0.1 requests per second).
- **Severity:** warning, for 10m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform?var-llmd_ns=<namespace>` (error codes in the "Router traffic and rejections" panel).
  `q 'llmd:epp_errors:ratio_rate10m'`; the router (EPP) and engine logs: `oc -n <namespace> logs <pod>`.
- **Likely causes:** engine pods failing or overloaded, too few ready endpoints.
- **What to do:** fix the failing engine pods, add replicas if they are overloaded.
- **Related:** none in the inhibit list; LlmdEppNoReadyEndpoints when every request fails.

### LlmUserSpamming

- **Means:** one LiteLLM key has sent more than 10 times its daily average, and over 1 request per second, for 10 minutes (thresholds: [operations.md](operations.md#thresholds-to-tune)). A key first used today alerts once it passes the floor.
- **Severity:** warning, for 10m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`, row "Gateway (LiteLLM)": the key's requests, refusals and spend.
  `q 'topk(5, gateway_key:requests:rate5m)'`; ask the key's owner (team and user labels) what runs.
- **Likely causes:** a script or agent in a retry loop, a new batch job, a leaked key.
- **What to do:** if unplanned, block or rotate the key in LiteLLM, or give it an rpm/tpm limit; if planned, tell the owner to spread the load and leave it.
- **Related:** LlmUserRateLimited when a limit already stops it; VllmSaturated when the backend fills up.

### LlmUserRateLimited

- **Means:** LiteLLM refused (429) more than 20% of one key's requests for 15 minutes.
- **Severity:** warning, for 15m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`, row "Gateway (LiteLLM)", column "Refused (429)".
  `q 'gateway_key:rate_limited:ratio_rate5m > 0.2'`; the key's rpm/tpm limits in the LiteLLM admin UI.
- **Likely causes:** the key is spamming and its limit works; the limit is too low for real work.
- **What to do:** spam: nothing on the platform side, tell the owner. Real work: raise the key's or team's limit.
- **Related:** LlmUserSpamming.

### LlmBudgetNearlyExhausted

- **Means:** a LiteLLM team or key has less than 10% of its `max_budget` left. At 0 LiteLLM refuses its requests until the budget resets.
- **Severity:** warning, for 15m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`, column "Spend (1h)" of the team's keys.
  `q 'litellm_remaining_team_budget_metric'`, `q 'litellm_remaining_api_key_budget_metric'`; the budget and its reset date in the LiteLLM admin UI.
- **Likely causes:** normal use near the end of the period, a spamming key, a budget set too low.
- **What to do:** tell the owner; raise the budget if the use is planned, stop the key if not.
- **Related:** LlmUserSpamming.

### LiteLLMDeploymentFailing

- **Means:** LiteLLM got more than 0.05 failures per second from one backend deployment (5xx, timeouts, backend 429; client mistakes like 400 not counted) for 10 minutes. Requests are retried, cooled down, or moved to a fallback model.
- **Severity:** warning, for 10m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`, panel "Gateway backend failures and fallbacks".
  `q 'sum by (api_base, exception_status) (rate(litellm_deployment_failure_responses_total[10m]))'`; the model pods behind `api_base`.
- **Likely causes:** model pods down, crashing or overloaded; wrong `api_base` in the LiteLLM model list.
- **What to do:** fix the model pods (see VllmSaturated, ServingErrorBudgetBurn), or the LiteLLM model entry.
- **Related:** ServingErrorBudgetBurn, LlmdEppNoReadyEndpoints, VllmSaturated.

### LlamaStackNotReady

- **Means:** a LlamaStackDistribution has had a phase other than Ready (Pending, Initializing, Failed, Terminating, or no status) for 15 minutes.
- **Severity:** warning, for 15m.
- **First checks:** `oc -n <namespace> get llamastackdistribution <name> -o yaml` (status.conditions and provider health in status.distributionConfig); `oc -n <namespace> get pods` and the server pod logs. Serving dashboard row "Llama Stack and Guardrails".
- **Likely causes:** the model endpoint the distribution points at is down (see the vLLM alerts), a missing secret or ConfigMap, image pull failure, a distribution config error.
- **What to do:** fix what the condition message names; if the backing model is down, fix that first.
- **Related:** none in the inhibit list. Llama Stack exports no Prometheus metrics, so only the phase is watched.

### GuardrailsOrchestratorNotReady

- **Means:** a GuardrailsOrchestrator has had a phase other than Ready (or no status) for 15 minutes.
- **Severity:** warning, for 15m.
- **First checks:** `oc -n <namespace> get guardrailsorchestrator <name> -o yaml` (status.conditions); the orchestrator and detector pods and logs. Serving dashboard row "Llama Stack and Guardrails".
- **Likely causes:** the orchestrator ConfigMap names a generator or detector service that is not running (detectors are models: check their InferenceService or vLLM pods), TLS secret missing, image pull failure.
- **What to do:** fix the condition message's cause; bring the detector or generator model back.
- **Related:** none in the inhibit list. The orchestrator exports no Prometheus metrics, so detector errors and blocked requests are not watched.

### InferenceServiceNotReady

- **Means:** a KServe InferenceService or llm-d LLMInferenceService that is not stopped has had `Ready=False` for 15 minutes; its users get errors or no endpoint.
- **Severity:** warning, for 15m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform` (row "OpenShift AI and MaaS", table "OpenShift AI parts not ready").
  `oc -n <namespace> get inferenceservice <name> -o yaml` (or `llminferenceservice`): the False conditions and their messages; `oc -n <namespace> get pods`.
- **Likely causes:** the model pod cannot start (no free GPU, image pull, storage initializer cannot reach the model), it crashes loading the model, or the route/gateway is not ready.
- **What to do:** fix what the condition message names. To park a model on purpose, stop it (annotation `serving.kserve.io/stop=true`): stopped models do not alert.
- **Related:** VllmMetricsMissing for the same pods; GpuPodUnschedulable when no GPU is free.

### MaasRateLimited

- **Means:** Limitador refused (HTTP 429) more than 20% of the MaaS requests it checked in one Limitador namespace for 15 minutes.
- **Severity:** warning, for 15m.
- **First checks:** serving dashboard, row "OpenShift AI and MaaS" ("MaaS requests, rate-limited, errors" and "Top MaaS users and subscriptions").
  `q 'maas_limit:limited:ratio_rate5m'`; `oc get tokenratelimitpolicy,ratelimitpolicy -A`; the subscriptions in the OpenShift AI dashboard.
- **Likely causes:** a subscription's token or request limit is too small for its users; one client or agent loops and burns the quota.
- **What to do:** find the subscription in the top users table; raise its limit or move the users to a larger subscription, or stop the looping client.
- **Related:** none in the inhibit list. Refusals have no user label (Limitador `limited_calls`), so the table shows who used the tokens, not who was refused.

### MaasGatewayErrors

- **Means:** more than 5% of the MaaS gateway's answers for one backend service were 5xx over 10 minutes (needs more than 0.1 requests per second).
- **Severity:** warning, for 10m.
- **First checks:** serving dashboard, row "OpenShift AI and MaaS"; the vLLM panels for the same model.
  `q 'maas_gateway:errors:ratio_rate5m'`; `oc -n openshift-ingress logs -l gateway.networking.k8s.io/gateway-name=maas-default-gateway`.
- **Likely causes:** the model server behind the route fails or is not ready (503 no healthy upstream), it times out, or Authorino/Limitador fail closed.
- **What to do:** if the model is not ready, see InferenceServiceNotReady; if vLLM reports errors, see ServingErrorBudgetBurn; if Limitador or Authorino are down, see MaasPolicyEnforcerDown.
- **Related:** InferenceServiceNotReady and MaasPolicyEnforcerDown often explain it.

### MaasPolicyEnforcerDown

- **Means:** Limitador (rate limits, token counting) or Authorino (API key and token checks) has no healthy target for 5 minutes while MaaS is configured. MaaS requests fail or go unlimited, and token usage is not counted.
- **Severity:** critical, for 5m.
- **First checks:** `q 'up{job=~"maas-limitador|maas-authorino"}'`; `oc -n kuadrant-system get pods,svc` (or `rh-connectivity-link`); `oc get dsc -o jsonpath='{.items[0].status.conditions}'` (ModelsAsAServiceReady).
- **Likely causes:** the pods crash or are not scheduled; Limitador lost its storage (Redis); the Kuadrant namespace PARAM in `manifests/base/config/prometheus-raw.yml` is wrong; a NetworkPolicy in that namespace blocks Prometheus A.
- **What to do:** get the pods running (`oc -n <ns> describe pod`, `oc -n <ns> logs`). If they are fine, fix the PARAM or allow ingress from the `ai-infra-monitoring` namespace to port 8080, and apply again.
- **Related:** MaasGatewayErrors usually follows.

## Scheduling

### KueueClientBlocked

- **Means:** a ClusterQueue has reserved at least 90% of its GPU ceiling (quota plus allowed borrowing) and has workloads waiting for more than 2 hours. This is the quota working as designed, but the team cannot start new GPU jobs.
- **Severity:** warning, for 2h.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients?var-client=<client>`.
  `oc get clusterqueue <cluster_queue> -o yaml` (`status.flavorsReservation`, `status.pendingWorkloads`); `q 'cluster_queue:kueue_gpu_ceiling_reserved:ratio'`.
- **Likely causes:** the team needs more GPUs than its quota, or admitted jobs sit idle.
- **What to do:** raise the quota or the borrowing limit, lend through a cohort, or ask the team to finish idle jobs.
- **Related:** none in the inhibit list; replaces KueueQuotaUsage (the rule skips it) once a workload waits.

### KueueAdmissionWaitHigh

- **Means:** the slowest tenth of the workloads admitted by a ClusterQueue waited 30 minutes or more in the last 2 hours. The quota or the cohort has no free GPUs for them.
- **Severity:** warning, for 30m.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients?var-client=<client>`.
  `q 'cluster_queue:kueue_admission_wait_seconds:p90'`; `oc get workloads -n <namespace>` (pending workloads).
- **Likely causes:** quota too small for the demand; idle admitted workloads hold it.
- **What to do:** raise the quota or the borrowing limit, or reclaim idle GPUs.
- **Related:** none in the inhibit list.

### KueueWorkloadsEvicted

- **Means:** a ClusterQueue had more than 2 workloads evicted in the last hour for one `reason` (Deactivated is not counted). Preempted means higher-priority work or the owner of lent quota took the GPUs; jobs restart and lose progress without checkpoints.
- **Severity:** info, no `for`.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients?var-client=<client>`.
  `oc get workloads -n <namespace>`; `oc -n <namespace> describe workload <workload>` (eviction events).
- **Likely causes:** preemption by priority, quota reclaimed by the lender in a cohort, pods that failed to start in time.
- **What to do:** check priorities and cohort lending; ask the team to checkpoint long jobs.
- **Related:** none in the inhibit list.

### KueueQuotaUsage

- **Means:** a ClusterQueue has reserved at least 80% of its GPU ceiling. Nothing waits yet; when a workload has to wait, KueueClientBlocked fires instead.
- **Severity:** warning, for 1h.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients?var-client=<client>`.
  `q 'cluster_queue:kueue_gpu_ceiling_reserved:ratio'`.
- **Likely causes:** the team is growing into its quota.
- **What to do:** talk to the team about the quota.
- **Related:** inhibited by KueueQuotaIdle on the same `client`.

### KueueReservedNotAllocated

- **Means:** Kueue admitted a pod, but it has been unschedulable for 15 minutes while pods that Kueue does not manage hold GPUs. Kueue counts quota, not physical GPUs.
- **Severity:** warning, for 15m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet`, table "Who is using which GPU" (pods without the `kueue.x-k8s.io/cluster-queue-name` label).
  `oc -n <namespace> describe pod <pod>` (scheduling events).
- **Likely causes:** GPU pods created outside Kueue; quota larger than the GPUs Kueue really controls.
- **What to do:** move those pods under Kueue, or lower the quota to the GPUs Kueue controls.
- **Related:** inhibited by KubeStateMetricsDown.

### GpuPodUnschedulable

- **Means:** a pod that requests GPUs has been Unschedulable for 15 minutes. Pods managed by Kueue are left to KueueReservedNotAllocated. Pods that Kueue still gates (SchedulingGated) are not Unschedulable and do not fire.
- **Severity:** warning, for 15m.
- **First checks:** `oc -n <namespace> describe pod <pod>` (scheduling events); GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet`.
- **Likely causes:** no free GPU of the requested kind; GPU fragmentation across nodes; node selector or taint without a matching node.
- **What to do:** free a GPU, lower the GPU request, or fix the node selector, toleration or taint.
- **Related:** none in the inhibit list.

## Accounting

### ClientGpuIdle

- **Means:** a client kept its allocated GPUs less than 5% busy for 2 hours. With `degraded="true"` the number is approximate: some GPUs have no profiling metrics and busy uses GPU_UTIL, which overstates use.
- **Severity:** warning, for 2h.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients?var-client=<client>`.
  `q 'gpu:owner:info{client="<client>"}'` (which pods hold the GPUs).
- **Likely causes:** an idle notebook or workbench, a finished job that was not deleted, an InferenceService without traffic.
- **What to do:** ask the team to stop idle workbenches and jobs, or scale idle models down.
- **Related:** inhibited by KueueQuotaIdle on the same `client` and by KubeStateMetricsDown. GpuFleetFullButIdle does not inhibit it.

### GpuSharedByMultiplePods

- **Means:** more than one pod is reported on one GPU. The design assumes one GPU per pod; usage of this GPU is split evenly between the pods and its attribution is not valid.
- **Severity:** warning, for 5m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<hostname>&var-gpu=<UUID>`.
  `q 'gpu:allocated:share < 1'`.
- **Likely causes:** GPU sharing (time-slicing) configured in the device plugin for this node.
- **What to do:** turn sharing off for the node, or accept that this GPU's usage is split evenly.
- **Related:** none in the inhibit list; see GpuResourceNotCounted.

### GpuResourceNotCounted

- **Means:** a node offers MIG slices or renamed shared GPUs, or DCGM reports MIG instances. The accounting counts only whole GPUs requested as `nvidia.com/gpu`, so those pods are not counted or attributed.
- **Severity:** warning, for 15m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<node>`.
  `oc describe node <node> | grep nvidia.com/`.
- **Likely causes:** MIG or GPU sharing enabled on the node (GPU Operator config).
- **What to do:** give the node whole GPUs, or extend the rules before trusting its numbers.
- **Related:** none in the inhibit list.

### NamespaceWithoutOwner

- **Means:** a namespace uses GPUs but has neither a `client` label nor an `openshift.io/requester` annotation, so its usage is reported as `unattributed`.
- **Severity:** info, for 30m.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients?var-client=unattributed`.
  `tools/attribute-namespaces.sh` (dry run, lists namespaces by source).
- **Likely causes:** a namespace created by a service account or by hand without the label.
- **What to do:** `oc label namespace <namespace> client=<client-name>`, or `tools/attribute-namespaces.sh --apply` for namespaces that have the requester annotation.
- **Related:** inhibited by KubeStateMetricsDown.

### FinalizedHourMissing

- **Means:** Prometheus A wrote no `client:gpu_hour_heartbeat_v1:1h` sample in the last 65 minutes (there was one in the last 3 hours), so the last hour has no finalized numbers.
- **Severity:** warning, no `for`.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients`.
  `q 'count_over_time(client:gpu_hour_heartbeat_v1:1h[3h])'`; PrometheusRuleFailures for group `gpu-hourly-v1`.
- **Likely causes:** a failed or missed evaluation of `gpu-hourly-v1` at minute 0; Prometheus A restarting at that moment.
- **What to do:** treat that hour as incomplete; fix the rule evaluation (Prometheus log, CPU limits).
- **Related:** inhibited by RemoteWriteToAggFailing.

### GpuFleetFullButIdle

- **Means:** the GPUs of a model are allocated at or above 90%, but the allocated GPUs are mostly idle (busy below `capacity:busy_low:ratio`) for 2 hours. With `degraded="true"` busy is approximate.
- **Severity:** warning, for 2h.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-model=<modelName>`.
  `q 'model:gpu_allocated_busy:ratio'`; the idle clients on the clients dashboard.
- **Likely causes:** clients hold GPUs they do not use.
- **What to do:** reclaim idle GPUs (ClientGpuIdle names whom to ask) before buying more.
- **Related:** inhibits GpuModelCapacity on the same `modelName`. It does not inhibit ClientGpuIdle (no `client` label).

### KueueQuotaIdle

- **Means:** a client has reserved at least 90% of its Kueue GPU quota, but most reserved GPUs are not busy (this includes admitted workloads with no running pod), for 2 hours.
- **Severity:** warning, for 2h.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients?var-client=<client>`.
  `q 'client:kueue_gpu_reserved_not_busy:sum'`; `oc get workloads -n <namespace>`.
- **Likely causes:** idle admitted jobs or workbenches; admitted workloads whose pods do not run.
- **What to do:** ask the team to finish idle jobs before raising the quota.
- **Related:** inhibits KueueQuotaUsage and ClientGpuIdle on the same `client`.

### FinalizedHourMissingInAgg

- **Means:** Prometheus B has no `client:gpu_hour_heartbeat_v1:1h` (or `_v2:1h`) sample in the last 65 minutes, so the finalized numbers of that hour did not reach the long-term store.
- **Severity:** warning, for 15m (evaluated on Prometheus B).
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients`.
  `qb 'count_over_time(client:gpu_hour_heartbeat_v1:1h[3h])'` and the same with `q` on A.
- **Likely causes:** remote write from A to B failed; A did not write the hour (FinalizedHourMissing).
- **What to do:** if FinalizedHourMissing does not fire, A has the hour: re-sync it to B ([operations.md](operations.md#re-sync-prometheus-b-from-a)) before A's retention drops it.
- **Related:** inhibited by RemoteWriteToAggFailing.

### WorkbenchGpuIdle

- **Means:** a workbench (notebook) kept the GPUs it holds less than 5% busy for 2 hours; nobody else can use them.
- **Severity:** warning, for 2h.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients?var-client=<client>` ("Which GPUs each team holds", Workload = workbench).
  `oc -n <namespace> get notebook <workbench>`.
- **Likely causes:** a workbench left running after the work ended; idle culling (OpenShift AI dashboard, cluster settings) is off or longer than 2 hours.
- **What to do:** ask the owner to stop the workbench (OpenShift AI dashboard, or `oc -n <namespace> annotate notebook <workbench> kubeflow-resource-stopped=$(date -u +%FT%TZ)`); enable idle culling.
- **Related:** inhibits ClientGpuIdle (workload_type workbench) of the same client; inhibited by KubeStateMetricsDown.

## Platform

### GpuModelCapacity

- **Means:** at or above 90% (critical) or 80% (warning) of the GPUs of a model are allocated. At critical, new GPU pods of this model stay Pending; the critical description also shows how busy the allocated GPUs are.
- **Severity:** critical for 30m; warning for 30m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-model=<modelName>` (Capacity forecast row).
  `q 'model:gpu_allocated:ratio'`; `q 'model:gpu_allocated_busy:ratio'`.
- **Likely causes:** real demand growth; idle GPUs held by clients.
- **What to do:** if busy is low, reclaim idle GPUs first; otherwise plan more nodes of this model.
- **Related:** inhibited by GpuFleetFullButIdle on the same `modelName`.

### GpuDriverUpgradeStuck

- **Means:** two rules. The GPU Operator reports `upgrade-failed` on a node, or the node has been in one in-progress upgrade state (`upgrade_state` label) for more than an hour. Its GPUs stay unusable; its maintenance alerts are silenced for the first 2 hours only.
- **Severity:** critical for 5m (failed); critical for 1h (stuck).
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<node>`.
  `oc get node <node> -L nvidia.com/gpu-driver-upgrade-state`; `oc -n nvidia-gpu-operator logs <driver pod>`; `oc get pods -A -o wide --field-selector spec.nodeName=<node>` (pods that block the drain).
- **Likely causes:** failed: the new driver does not build or load. Stuck: a pod the drain cannot evict, such as a KServe pod with `emptyDir` ([operations.md](operations.md#gpu-operator-driver-upgrades)) or a PodDisruptionBudget.
- **What to do:** fix the driver pod error, or set `deleteEmptyDir` / move the blocking pod so the drain finishes.
- **Related:** none in the inhibit list; GpuNodeMaintenanceLong after 12 hours.

### GpuNodeMaintenanceLong

- **Means:** a GPU node has been cordoned or in a GPU driver upgrade for more than 12 hours, so its GPUs take no new work. Its maintenance alerts are no longer silenced.
- **Severity:** warning, for 12h.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<node>`.
  `oc get node <node> -L nvidia.com/gpu-driver-upgrade-state` (SchedulingDisabled, upgrade state).
- **Likely causes:** a repair that was finished but not uncordoned; a stuck upgrade.
- **What to do:** uncordon the node if the work is done (`oc adm uncordon <node>`), or finish the repair.
- **Related:** none in the inhibit list.

### RhoaiComponentNotReady

- **Means:** a component the DataScienceCluster manages (KServe, Workbenches, Ray, Trainer, ModelRegistry, TrustyAI, AIPipelines, ModelsAsAService, ...) has had its `<Component>Ready` condition False for 15 minutes. Removed components never alert.
- **Severity:** warning, for 15m.
- **First checks:** serving dashboard, row "OpenShift AI and MaaS" (the reason column). `oc get dsc -o yaml` (the condition message);
  `oc -n redhat-ods-operator logs deploy/rhods-operator`; `oc -n redhat-ods-applications get pods`.
- **Likely causes:** a missing dependency operator (for example Red Hat Connectivity Link for MaaS and llm-d, Kueue), a component pod that crashes, an upgrade in progress.
- **What to do:** install or fix what the condition message names, or set the component to Removed if it is not used.
- **Related:** InferenceServiceNotReady when the KServe component is the cause.

## Monitoring

### DcgmExporterDown

- **Means:** a DCGM exporter target is down (outside maintenance), or no GPU metrics arrive at all. GPU usage is not being counted.
- **Severity:** warning, for 10m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<node>`.
  `q 'up{job=~".*dcgm.*"} == 0'`; `oc -n nvidia-gpu-operator get pods -l app=nvidia-dcgm-exporter -o wide` and its log.
- **Likely causes:** the exporter pod crashed or is not scheduled; the dcgm-exporter scrape job in `prometheus-raw.yml` points at the wrong namespace.
- **What to do:** fix or restart the exporter pod; fix the scrape job and apply again.
- **Related:** inhibits GpuNodeWithoutMetrics and GpuMissingFromMetrics on the same `node`.

### GpuNodeWithoutMetrics

- **Means:** running pods request GPUs on a node that has no DCGM metrics, so their usage is not counted and the owners' hours are marked incomplete.
- **Severity:** warning, for 10m.
- **First checks:** GPU fleet dashboard, `/d/gpu-fleet/gpu-fleet?var-node=<node>`.
  `q 'pod:gpu_uncounted:count > 0'`; `oc -n nvidia-gpu-operator get pods -o wide --field-selector spec.nodeName=<node>`.
- **Likely causes:** no dcgm-exporter pod on that node, or one that is not scraped.
- **What to do:** get the exporter running and scraped on that node.
- **Related:** inhibited by DcgmExporterDown on the same `node` and by KubeStateMetricsDown.

### PrometheusStorage

- **Means:** a Prometheus has used at or above 90% (critical) or 80% (warning) of its PVC. When it is full, Prometheus stops writing. prometheus-agg holds the finalized billing data (6 months).
- **Severity:** critical for 15m; warning for 30m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`.
  `q 'prometheus:storage_used:ratio'`; `oc -n ai-infra-monitoring exec prometheus-agg-0 -- df -h /prometheus` (or `prometheus-raw-0`).
- **Likely causes:** more series than sized for (new nodes, new serving pods); retention longer than the disk.
- **What to do:** grow the PVC (`oc -n ai-infra-monitoring edit pvc data-prometheus-raw-0` or `data-prometheus-agg-0`; the claim is not changed by `params.env` after the first install, so set STORAGE_RAW / STORAGE_AGG to match) or shorten retention.
- **Related:** none in the inhibit list.

### KubeStateMetricsDown

- **Means:** kube-state-metrics is down. No GPU usage is counted at all (attribution needs each pod's GPU request and its namespace owner), and the hours it lasts are finalized as incomplete.
- **Severity:** critical, for 5m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`.
  `oc -n ai-infra-monitoring get pods | grep kube-state-metrics`; `oc -n ai-infra-monitoring logs deploy/kube-state-metrics`.
- **Likely causes:** the pod crashed (out of memory, RBAC errors after a change).
- **What to do:** `oc -n ai-infra-monitoring rollout restart deploy/kube-state-metrics` and fix the error in its log.
- **Related:** inhibits NamespaceWithoutOwner, ClientGpuIdle, GpuNodeWithoutMetrics and KueueReservedNotAllocated.

### RemoteWriteToAggFailing

- **Means:** remote write from prometheus-raw to prometheus-agg is failing, retrying, dropping samples or stuck, or prometheus-agg is down. Finalized hourly billing samples are lost once prometheus-raw drops them.
- **Severity:** critical, for 15m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`.
  `oc -n ai-infra-monitoring get pod prometheus-agg-0`; `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i remote`.
- **Likely causes:** prometheus-agg down or its disk full (PrometheusStorage); a network policy or service change between the two.
- **What to do:** bring prometheus-agg back. Afterwards, if FinalizedHourMissingInAgg fires, re-sync the missing hours ([operations.md](operations.md#re-sync-prometheus-b-from-a)).
- **Related:** inhibits FinalizedHourMissing and FinalizedHourMissingInAgg.

### PrometheusRuleFailures

- **Means:** a rule group failed or missed evaluations in the last 10 minutes. Its series and alerts have gaps; a gap at minute 0 of `gpu-hourly-v1` loses a finalized hour.
- **Severity:** critical, no `for`.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`.
  `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i rule` (or `prometheus-agg-0`); `oc adm top pod -n ai-infra-monitoring`.
- **Likely causes:** a rule error (bad query, many-to-many match); CPU limits too low, so evaluations are missed.
- **What to do:** fix the rule (`make check` runs `promtool check rules` and the rule tests) or raise the CPU limit.
- **Related:** none in the inhibit list; FinalizedHourMissing if minute 0 was missed.

### KueueMetricsMissing

- **Means:** LocalQueues exist but the `kueue` scrape job has no healthy target, so quota alerts and the Quota vs use panels are blind.
- **Severity:** warning, for 15m.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients`.
  `q 'up{job="kueue"}'`; the Kueue namespace PARAM in `manifests/base/config/prometheus-raw.yml`.
- **Likely causes:** wrong Kueue namespace PARAM; the Kueue metrics service is missing or renamed.
- **What to do:** fix the PARAM or the service and apply again.
- **Related:** none in the inhibit list.

### LiteLLMDown

- **Means:** Prometheus found a LiteLLM pod but cannot read its `/metrics`, so the gateway alerts and panels are blind. No LiteLLM pod means no target and no alert.
- **Severity:** warning, for 5m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform` ("What exactly is down" in Platform health).
  `q 'up{job="litellm"}'`; the scrape error on the Prometheus A targets page; `oc -n ai-infra-monitoring get secret litellm-metrics-token`.
- **Likely causes:** the Secret is missing or holds a wrong or expired key (401); the `prometheus` callback is off (404); over 20000 series (sample limit).
- **What to do:** create or fix the Secret ([operations.md](operations.md#litellm-gateway)), enable the callback, or exclude labels.
- **Related:** none in the inhibit list.

### PrometheusBadConfig

- **Means:** the last configuration or rule reload failed, so Prometheus keeps running the old rules and config.
- **Severity:** critical, for 10m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`.
  `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i -E "reload|error"`; `oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool check config /etc/prometheus/config/prometheus.yml` (or `prometheus-agg-0`).
- **Likely causes:** a config or rule ConfigMap edited by hand with an error.
- **What to do:** fix the ConfigMap (run `make check` on the source) and apply again.
- **Related:** none in the inhibit list.

### PrometheusNotificationsFailing

- **Means:** Prometheus gets send errors from Alertmanager or drops alerts, so some alerts never reach anyone. This alert may not arrive either; the watchdog is the backstop.
- **Severity:** critical, for 10m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`.
  `oc -n ai-infra-monitoring exec prometheus-raw-0 -- wget -qO- localhost:9090/api/v1/alertmanagers` (and `prometheus-agg-0`); the Prometheus log.
- **Likely causes:** Alertmanager down; wrong address, TLS or token in the `alerting` block.
- **What to do:** fix Alertmanager or the `alerting` block (identical in both configs, [install.md](install.md#alertmanager)) and apply again.
- **Related:** none in the inhibit list.

### PrometheusNotIngesting

- **Means:** a Prometheus appended no samples for 10 minutes. No usage is recorded meanwhile and the hour is finalized as incomplete.
- **Severity:** critical, for 10m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`.
  `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i -E "scrape|storage|error"`; `oc -n ai-infra-monitoring exec prometheus-raw-0 -- df -h /prometheus`.
- **Likely causes:** full or read-only disk, a corrupt WAL, every scrape failing.
- **What to do:** fix the storage error (PrometheusStorage if the disk is full) or the scrape targets.
- **Related:** none in the inhibit list.

### PrometheusAggBackupStale

- **Means:** CronJob `prometheus-agg-backup` has not made a snapshot of `data-prometheus-agg-0` for more than 26 hours, so the 180-day billing record has no fresh copy.
- **Severity:** warning, for 10m.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`.
  `oc -n ai-infra-monitoring get jobs`; `oc -n ai-infra-monitoring logs job/<latest prometheus-agg-backup job>`; `oc -n ai-infra-monitoring get volumesnapshot -l app.kubernetes.io/managed-by=prometheus-agg-backup`.
- **Likely causes:** no or wrong VolumeSnapshotClass, snapshot quota, CSI driver errors.
- **What to do:** fix the cause, then run one now: `oc -n ai-infra-monitoring create job --from=cronjob/prometheus-agg-backup prometheus-agg-backup-manual` ([operations.md](operations.md#back-up-and-restore-prometheus-b)).
- **Related:** none in the inhibit list.

### AiInfraWatchdog

- **Means:** always firing heartbeat of Prometheus A. The problem is when the receiver stops getting it: Prometheus A or its path to Alertmanager is down and no other alert can arrive.
- **Severity:** none, no `for`.
- **First checks:** serving dashboard, `/d/serving-platform/serving-platform`.
  `oc -n ai-infra-monitoring get pod prometheus-raw-0`; `oc -n ai-infra-monitoring exec prometheus-raw-0 -- wget -qO- localhost:9090/api/v1/alertmanagers`.
- **Likely causes:** prometheus-raw down; Alertmanager down or unreachable.
- **What to do:** route it to a dead man's switch receiver; when the heartbeat stops, bring back Prometheus A or its Alertmanager path.
- **Related:** never inhibit it.

### AiInfraWatchdogAgg

- **Means:** always firing heartbeat of Prometheus B. When the receiver stops getting it, Prometheus B or its path to Alertmanager is down and FinalizedHourMissingInAgg cannot arrive.
- **Severity:** none, no `for`.
- **First checks:** clients dashboard, `/d/gpu-clients/gpu-clients`.
  `oc -n ai-infra-monitoring get pod prometheus-agg-0`; `oc -n ai-infra-monitoring exec prometheus-agg-0 -- wget -qO- localhost:9090/api/v1/alertmanagers`.
- **Likely causes:** prometheus-agg down; Alertmanager down or unreachable.
- **What to do:** route it to a dead man's switch receiver, checked apart from AiInfraWatchdog; when it stops, bring back Prometheus B or its Alertmanager path.
- **Related:** never inhibit it.

# Alert runbooks

One section per alert name, grouped by layer (a warning and a critical rule with the same name share a section).
Each alert links here through `runbook_url`. `make check` fails if a section is missing.

Each section: what it means, what to check, how to fix. The alert's own `dashboard` annotation links the panel that
explains it. Which alerts suppress which: [inhibit rules](promql-guide.md#alertmanager-inhibit-rules-recommended).

```bash
q()  { oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool query instant http://localhost:9090 "$1"; }   # Prometheus A
qb() { oc -n ai-infra-monitoring exec prometheus-agg-0 -- promtool query instant http://localhost:9090 "$1"; }  # Prometheus B
```

- `<driver pod>` is the GPU Operator driver pod on the node, in `nvidia-gpu-operator`:
  `oc -n nvidia-gpu-operator get pods -o wide --field-selector spec.nodeName=<node>`.
- `q` is the [day-one](operations.md#day-one-checklist) helper.

**Air-gapped (install.sh path; the Helm chart keeps the GitHub links).** To point the links at an internal mirror, rewrite the URL prefix in the rules, their tests and the
linter (GNU sed; on macOS `sed -i ''`), then [apply again](install.md#upgrade-and-re-apply):

```bash
sed -i 's|https://github.com/liranmoyal/ai-infra-dashboard/blob/main/docs/runbooks.md|https://git.example.internal/ai-infra-dashboard/docs/runbooks.md|' rules/*.rules.yaml rules/agg/*.rules.yaml rules/tests/*.test.yaml tools/check-alerts.py
```

## Contents

- [Hardware](#hardware): [GpuXidHardware](#gpuxidhardware), [GpuFabricManagerDown](#gpufabricmanagerdown), [GpuMissingFromNode](#gpumissingfromnode), [GpuMissingFromMetrics](#gpumissingfrommetrics), [GpuRowRemapFailed](#gpurowremapfailed), [GpuRowRemapUncorrectable](#gpurowremapuncorrectable), [GpuPcieReplays](#gpupciereplays), [GpuEccDoubleBit](#gpueccdoublebit), [GpuPcieLinkDegraded](#gpupcielinkdegraded), [GpuNvlinkErrors](#gpunvlinkerrors), [GpuNvlinkRecoveryFailed](#gpunvlinkrecoveryfailed), [GpuClockThrottle](#gpuclockthrottle), [GpuTemperature](#gputemperature)
- [Workload](#workload): [GpuXidApplication](#gpuxidapplication), [GpuMemoryUsage](#gpumemoryusage), [GpuPodRestarting](#gpupodrestarting)
- [Serving](#serving): [VllmMetricsMissing](#vllmmetricsmissing), [VllmSaturated](#vllmsaturated), [VllmPreempting](#vllmpreempting), [ServingErrorBudgetBurn](#servingerrorbudgetburn), [VllmTtftSlo](#vllmttftslo), [VllmInterTokenLatencySlo](#vllmintertokenlatencyslo), [LlmdEppNoReadyEndpoints](#llmdeppnoreadyendpoints), [LlmdEppErrors](#llmdepperrors), [LlmUserSpamming](#llmuserspamming), [LlmUserRateLimited](#llmuserratelimited), [LlmBudgetNearlyExhausted](#llmbudgetnearlyexhausted), [LiteLLMDeploymentFailing](#litellmdeploymentfailing), [LlamaStackNotReady](#llamastacknotready), [GuardrailsOrchestratorNotReady](#guardrailsorchestratornotready), [InferenceServiceNotReady](#inferenceservicenotready), [MaasRateLimited](#maasratelimited), [MaasGatewayErrors](#maasgatewayerrors), [MaasPolicyEnforcerDown](#maaspolicyenforcerdown)
- [Scheduling](#scheduling): [KueueClientBlocked](#kueueclientblocked), [KueueAdmissionWaitHigh](#kueueadmissionwaithigh), [KueueWorkloadsEvicted](#kueueworkloadsevicted), [KueueQuotaUsage](#kueuequotausage), [KueueReservedNotAllocated](#kueuereservednotallocated), [GpuPodUnschedulable](#gpupodunschedulable)
- [Accounting](#accounting): [ClientGpuIdle](#clientgpuidle), [GpuSharedByMultiplePods](#gpusharedbymultiplepods), [GpuResourceNotCounted](#gpuresourcenotcounted), [NamespaceWithoutOwner](#namespacewithoutowner), [FinalizedHourMissing](#finalizedhourmissing), [GpuFleetFullButIdle](#gpufleetfullbutidle), [KueueQuotaIdle](#kueuequotaidle), [FinalizedHourMissingInAgg](#finalizedhourmissinginagg), [WorkbenchGpuIdle](#workbenchgpuidle)
- [Platform](#platform): [GpuModelCapacity](#gpumodelcapacity), [GpuDriverUpgradeStuck](#gpudriverupgradestuck), [GpuNodeMaintenanceLong](#gpunodemaintenancelong), [RhoaiComponentNotReady](#rhoaicomponentnotready)
- [Monitoring](#monitoring): [DcgmExporterDown](#dcgmexporterdown), [GpuNodeWithoutMetrics](#gpunodewithoutmetrics), [PrometheusStorage](#prometheusstorage), [KubeStateMetricsDown](#kubestatemetricsdown), [RemoteWriteToAggFailing](#remotewritetoaggfailing), [PrometheusRuleFailures](#prometheusrulefailures), [KueueMetricsMissing](#kueuemetricsmissing), [LiteLLMDown](#litellmdown), [PrometheusBadConfig](#prometheusbadconfig), [PrometheusNotificationsFailing](#prometheusnotificationsfailing), [PrometheusNotIngesting](#prometheusnotingesting), [PrometheusAggBackupStale](#prometheusaggbackupstale), [AiInfraWatchdog](#aiinfrawatchdog), [AiInfraWatchdogAgg](#aiinfrawatchdogagg)

## Hardware

### GpuXidHardware

- **Means:** a GPU reported a new hardware or driver XID (any code except 13, 31, 43, 45, 94, 109, 137 and the ignored 108, 147). Critical.
- **Check:** `q 'gpu:xid_new:code'` (code and GPU), then `oc debug node/<node> -- chroot /host journalctl -k -b | grep -E 'NVRM|Xid'`.
- **Fix:**
  - Look up the code in the NVIDIA XID catalog (docs.nvidia.com/deploy/xid-errors).
  - If it needs a reset or reboot, drain first: `oc adm drain <node> --ignore-daemonsets --delete-emptydir-data`.
  - Open a hardware case for 79 or a code that returns after a reset. 64 with GpuRowRemapFailed means RMA.

### GpuFabricManagerDown

- **Means:** a node's GPUs report Fabric Manager status other than 3 for 15m (1 not started, 2 starting, 4 failed, 5 unrecognized, 6 NVML too old). No NVLink fabric, so no peer-to-peer. Critical.
- **Check:** `q 'DCGM_FI_DEV_FABRIC_MANAGER_STATUS{job="dcgm-exporter"} != 3'`; `oc -n nvidia-gpu-operator logs <driver pod> | grep -i -E "fabric|nvlsm"`.
- **Fix:**
  - Fix the error in the driver pod log (often after a driver upgrade, or a Fabric Manager and driver version mismatch).
  - Drain the node and restart its driver pod.
  - Status 4 that stays: hardware case (NVSwitch).

### GpuMissingFromNode

- **Means:** node capacity has more `nvidia.com/gpu` than allocatable for 10m: a GPU fell off the bus or the device plugin marked it unhealthy. Critical.
- **Check:** `oc describe node <node> | grep -E "nvidia.com/gpu"`; the kernel log for XID 79 (command in GpuXidHardware); the device plugin pod log.
- **Fix:** drain and reboot the node. Still missing: hardware case.

### GpuMissingFromMetrics

- **Means:** DCGM reports fewer GPUs than node capacity for 15m. Skipped in maintenance, on new nodes, and wrong with MIG on. Warning.
- **Check:** `q 'count by (node) (gpu:busy:ratio)'`; `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -L`; the dcgm-exporter log.
- **Fix:**
  - `nvidia-smi -L` lists every GPU: restart the dcgm-exporter pod on the node.
  - Otherwise treat as GpuMissingFromNode.

### GpuRowRemapFailed

- **Means:** no spare memory rows left (`DCGM_FI_DEV_ROW_REMAP_FAILED` is 1, XID 64). The GPU needs replacing. Critical.
- **Check:** `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d ROW_REMAPPER -i <gpu>` ("Remapping Failure Occurred: Yes").
- **Fix:** tell the owner (`namespace`, `pod`, `client` labels), drain and cordon the node, open an RMA.

### GpuRowRemapUncorrectable

- **Means:** the GPU remapped rows after an uncorrectable error in the last hour. Warning.
- **Check:** `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d ROW_REMAPPER -i <gpu>` ("Pending: Yes" = waits for a reset).
- **Fix:**
  - Reset the GPU when convenient (drain, `nvidia-smi --gpu-reset -i <gpu>` in the driver pod, or reboot).
  - Watch for more. A failed remap pages as GpuRowRemapFailed.

### GpuPcieReplays

- **Means:** more than 0.05 PCIe retries per second (15m rate) for 30m. Costs speed. Warning.
- **Check:** `q 'rate(DCGM_FI_DEV_PCIE_REPLAY_TOTAL{job="dcgm-exporter"}[15m]) > 0'` (one GPU or the whole node?); `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -i <gpu> | grep -i replay`.
- **Fix:** at the next maintenance window drain the node, reseat the card or riser, check the slot and cable.

### GpuEccDoubleBit

- **Means:** uncorrectable (double-bit) ECC errors in the last hour. The job may have read bad data. Needs the dcgm-profiling overlay. Critical.
- **Check:** `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d ECC -i <gpu>`; kernel log for XID 48, 94, 95.
- **Fix:** tell the owner the results may be wrong. Drain, reset the GPU. If it repeats, hardware case.

### GpuPcieLinkDegraded

- **Means:** the PCIe link has fewer lanes than the widest link of the same `modelName` for 30m. Needs the dcgm-profiling overlay. Warning.
- **Check:** `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi --query-gpu=index,pcie.link.width.current,pcie.link.width.max --format=csv`.
- **Fix:** reseat the card or riser at the next maintenance window. Blind to a model whose GPUs are all degraded.

### GpuNvlinkErrors

- **Means:** one NVLink counter (CRC, replay, recovery) grew faster than 0.05 per second for 30m. Multi-GPU jobs slow down. Needs the dcgm-profiling overlay. Warning.
- **Check:** `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi nvlink -s -i <gpu>` and `nvidia-smi nvlink -e -i <gpu>`; kernel log for XID 144-150.
- **Fix:** if it continues, drain the node and open a hardware case.

### GpuNvlinkRecoveryFailed

- **Means:** failed NVLink recoveries in the last hour: a link is probably down. Needs the dcgm-profiling overlay. Critical.
- **Check:** `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi nvlink -s -i <gpu>` (links not Active); kernel log for XID 144-150.
- **Fix:** drain the node, reset the GPU. Link stays down: hardware case.

### GpuClockThrottle

- **Means:** the GPU runs at reduced clocks for a fault `reason`. Critical: `hw_slowdown` or `hw_power_brake` (power, cooling or board fault). Warning: `sw_thermal_slowdown` or `hw_thermal_slowdown`. Running at the power limit is normal. Needs the dcgm-profiling overlay.
- **Check:** `q 'gpu:clocks_event_fault:info'`; `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d PERFORMANCE -i <gpu>`.
- **Fix:**
  - Critical: drain the node, hardware case.
  - Warning: check the node's cooling and airflow.

### GpuTemperature

- **Means:** the GPU is at or above 90% (critical, 5m) or 80% (warning, 10m) of its slowdown temperature.
- **Check:** `q 'gpu:temperature_to_slowdown:ratio'` (one GPU or the whole node?); `oc -n nvidia-gpu-operator exec <driver pod> -- nvidia-smi -q -d TEMPERATURE -i <gpu>`.
- **Fix:**
  - Whole node hot: room or rack airflow. One GPU hot: its fan, heatsink or a blocked slot.
  - Critical: check cooling now. Warning under load is normal; check airflow if it stays.

## Workload

### GpuXidApplication

- **Means:** an XID that hits only the application using the GPU (13, 31, 43, 45, 94, 109, 137). The pod in the labels is affected. Warning.
- **Check:** `q 'gpu:xid_new:code'`; `oc -n <namespace> logs <pod> | grep -i -E "cuda|xid"`.
- **Fix:**
  - Tell the owner (`client` label). 13, 31, 43 usually come from the application.
  - For 94 or 109, reset the GPU when convenient (drain first). For 109, see if 154 follows. A hardware XID pages as GpuXidHardware.

### GpuMemoryUsage

- **Means:** GPU memory at or above 90% (critical) or 80% (warning) for 15m. vLLM and llm-d pods are skipped (they preallocate); critical also skips workbenches.
- **Check:** `q 'gpu:fb_used:ratio'`; `oc -n <namespace> exec <pod> -- nvidia-smi`.
- **Fix:**
  - Ask the owner to lower the batch size or use a bigger GPU. Check for a leak in long jobs.
  - A workbench warning alone is fine (TensorFlow reserves most memory at start).

### GpuPodRestarting

- **Means:** a GPU pod container restarted 3+ times in 30m, or restarted once with last reason OOMKilled. Warning, 5m.
- **Check:** `oc -n <namespace> describe pod <pod>` (last state, reason, limits); `oc -n <namespace> logs <pod> -c <container> --previous`.
- **Fix:**
  - OOMKilled: raise the memory limit.
  - vLLM: lower `max_model_len` or `max_num_seqs`, or use a GPU with more memory.
  - Otherwise look for an application crash or GPU error (GpuMemoryUsage, GpuXidApplication).

## Serving

### VllmMetricsMissing

- **Means:** a Ready serving pod sends no metrics for 10m. Its tokens, KV cache, latency (or llm-d router panels) are not counted and its serving alerts cannot fire. Warning.
- **Check:** `q 'up{job=~"vllm|llm-d|llm-d-epp"} == 0'`; `oc -n <namespace> get pod <pod> -o jsonpath='{.metadata.annotations}'` (the `prometheus.io/*` annotations).
- **Fix:** fix the annotations or metrics port on the serving runtime. llm-d: the engine's HTTPS port 8000, or the scheduler's metrics-reader token. Confirm the target turns up.

### VllmSaturated

- **Means:** requests wait for capacity in a vLLM pod for 10m. Users see slow answers. Critical.
- **Check:** `q 'pod:vllm_queued:count > 0'`; `oc -n <namespace> get inferenceservice`.
- **Fix:**
  - Add replicas.
  - Raise `max_num_seqs` only if KV cache use is low and preemptions are 0 ("Model memory per pod" panel, VllmPreempting). Otherwise preemption gets worse.

### VllmPreempting

- **Means:** a vLLM pod preempted requests in every 5m window for 15m. The KV cache is too small for the load; work is recomputed and answers slow down. Warning.
- **Check:** `q 'sum by (namespace, pod, model_name) (rate(vllm:num_preemptions_total[5m]))'`; the "Model memory per pod" panel.
- **Fix:** add replicas, lower `max_model_len` or `max_num_seqs`, or give the pod more GPU memory.

### ServingErrorBudgetBurn

- **Means:** requests end with an engine error (`finished_reason="error"`). Critical (2m): at least 6x what the 99% success target (`serving:slo:ratio`) allows. Warning (15m): at least 3x over the last day and 2h with 20+ requests in the last hour; the monthly budget is gone in about 10 days. The warning is skipped while the critical fires.
- **Check:** `q 'serving:request_errors:ratio_rate1d'`; `oc -n <namespace> logs <pod> | grep -i -E "cuda|out of memory|error"`.
- **Fix:**
  - Fix the cause in the engine log (CUDA errors, out of memory, broken model or runtime; see [CUDA error 803](operations.md#gpu-operator-driver-upgrades)).
  - Restart a pod stuck in a CUDA error. Roll back a recent model or runtime change.

### VllmTtftSlo

- **Means:** under 95% of a model's requests got their first token within 2.5s in the last 30m.
- **Check:** `q 'serving:ttft_good:ratio_rate30m'`; `q 'pod:vllm_queued:count > 0'`.
- **Fix:** add replicas (a queue means VllmSaturated). For long prompts, agree new limits with the owner or accept a slower first token.

### VllmInterTokenLatencySlo

- **Means:** under 95% of a model's tokens came within 0.1s of the previous one in the last 30m. The GPU has too many parallel requests.
- **Check:** `q 'serving:itl_good:ratio_rate30m'`.
- **Fix:** add replicas or lower `max_num_seqs`.

### LlmdEppNoReadyEndpoints

- **Means:** the llm-d router sees no ready model server in an InferencePool, so every request fails.
- **Check:** `oc -n <namespace> get inferencepool <name> -o yaml` (selector); `oc -n <namespace> get pods -l <selector>`.
- **Fix:** get the engine pods Ready (crash, still loading, no GPU), or fix the pool selector.

### LlmdEppErrors

- **Means:** over 5% of requests to the llm-d router failed server-side in the last 10m (needs over 0.1 requests per second; client errors not counted).
- **Check:** `q 'llmd:epp_errors:ratio_rate10m'`; router and engine logs `oc -n <namespace> logs <pod>`; error codes in the "Router traffic and rejections" panel.
- **Fix:** fix failing engine pods; add replicas if they are overloaded. If every request fails see LlmdEppNoReadyEndpoints.

### LlmUserSpamming

- **Means:** one LiteLLM key sent over 10x its daily average and over 1 request per second for 10m ([thresholds](operations.md#thresholds-to-tune)). A key first used today alerts once it passes the floor.
- **Check:** `q 'topk(5, gateway_key:requests:rate5m)'`; row "Gateway (LiteLLM)" on Serving. Ask the key's owner (team and user labels) what runs.
- **Fix:**
  - Unplanned (retry loop, leaked key): block or rotate the key in LiteLLM, or give it an rpm/tpm limit.
  - Planned: ask the owner to spread the load, and leave it.

### LlmUserRateLimited

- **Means:** LiteLLM refused (429) over 20% of one key's requests for 15m.
- **Check:** `q 'gateway_key:rate_limited:ratio_rate5m > 0.2'`; the key's rpm/tpm limits in the LiteLLM admin UI; column "Refused (429)".
- **Fix:** spam (see LlmUserSpamming): tell the owner. Real work: raise the key's or team's limit.

### LlmBudgetNearlyExhausted

- **Means:** a LiteLLM team or key has under 10% of `max_budget` left. At 0 its requests are refused until reset.
- **Check:** `q 'litellm_remaining_team_budget_metric'`, `q 'litellm_remaining_api_key_budget_metric'`; budget and reset date in the LiteLLM admin UI.
- **Fix:** tell the owner. Raise the budget if use is planned, stop the key if not.

### LiteLLMDeploymentFailing

- **Means:** over 0.05 failures per second from one backend deployment for 10m (5xx, timeouts, backend 429; not client errors). LiteLLM retries, cools down or falls back.
- **Check:** `q 'sum by (api_base, exception_status) (rate(litellm_deployment_failure_responses_total[10m]))'`; the model pods behind `api_base`; panel "Gateway backend failures and fallbacks".
- **Fix:** fix the model pods (VllmSaturated, ServingErrorBudgetBurn) or the model entry's `api_base` in LiteLLM.

### LlamaStackNotReady

- **Means:** a LlamaStackDistribution has been in a phase other than Ready for 15m. Only the phase is watched (no Prometheus metrics).
- **Check:** `oc -n <namespace> get llamastackdistribution <name> -o yaml` (status.conditions, provider health in status.distributionConfig); `oc -n <namespace> get pods` and the server pod logs.
- **Fix:** fix what the condition message names: backing model down (see the vLLM alerts), missing Secret or ConfigMap, image pull, config error.

### GuardrailsOrchestratorNotReady

- **Means:** a GuardrailsOrchestrator has been in a phase other than Ready for 15m. Only the phase is watched (no metrics), so detector errors and blocked requests are not.
- **Check:** `oc -n <namespace> get guardrailsorchestrator <name> -o yaml` (status.conditions); orchestrator and detector pods and logs.
- **Fix:** fix what the condition message names: ConfigMap names a generator or detector service that is not running (detectors are models, check their InferenceService or vLLM pods), missing TLS secret, image pull.

### InferenceServiceNotReady

- **Means:** a KServe InferenceService or llm-d LLMInferenceService (not stopped) has had `Ready=False` for 15m. Its users get errors or no endpoint.
- **Check:** `oc -n <namespace> get inferenceservice <name> -o yaml` (or `llminferenceservice`): False conditions and messages; `oc -n <namespace> get pods`; table "OpenShift AI parts not ready" on Serving.
- **Fix:**
  - Fix what the message names: no free GPU (GpuPodUnschedulable), image pull, storage initializer cannot reach the model, crash while loading, route or gateway not ready.
  - To park a model on purpose, stop it: annotation `serving.kserve.io/stop=true`. Stopped models do not alert.

### MaasRateLimited

- **Means:** Limitador refused (429) over 20% of the MaaS requests it checked in one Limitador namespace for 15m.
- **Check:** `q 'maas_limit:limited:ratio_rate5m'`; `oc get tokenratelimitpolicy,ratelimitpolicy -A`; table "Top MaaS users and subscriptions" (shows who used tokens, not who was refused).
- **Fix:** raise the subscription's limit or move users to a larger one, or stop the looping client.

### MaasGatewayErrors

- **Means:** over 5% of the MaaS gateway's answers for one backend were 5xx over 10m (needs over 0.1 requests per second).
- **Check:** `q 'maas_gateway:errors:ratio_rate5m'`; `oc -n openshift-ingress logs -l gateway.networking.k8s.io/gateway-name=maas-default-gateway`; the vLLM panels for the same model.
- **Fix:**
  - Model not ready: InferenceServiceNotReady. vLLM errors: ServingErrorBudgetBurn.
  - Limitador or Authorino down: MaasPolicyEnforcerDown.

### MaasPolicyEnforcerDown

- **Means:** Limitador (rate limits, token counting) or Authorino (key and token checks) has had no healthy target for 5m while MaaS is configured. Requests fail or go unlimited, tokens are not counted.
- **Check:** `q 'up{job=~"maas-limitador|maas-authorino"}'`; `oc -n kuadrant-system get pods,svc` (or `rh-connectivity-link`); `oc get dsc -o jsonpath='{.items[0].status.conditions}'` (ModelsAsAServiceReady).
- **Fix:**
  - Get the pods running (`oc -n <ns> describe pod`, `oc -n <ns> logs`). Limitador may have lost its Redis.
  - Pods fine: fix the Kuadrant namespace PARAM in `manifests/base/config/prometheus-raw.yml`, or allow ingress from `ai-infra-monitoring` to port 8080. Apply again.

## Scheduling

### KueueClientBlocked

- **Means:** a ClusterQueue has reserved at least 90% of its GPU ceiling (quota plus borrowing) and workloads have waited over 2h. The quota works as designed, but the team cannot start GPU jobs. Replaces KueueQuotaUsage.
- **Check:** `oc get clusterqueue <cluster_queue> -o yaml` (`status.flavorsReservation`, `status.pendingWorkloads`); `q 'cluster_queue:kueue_gpu_ceiling_reserved:ratio'`.
- **Fix:** raise the quota or borrowing limit, lend through a cohort, or ask the team to finish idle jobs.

### KueueAdmissionWaitHigh

- **Means:** the slowest tenth of a ClusterQueue's admitted workloads waited 30m or more in the last 2h. No free GPUs in the quota or cohort.
- **Check:** `q 'cluster_queue:kueue_admission_wait_seconds:p90'`; `oc get workloads -n <namespace>`.
- **Fix:** raise the quota or borrowing limit, or reclaim idle GPUs.

### KueueWorkloadsEvicted

- **Means:** over 2 workloads of a ClusterQueue were evicted in the last hour for one `reason` (Deactivated excluded). Preempted jobs restart and lose progress without checkpoints.
- **Check:** `oc get workloads -n <namespace>`; `oc -n <namespace> describe workload <workload>` (eviction events).
- **Fix:** check priorities and cohort lending (a lender may have reclaimed quota). Ask the team to checkpoint long jobs.

### KueueQuotaUsage

- **Means:** a ClusterQueue has reserved at least 80% of its GPU ceiling. Nothing waits yet (then KueueClientBlocked fires).
- **Check:** `q 'cluster_queue:kueue_gpu_ceiling_reserved:ratio'`.
- **Fix:** talk to the team about the quota.

### KueueReservedNotAllocated

- **Means:** Kueue admitted a pod, but it has been unschedulable for 15m while pods Kueue does not manage hold GPUs. Kueue counts quota, not physical GPUs.
- **Check:** `oc -n <namespace> describe pod <pod>` (scheduling events); table "Who is using which GPU" on GPU fleet (pods without the `kueue.x-k8s.io/cluster-queue-name` label).
- **Fix:** move those pods under Kueue, or lower the quota to the GPUs Kueue controls.

### GpuPodUnschedulable

- **Means:** a GPU-requesting pod has been Unschedulable for 15m. Kueue-managed pods go to KueueReservedNotAllocated; SchedulingGated pods do not fire.
- **Check:** `oc -n <namespace> describe pod <pod>` (scheduling events); GPU fleet dashboard.
- **Fix:** free a GPU, lower the request, or fix the node selector, toleration or taint (also check fragmentation across nodes).

## Accounting

### ClientGpuIdle

- **Means:** a client kept its allocated GPUs under 5% busy for 2h. With `degraded="true"` the number overstates use (some GPUs lack profiling metrics, busy uses GPU_UTIL).
- **Check:** `q 'gpu:owner:info{client="<client>"}'` (which pods hold the GPUs).
- **Fix:** ask the team to stop idle workbenches and finished jobs, or scale idle models down.

### GpuSharedByMultiplePods

- **Means:** more than one pod is reported on one GPU. The design assumes one GPU per pod; usage is split evenly and attribution is not valid.
- **Check:** `q 'gpu:allocated:share < 1'`.
- **Fix:** turn off GPU sharing (time-slicing) for the node, or accept the even split.

### GpuResourceNotCounted

- **Means:** a node offers MIG slices or renamed shared GPUs, or DCGM reports MIG instances. Only whole GPUs requested as `nvidia.com/gpu` are counted, so those pods are not counted or attributed.
- **Check:** `oc describe node <node> | grep nvidia.com/`.
- **Fix:** give the node whole GPUs (MIG or sharing is set in the GPU Operator config), or extend the rules before trusting its numbers.

### NamespaceWithoutOwner

- **Means:** a namespace uses GPUs but has no `client` label and no `openshift.io/requester` annotation, so usage is `unattributed`.
- **Check:** `tools/attribute-namespaces.sh` (dry run).
- **Fix:** `oc label namespace <namespace> client=<client-name>`, or `tools/attribute-namespaces.sh --apply` for namespaces with the requester annotation.

### FinalizedHourMissing

- **Means:** Prometheus A wrote no `client:gpu_hour_heartbeat_v1:1h` sample in the last 65m (there was one in the last 3h). The last hour has no finalized numbers.
- **Check:** `q 'count_over_time(client:gpu_hour_heartbeat_v1:1h[3h])'`; PrometheusRuleFailures for group `gpu-hourly-v1`.
- **Fix:** treat that hour as incomplete. Fix the rule evaluation (Prometheus log, CPU limits). A restart of A at minute 0 also causes it.

### GpuFleetFullButIdle

- **Means:** a GPU model is allocated at 90%+ but the allocated GPUs are mostly idle (busy below `capacity:busy_low:ratio`) for 2h. With `degraded="true"` busy is approximate.
- **Check:** `q 'model:gpu_allocated_busy:ratio'`; the idle clients on GPU clients.
- **Fix:** reclaim idle GPUs before buying more (ClientGpuIdle names whom to ask).

### KueueQuotaIdle

- **Means:** a client reserved 90%+ of its Kueue GPU quota but most reserved GPUs are not busy (includes admitted workloads with no running pod) for 2h.
- **Check:** `q 'client:kueue_gpu_reserved_not_busy:sum'`; `oc get workloads -n <namespace>`.
- **Fix:** ask the team to finish idle jobs before raising the quota.

### FinalizedHourMissingInAgg

- **Means:** Prometheus B has no `client:gpu_hour_heartbeat_v1:1h` (or `_v2:1h`) sample in the last 65m. That hour's finalized numbers did not reach the long-term store.
- **Check:** `qb 'count_over_time(client:gpu_hour_heartbeat_v1:1h[3h])'` and the same with `q` on A.
- **Fix:** remote write from A failed, or A did not write the hour (FinalizedHourMissing). If that one is quiet, A has the hour: [re-sync it to B](operations.md#re-sync-prometheus-b-from-a) before A's retention drops it.

### WorkbenchGpuIdle

- **Means:** a workbench (notebook) kept its GPUs under 5% busy for 2h. Nobody else can use them.
- **Check:** `oc -n <namespace> get notebook <workbench>`; "Which GPUs each team holds" on GPU clients (Workload = workbench).
- **Fix:**
  - Ask the owner to stop it (OpenShift AI dashboard, or `oc -n <namespace> annotate notebook <workbench> kubeflow-resource-stopped=$(date -u +%FT%TZ)`).
  - Enable idle culling (off, or longer than 2h).

## Platform

### GpuModelCapacity

- **Means:** 90%+ (critical) or 80%+ (warning) of a GPU model is allocated. At critical, new pods of that model stay Pending.
- **Check:** `q 'model:gpu_allocated:ratio'`; `q 'model:gpu_allocated_busy:ratio'`; Capacity forecast row on GPU fleet.
- **Fix:** busy low: reclaim idle GPUs first. Otherwise plan more nodes of this model.

### GpuDriverUpgradeStuck

- **Means:** the GPU Operator reports `upgrade-failed` on a node, or the node has been in one in-progress upgrade state (`upgrade_state`) for over 1h. Its GPUs are unusable; its maintenance alerts are silenced for the first 2h only.
- **Check:** `oc get node <node> -L nvidia.com/gpu-driver-upgrade-state`; `oc -n nvidia-gpu-operator logs <driver pod>`; `oc get pods -A -o wide --field-selector spec.nodeName=<node>` (pods blocking the drain).
- **Fix:**
  - Failed: fix the driver pod error (the new driver does not build or load).
  - Stuck: a pod the drain cannot evict, such as a KServe pod with `emptyDir` ([deleteEmptyDir](operations.md#gpu-operator-driver-upgrades)) or a PodDisruptionBudget. Set it or move the pod.

### GpuNodeMaintenanceLong

- **Means:** a GPU node has been cordoned or upgrading for over 12h and takes no work. Its maintenance alerts are no longer silenced.
- **Check:** `oc get node <node> -L nvidia.com/gpu-driver-upgrade-state` (SchedulingDisabled, upgrade state).
- **Fix:** work done: `oc adm uncordon <node>`. Otherwise finish the repair or the stuck upgrade.

### RhoaiComponentNotReady

- **Means:** a DataScienceCluster component (KServe, Workbenches, Ray, Trainer, ModelRegistry, TrustyAI, AIPipelines, ModelsAsAService, ...) has had `<Component>Ready` False for 15m. Removed components never alert.
- **Check:** `oc get dsc -o yaml` (condition message); `oc -n redhat-ods-operator logs deploy/rhods-operator`; `oc -n redhat-ods-applications get pods`; reason column in row "OpenShift AI and MaaS".
- **Fix:** install or fix what the message names (a dependency operator such as Connectivity Link or Kueue, a crashing component pod, an upgrade in progress). Or set the component to Removed. If KServe: InferenceServiceNotReady.

## Monitoring

### DcgmExporterDown

- **Means:** a DCGM exporter target is down (outside maintenance), or no GPU metrics arrive at all. Usage is not counted.
- **Check:** `q 'up{job=~".*dcgm.*"} == 0'`; `oc -n nvidia-gpu-operator get pods -l app=nvidia-dcgm-exporter -o wide` and its log.
- **Fix:** fix or restart the exporter pod. Or fix the dcgm-exporter job's namespace in `prometheus-raw.yml` and apply again.

### GpuNodeWithoutMetrics

- **Means:** pods request GPUs on a node with no DCGM metrics. Usage is not counted and the owners' hours are incomplete.
- **Check:** `q 'pod:gpu_uncounted:count > 0'`; `oc -n nvidia-gpu-operator get pods -o wide --field-selector spec.nodeName=<node>`.
- **Fix:** get the dcgm-exporter running and scraped on that node.

### PrometheusStorage

- **Means:** a Prometheus PVC is 90%+ (critical) or 80%+ (warning) full. A full one stops writing. prometheus-agg holds the billing data.
- **Check:** `q 'prometheus:storage_used:ratio'`; `oc -n ai-infra-monitoring exec prometheus-agg-0 -- df -h /prometheus` (or `prometheus-raw-0`).
- **Fix:** grow the PVC (`oc -n ai-infra-monitoring edit pvc data-prometheus-raw-0` or `data-prometheus-agg-0`; set `STORAGE_RAW` / `STORAGE_AGG` to match, the claim is not changed by `params.env` after first install) or shorten retention.

### KubeStateMetricsDown

- **Means:** kube-state-metrics is down. No GPU usage is attributed and the hours it lasts are finalized as incomplete.
- **Check:** `oc -n ai-infra-monitoring get pods | grep kube-state-metrics`; `oc -n ai-infra-monitoring logs deploy/kube-state-metrics`.
- **Fix:** `oc -n ai-infra-monitoring rollout restart deploy/kube-state-metrics`, then fix the error in its log (out of memory, RBAC).

### RemoteWriteToAggFailing

- **Means:** remote write from prometheus-raw to prometheus-agg is failing, retrying, dropping samples or stuck, or prometheus-agg is down. Hourly billing samples are lost once raw drops them.
- **Check:** `oc -n ai-infra-monitoring get pod prometheus-agg-0`; `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i remote`.
- **Fix:** bring prometheus-agg back (disk full: PrometheusStorage; check network policy or service changes). Then, if FinalizedHourMissingInAgg fires, [re-sync](operations.md#re-sync-prometheus-b-from-a).

### PrometheusRuleFailures

- **Means:** a rule group failed or missed evaluations in the last 10m. A gap at minute 0 of `gpu-hourly-v1` loses a finalized hour.
- **Check:** `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i rule` (or `prometheus-agg-0`); `oc adm top pod -n ai-infra-monitoring`.
- **Fix:** fix the rule (`make check` runs `promtool check rules` and the tests), or raise the CPU limit if evaluations are missed.

### KueueMetricsMissing

- **Means:** LocalQueues exist but the `kueue` job has no healthy target. Quota alerts and Quota vs use panels are blind.
- **Check:** `q 'up{job="kueue"}'`; the Kueue namespace PARAM in `manifests/base/config/prometheus-raw.yml`.
- **Fix:** fix the PARAM (or the missing or renamed Kueue metrics service) and apply again.

### LiteLLMDown

- **Means:** a LiteLLM pod exists but its `/metrics` cannot be read. Gateway alerts and panels are blind. No pod means no target and no alert.
- **Check:** `q 'up{job="litellm"}'`; the scrape error on the Prometheus A targets page; `oc -n ai-infra-monitoring get secret litellm-metrics-token`.
- **Fix:** Secret missing or wrong key (401): [fix it](operations.md#litellm-gateway). `prometheus` callback off (404): enable it. Over 20000 series: exclude labels.

### PrometheusBadConfig

- **Means:** the last config or rule reload failed. Prometheus keeps the old rules and config.
- **Check:** `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i -E "reload|error"`; `oc -n ai-infra-monitoring exec prometheus-raw-0 -- promtool check config /etc/prometheus/config/prometheus.yml` (or `prometheus-agg-0`).
- **Fix:** fix the hand-edited ConfigMap (run `make check` on the source) and apply again.

### PrometheusNotificationsFailing

- **Means:** Prometheus gets send errors from Alertmanager or drops alerts. This alert may not arrive either; the watchdog is the backstop.
- **Check:** `oc -n ai-infra-monitoring exec prometheus-raw-0 -- wget -qO- localhost:9090/api/v1/alertmanagers` (and `prometheus-agg-0`); the Prometheus log.
- **Fix:** fix Alertmanager (down?) or the `alerting` block (address, TLS, token; identical in both configs, [install.md](install.md#alertmanager)) and apply again.

### PrometheusNotIngesting

- **Means:** a Prometheus appended no samples for 10m. Nothing is recorded and the hour is finalized as incomplete.
- **Check:** `oc -n ai-infra-monitoring logs prometheus-raw-0 | grep -i -E "scrape|storage|error"`; `oc -n ai-infra-monitoring exec prometheus-raw-0 -- df -h /prometheus`.
- **Fix:** fix the storage error (full or read-only disk: PrometheusStorage; corrupt WAL) or the failing scrape targets.

### PrometheusAggBackupStale

- **Means:** CronJob `prometheus-agg-backup` made no snapshot of `data-prometheus-agg-0` for over 26h. The billing record has no fresh copy.
- **Check:** `oc -n ai-infra-monitoring get jobs`; `oc -n ai-infra-monitoring logs job/<latest prometheus-agg-backup job>`; `oc -n ai-infra-monitoring get volumesnapshot -l app.kubernetes.io/managed-by=prometheus-agg-backup`.
- **Fix:** fix the cause (no or wrong VolumeSnapshotClass, snapshot quota, CSI errors), then run one now: `oc -n ai-infra-monitoring create job --from=cronjob/prometheus-agg-backup prometheus-agg-backup-manual` ([operations.md](operations.md#back-up-and-restore-prometheus-b)).

### AiInfraWatchdog

- **Means:** always-firing heartbeat of Prometheus A. The problem is when the receiver stops getting it: A or its path to Alertmanager is down. Never inhibit it.
- **Check:** `oc -n ai-infra-monitoring get pod prometheus-raw-0`; `oc -n ai-infra-monitoring exec prometheus-raw-0 -- wget -qO- localhost:9090/api/v1/alertmanagers`.
- **Fix:** route it to a dead man's switch. When it stops, bring back Prometheus A or its Alertmanager path.

### AiInfraWatchdogAgg

- **Means:** always-firing heartbeat of Prometheus B. When it stops, B or its path to Alertmanager is down and FinalizedHourMissingInAgg cannot arrive. Never inhibit it.
- **Check:** `oc -n ai-infra-monitoring get pod prometheus-agg-0`; `oc -n ai-infra-monitoring exec prometheus-agg-0 -- wget -qO- localhost:9090/api/v1/alertmanagers`.
- **Fix:** route it to a dead man's switch, checked apart from AiInfraWatchdog. When it stops, bring back B or its Alertmanager path.

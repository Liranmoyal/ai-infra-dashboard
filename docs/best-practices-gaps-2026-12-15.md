# Best-practice gap analysis: GPU, serving, accounting (2026-12-15)

Compared the stack on `main` (ffc44e9: 36 alerts, ~100 panels) against NVIDIA (DCGM, Xid catalog, GPU Operator),
vLLM, llm-d / Gateway API Inference Extension, KServe, Kueue, the Prometheus mixin and the Google SRE workbook.
Details, sources and draft PromQL per gap: `.superpowers/sdd/2026-12-14-gpu-usage-dashboard/research-{gpu-infra,serving,accounting-ops}.md`
(git-ignored working notes).

Checked by hand on the code or the sandbox: every "wrong today" item below, the Kueue metric list (sandbox, Red Hat
build 1.5.1), the Xid catalog rows for 74/94/108/147, the vLLM fixture names. Rejected one research claim: hardware
alerts do fire for GPUs with no pod (`gpu:owner:info` falls back to `client="none"`).

## Wrong or risky today (fix first)

| # | What | Why it matters |
|---|------|----------------|
| W1 | `VllmSaturated` needs KV cache >= 90% AND requests waiting. A queue at 60% KV (limited by `max_num_seqs` or compute) never alerts. | Users wait and nothing fires. One signal hides another. |
| W2 | `GpuTemperature` warning has `unless ALERTS{alertname="GpuClockThrottle"}`. | Masks a signal, against the project rule. |
| W3 | `GpuXidHardware` pages critical on every Xid outside 13/31/43/45/137. NVIDIA's catalog: 108 IGNORE, 94 RESTART_APP (one app, reset when convenient), 147 IGNORE/non-fatal, 109 evaluate with 154. | False critical pages. |
| W4 | `VllmMetricsMissing` uses `up == 0`. A serving pod that service discovery never finds has no `up` series. Fixed 15 min load guard is short for big models from PVC/OCI. | A pod can serve with no metrics and no alert. |
| W5 | Hourly per-client series carry no GPU model: an L4 hour and a B300 hour add up. | Chargeback has no fair key. History not recorded is gone after 30 days. |
| W6 | `KueueClientBlocked` is critical, but a team at its own quota with a queued job is quota working as designed; with cohort borrowing reserved/nominal > 1. | False critical when borrowing is used. |
| W7 | `PrometheusRuleFailures` is warning, yet a miss at minute 0 loses a finalized hour for good. `RemoteWriteToAggFailing` watches only non-recoverable failures, not retries or dropped samples. | Accounting data loss can be quiet. |
| W8 | EPP `model_name` / `target_model_name` come from the request body (fixture has `nonexistent-model`). Router errors count `BadRequest` (client error). | Any user can create series; client errors look like server errors. |
| W9 | Our `Watchdog` has the same name as OpenShift's. | If routed through the built-in Alertmanager the two heartbeats mix. Rename. (Not tested.) |

## P1 gaps (add)

| # | Gap | What to add | Data available? |
|---|-----|-------------|-----------------|
| P1-1 | Serving error SLI and burn-rate alert | `vllm:request_success_total{finished_reason="error"}` ratio, multiwindow burn rate (SRE workbook). | Yes (fixture). |
| P1-2 | Latency SLO alerts and goodput | TTFT / inter-token latency bucket ratios against an SLO per model, not only panels. | Yes (histograms in fixture). |
| P1-3 | Queue saturation alert of its own | `vllm:num_requests_waiting_by_reason{reason="capacity"}` sustained, plus a sustained-preemption alert. Exclude `deferred`. Replaces W1. | Yes (fixture). |
| P1-4 | llm-d router alerts | `llm_d_epp_ready_endpoints == 0` (llm-d ships it: 2m, critical), EPP error ratio without 4xx. | Yes. |
| P1-5 | Row remap and ECC | Alert on `DCGM_FI_DEV_ROW_REMAP_FAILED`, remap uncorrectable increase; collect `ROW_REMAP_PENDING` and ECC DBE (CSV change). | Partly; CSV change for the rest. |
| P1-6 | B300 NVLink5 health | NVLink5 recovery/error counters and Xid 144-150 (Xid 74 is not used on B-x00). | CSV change; names unverified on B300. |
| P1-7 | PCIe link health | Alert on `PCIE_REPLAY_TOTAL` rate (collected, unused); collect link gen/width to catch a downgraded link. | Partly; CSV change. |
| P1-8 | A single GPU disappears | Node `capacity` vs `allocatable` `nvidia.com/gpu`, and DCGM GPUs per node vs capacity. Today only a whole node without metrics alerts. | Yes (kube-state-metrics). |
| P1-9 | Kueue wait and eviction | Keep `kueue_admission_wait_time_seconds`, `kueue_local_queue_admission_wait_time_seconds`, `kueue_evicted_workloads_total` (has `reason`, covers preemption), `kueue_cluster_queue_borrowing_limit`. Today the keep list has 4 of ~60. (`kueue_preempted_workloads_total` does not exist in this build.) | Yes, verified on sandbox. |
| P1-10 | GPU model on hourly series | Add `modelName` to `client:*_v1:1h` (new `_v2` names, keep `_v1` during migration). Fixes W5. | Yes. |
| P1-11 | Capacity forecast and fleet history | Daily peak and p95 allocated per GPU model into Prometheus B; `predict_linear` alert for "full in N days". | Yes. |
| P1-12 | Monitor the monitoring | Config reload failed, notifications failing, Prometheus not ingesting, Watchdog on Prometheus B, Grafana and Loki up. | Yes (mixin alerts). |
| P1-13 | Backup of the 180-day record | Run the documented backup on a schedule; alert on backup age. | Needs a decision on where backups go. |

## P2 / P3 (later)

- P2: Fabric Manager error code and fabric health summary (B300); NVSwitch / SXid; memory temperature; Xid 154 / `GPU_RECOVERY_ACTION` (unverified in exporter); HTTP 4xx/5xx/429 for KServe (keep regex drops `http_requests_total`); abort ratio; autoscaling headroom; cached vs computed tokens; size-based retention and predictive disk alert; cardinality and scrape limits; `runbook_url` on every alert and a severity routing table; cost per token / per request and an idle-cost line; "busy but inefficient" alert.
- P3: throttle-seconds counters instead of bitmask sampling; DCGM diagnostics as a runbook; MIG / time-slicing accounting; model load time; prefill/decode split (if used); prefix-cache effectiveness; LoRA / speculative decoding; tracing; energy per client; borrowing/lending panels; SLO panels and smaller dashboards.

## Suggested order

1. W1-W4, W6-W9: small rule changes with unit tests, no new data.
2. P1-1 to P1-4, P1-8, P1-9, P1-12: new alerts on data we have or a keep-regex change.
3. P1-10, P1-11: schema change of the 180-day record (`_v2`), plan the migration.
4. P1-5 to P1-7: DCGM CSV change; check names on each GPU model on day one (B300 especially).
5. P1-13: needs a backup target from the customer.

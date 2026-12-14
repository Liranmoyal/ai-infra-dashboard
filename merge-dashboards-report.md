# Merge dashboards: 9 to 3 (2026-12-14)

Branch `worktree-agent-a51049a50b70af841` (worktree `.claude/worktrees/agent-a51049a50b70af841`), based on
`feat/gpu-usage-dashboard` 71bf3a9 (fast-forwarded, includes the live `fixtures/vllm.prom` and `fixtures/llm-d.docs.prom`).
This report is at the worktree root and is not committed, because the agent cannot write to the shared `.superpowers/` path.

## Commits

- 22d4293 rules: gpu-dashboard helper series (GPU assignment, FB used, pod readiness)
- 451c360 dashboards: merge nine dashboards into GPU fleet, GPU clients, Serving and platform
- 64f3548 spec: describe the three merged dashboards
- f6315d1 dashboards: show the KServe storageUri as Model source in the GPU assignment tables
- d26d949 merge of feat/gpu-usage-dashboard (demo served under its full model id)

Not pushed.

## Result

| | Before | After |
|---|---|---|
| Dashboards | 9 (5 generated, 4 hand-written JSON) | 3, all from `tools/gen-dashboards.py` |
| Panels (rows excluded) | 99 | 83 |

- `gpu-fleet` "GPU fleet" (21 panels): rows Fleet now (6 stats + GPU assignment table), Per GPU model, Per node and GPU, Inventory (collapsed).
- `gpu-clients` "GPU clients" (24 panels): rows Fleet finalized, Per client finalized, Live (assignment table per user), Daily (collapsed), Hourly trend (collapsed).
- `serving-platform` "Serving and platform" (38 panels): collapsed rows vLLM, llm-d, Platform health, Kernel and operator errors (Loki).

Deleted: `dashboards/{overview,hardware,gpu-by-model,inventory,clients,vllm,llm-d,platform,errors-and-logs}.json`.
Updated: `manifests/base/content/kustomization.yaml`, `tests/check-dashboards.sh` (the clients-only-metric rule now
applies to `gpu-clients.json`), `tests/check-dashboards-serving.sh` (reads `serving-platform.json`), the bad-dashboard
fixtures `clients-*/clients.json` (renamed to `gpu-clients.json`), and the spec "Dashboards" section. The generator-drift
check is unchanged. `docs/superpowers/plans/...` still names the old files (a historical plan, left as is).

## Recording rules added (`rules/dashboard.rules.yaml`, group `gpu-dashboard`, 1m)

- `gpu:assignment_info`: value 1 per GPU (per pod on a shared GPU). Labels: UUID, gpu, modelName, hostname, client,
  attribution_source, namespace, pod, workload_type, model (InferenceService, else notebook-name, else `-`) and
  served_model (vLLM `model_name`, else `-`) and model_source (KServe storageUri from the pod annotation
  `serving.kserve.io/storage-initializer-sourceuri`; absent when the model has none). Built on `gpu:allocated:share` and `namespace:client:info`. A GPU with
  no allocated pod keeps only its GPU labels plus `model="-"`. The assignment tables in fleet and clients use it.
  The DCGM label is lowercase `hostname`. There is no `Hostname` label.
- `gpu:fb_used:bytes`: FB used. With it, the clients dashboard can keep its rule of querying only client:, gpu:,
  namespace: and _v1 names. Used in 3 panels.
- `pod:status_ready:bool`: the ready condition, with completed pods left out. It replaces 20 copies of the same join in
  the platform row.

Tests: `rules/tests/dashboard.test.yaml` covers:
- an inference pod with vLLM, a workbench pod and an idle GPU;
- a namespace and pod missing from kube-state-metrics;
- FB used;
- pod readiness, including a Succeeded pod.

The inference case in the test also covers model_source.
The `_v1` series, the attribution chain and the alerts are unchanged. The kube-state-metrics pod-label allowlist
already had `serving.kserve.io/inferenceservice` and `notebook-name`. The pod-annotation allowlist gained
`serving.kserve.io/storage-initializer-sourceuri` (`manifests/base/kube-state-metrics.yaml`).

These were not turned into rules:
- The finalized `_v1` expressions. They run on Prometheus B, which evaluates no rules. The generator builds them from
  one helper, and the `last_over_time(x[1h] offset -59m)` read is unchanged.
- The vLLM histogram quantiles. Each is in one panel only, and `$__rate_interval` cannot be recorded.
- The Loki queries.

`or vector(0)` is removed from every panel. A panel now shows zero only when the base series exists
(`(x) or 0 * count(base)`). One `or vector(0)` is left, inside `missing_hours`. When no hour is complete, it counts
every hour as missing, so it shows missing data instead of hiding it. "Age of newest finalized hour" no longer has its
`or vector(86400)` sentinel. It shows "NONE IN 24H" instead.

Dropped panels, with the reason:
- Node CPU and node memory: prometheus-raw has no node-exporter series.
- OLM CSV status: `csv_succeeded` is not scraped.
- The GPU_UTIL (coarse) and power W graphs: they repeated other panels.
- The per-model repeated row: it is now one per-model table plus by-model graphs.

## make check

`make check` passes (exit 0). It covers:
- shellcheck and the tool tests;
- promtool check and test (4 rule files, 4 test files);
- the manifests;
- the dashboard static checks and self-test;
- the serving metric names against `fixtures/vllm.prom` and `fixtures/llm-d.docs.prom`;
- generator drift;
- the DCGM fixture.

## Live verification (sandbox)

Applied with `kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/base | oc apply --server-side --force-conflicts -f -`.
Grafana `/api/search?type=dash-db` lists exactly `gpu-clients`, `gpu-fleet` and `serving-platform`, all in folder "GPU usage".
No old dashboard is left. The Grafana log has no provisioning errors.

Every panel target was sent to Grafana `/api/ds/query` with the variables set to All or their defaults
(fleet now-24h, clients now-30d, serving now-6h). No Prometheus query returned an error.

`gpu:assignment_info` live, after the second deploy: `UUID=GPU-ec622b5d..., gpu=0, hostname=ip-10-0-3-164...,
namespace=aid-demo, pod=qwen25-05b-instruct-predictor-584f54fb4c-bl2ks, client=demo-team, attribution_source=label,
workload_type=inference, model=qwen25-05b-instruct, served_model=Qwen/Qwen2.5-0.5B-Instruct`. There is no
model_source label, which is expected: the demo pod has no storage-initializer annotation, because it downloads the
model at start-up. kube-state-metrics now exports `kube_pod_annotations` (232 series). Before the demo change, the
served model was `qwen25-05b-instruct`, because KServe adds `--served-model-name=<isvc name>`.

### GPU fleet

| Panel | Result |
|---|---|
| GPUs, GPUs allocated, Busy, Idle allocated, Power draw | has data (1 GPU, 1 allocated, power ~36 W) |
| GPUs with an XID | empty-expected: no DCGM XID series exists until a first XID (shows "none reported") |
| GPU assignments | has data (row above, busy and FB used merged) |
| GPU models table | has data; Degraded GPUs column empty-expected (profiling fields present, no degraded GPU) |
| Busy by model, Allocated by model | has data |
| Busy, Efficiency, FB %, Power % of limit, Temp headroom, Temperature per GPU | has data |
| Inventory: GPU nodes, GPUs capacity, nodes without DCGM (0), GPU nodes table, GPU list and limits | has data |

### GPU clients

| Panel | Result |
|---|---|
| Idle, Allocated GPU-hours, Busy share, Coverage, Age of newest finalized hour, Top 10 idle, Fleet busy/idle per hour | empty-expected: prometheus-agg has no `_v1` sample yet. No heartbeat was written at 14:00 UTC, because prometheus-raw has only ~25 min of rule data after its restarts. The first finalized hour should arrive at 15:00 UTC if prometheus-raw keeps running |
| Hours without complete data | has data (720 of 720 hours missing in 30d, correct with no heartbeat yet) |
| Per client totals, Unattributed share, Unattributed GPU-hours | empty-expected (same reason) |
| GPU assignments per user | has data |
| Allocated GPUs now per client, Busy GPUs now per client | empty-expected at now-30d: prometheus-raw holds only ~20 min of these series, too little to land on any step of a 30d query. At now-1h they have data (21 points) |
| Namespaces by attribution source, Allocated by workload type, Unattributed GPUs now (0) | has data |
| Daily row (3 panels), Hourly row (4 panels) | empty-expected (no finalized hour yet) |

### Serving and platform

| Panel | Result |
|---|---|
| vLLM: request rate, running vs waiting, TTFT, time between tokens, e2e latency, tokens/s, queue, KV cache | has data (all 8 panels; the 11 old vllm.json queries are kept, plus e2e latency and tokens/s) |
| llm-d: router rate and errors, router latency, ready endpoints | empty-expected: llm-d is not deployed (names not verified live, marked in the generator and in the row title) |
| Platform: 8 component readiness stats | has data |
| Platform: llm-d scheduler readiness | empty-expected (no llm-d) |
| Scrape targets down raw/agg (0), Hours without complete data 24h (24), Container restarts | has data |
| Problems: targets down, pods not ready | empty-expected (all up and ready) |
| GPUs on the selected nodes (PCI map) | has data |
| All Loki panels (11: node log lines, kernel error lines, log lines per node, error lines by type, by node, latest errors, Xid codes, operator log lines x2, operator severity lines, operator logs) | error (sandbox has no Loki): the `loki` data source points at `logging-loki-gateway-http.openshift-logging.svc`, and that host does not exist (no openshift-logging namespace, no LokiStack on the sandbox). The queries are the old errors-and-logs ones, ported unchanged |
| Xid lookup | text panel |

## Unverified

- The Loki panels: the queries were not run against any Loki, because the sandbox has none.
- The llm-d metric names: they come from the upstream docs fixture only.
- The finalized panels with real `_v1` data: no finalized hour existed during the pass.
- Grafana frontend rendering of the table transformations (the merge of the assignment info with busy and FB used by
  UUID, and the column order) and of the collapsed rows. These were checked only through the query API, not in a browser.
- A non-empty Model source column live: no pod on the sandbox has a storageUri.
- A shared GPU (two pods on one UUID) in the assignment table: the rule logic covers it, but no test or live case did.

## Follow-up: tokens per client and the missing vLLM panels (15:05 UTC)

Merged `feat/gpu-usage-dashboard` d95752f first. Commits:
- 58fe1c2 rules: vLLM tokens per client, live (client:vllm_tokens:rate5m) and finalized hourly (client:vllm_tokens_v1:1h)
- b977b68 dashboards: tokens per client row; vLLM queue time, preemptions, prefix cache hit rate, finished reasons

### Rules
- `client:vllm_tokens:rate5m` (rules/dashboard.rules.yaml): `rate(vllm:{prompt,generation}_tokens_total[5m])`, summed by
  client, namespace, model_name, type. Client comes from `namespace:client:info` on the vLLM pod's namespace; a namespace
  unknown to kube-state-metrics gets `unattributed`. There is no per-user label.
- `client:vllm_tokens_v1:1h` (rules/hourly.rules.yaml, group gpu-hourly-v1): `increase(...[1h] offset 1m)` on the raw
  counters, with the same client join, gated by `and on () (minute() == 0)`. The labels are client, namespace,
  model_name and type.
  - The client is the attribution at the hour boundary.
  - The series is not gated on coverage. The dashboards read it together with the heartbeat.
  - The remote-write keep regex `client:.*_v1:1h` (config/prometheus-raw.yml) fully matches the new name, so it goes
    to Prometheus B.
- Tests:
  - hourly: a counter reset mid-hour (3000 + 2800 = 5800), a namespace with no client label (unattributed), and no
    sample at minute 1.
  - dashboard: per-client rate; a namespace with no client label and one unknown to kube-state-metrics, both
    unattributed; a counter reset, which gives a lower but positive rate (1.6/s, the restart minute is lost) and never
    a negative one.
- The existing `_v1` series and the alerts are unchanged.

### Panels (6 new, 89 in total)
- GPU clients, new row "Tokens per client":
  - tokens/s now by client, model and type (live);
  - tokens per hour (finalized, `last_over_time(...[1h] offset -59m)`, only hours with heartbeat >= 59/60);
  - a table of tokens in the range per client and model (finalized).
- Serving and platform, vLLM row:
  - new: queue time p50/p95/p99, preemptions/s, prefix cache hit rate;
  - "Request rate" renamed "Requests by finished reason", with repetition and length in orange (loop and truncation
    signals) and abort and error in red;
  - e2e p50/p95/p99 and prompt/generation tokens/s already existed and are kept;
  - all names are in `fixtures/vllm.prom`.

### Live (Grafana /api/ds/query, after deploy at 15:02 UTC, load running)
| Panel | Result |
|---|---|
| Tokens per second now by client and model | has data: demo-team, Qwen/Qwen2.5-0.5B-Instruct, ~5.4k prompt and ~3.7k generation tokens/s |
| Tokens per hour (finalized), Tokens in range (finalized) | empty-expected: the first `client:vllm_tokens_v1:1h` sample is written at 16:00 UTC (the 15:00 evaluation ran before the rule was deployed). The rule's ungated expression, run on prometheus-raw at 15:04, gives sane per-client, per-model totals (demo-team, both the old and the new served name across the pod restart) |
| Requests by finished reason | has data (stop, length, abort, error, repetition series present; only stop non-zero) |
| End-to-end latency p50/p95/p99 | has data (~1.7 / 4.5 / 4.9 s) |
| Tokens per second | has data |
| Queue time p50/p95/p99 | has data (~0.15 / 0.29 / 0.30 s) |
| Preemptions per second | has data (0) |
| Prefix cache hit rate | has data (~0.87) |

The 15:00 UTC finalized GPU hour now exists in Prometheus B (heartbeat 0.65). It is incomplete (coverage below 59/60,
because prometheus-raw restarted during the hour), so the per-client GPU-hour panels correctly leave it out. Coverage,
heartbeat age, hour completeness and missing hours show it. The first complete hour is expected at 16:00 UTC if
prometheus-raw is not restarted.

### Unverified
- `client:vllm_tokens_v1:1h` written live and remote-written to B: check after 16:00 UTC, for example
  `last_over_time(client:vllm_tokens_v1:1h[2h])` on prometheus-agg.
- The finalized token panels with real data (same time).

## Status at shutdown (2026-12-14)

### Task B: readable PromQL (done, committed, deployed)
- Commits 67c8771 (rules formatted, plain question above each rule), 4470a8b (panel queries formatted, plain help
  in every (i) tooltip), fbeaa9c (docs/promql-guide.md, generated by tools/gen-promql-guide.py, drift-checked in make check).
- Live: 89 panels with descriptions, 130 Prometheus targets queried with 0 errors, rules 32/32 health ok.

### Task C: Kueue (done, committed, deployed)
- Commit 5747553: scrape job `kueue` on Prometheus A (https, SA token, insecure_skip_verify for the self-signed
  cert, leader only), KSM CustomResourceState `ocpai_localqueue_info`, rules cluster_queue:client:info,
  client:kueue_gpu_{quota,reserved,admitted}:sum, client:kueue_pending_workloads:sum,
  client:kueue_gpu_reserved_not_busy:sum, client:gpu_quota_hours_v1:1h (+ rules/tests/kueue.test.yaml),
  row "Quota vs use (Kueue)" (5 panels) in GPU clients.
- Live: rules 39/39 ok, up{job="kueue"}=1, demo-team quota 1 / reserved 1 / admitted 1 / pending 1 / busy 0.
- Unverified: other Kueue versions, ClusterQueues shared by several namespaces or cohorts, API version
  (v1beta2 in ksm-crs.yaml).

### Task D: thresholds and correlation (NOT done, WIP commit, NOT deployed)
Done in the WIP commit:
- rules/capacity.rules.yaml (promtool check rules: SUCCESS, 31 rules): constants 0.8 / 0.9 / 0.3,
  helpers gpu:owner:info, client:gpu_busy_source:info, ratios (model allocated + busy, Kueue reserved,
  FB, KV, vLLM saturation, temperature/slowdown, clocks-event fault bits, Prometheus storage), alerts
  GpuModelCapacity, GpuFleetFullButIdle, KueueClientBlocked, KueueQuotaUsage, KueueQuotaIdle, GpuMemoryUsage
  (excludes only pods exporting vLLM KV metrics), VllmSaturated, VllmKvCacheUsage, GpuClockThrottle,
  GpuTemperature (warning suppressed when GpuClockThrottle fires), PrometheusStorage. Each warning has
  `unless` on its critical. Labels severity + layer, annotation dashboard.
- Covers coordinator items 1, 2 (rules only), 3 (PromQL part), d, e, g (for the new alerts).

Fails now: make check, test-manifests: "rules/capacity.rules.yaml not listed in
manifests/base/content/kustomization.yaml". No tests for capacity yet.

Left to do, in order:
1. List rules/capacity.rules.yaml in manifests/base/content/kustomization.yaml.
2. rules/tests/capacity.test.yaml: 75% no alert, 85% warning, 95% critical for each alert; inference pod
   without vLLM metrics still gets GpuMemoryUsage; missing Kueue gives no Kueue alert; throttle bits.
3. Overlay: add DCGM_FI_DEV_CLOCKS_EVENT_REASONS to manifests/overlays/dcgm-profiling/dcgm-metrics.csv
   (not in fixtures/dcgm.prom, so not exported today).
4. Storage inputs: KSM --resources add persistentvolumeclaims + RBAC list/watch; Prometheus A scrape job
   prometheus-agg:9090 keeping only the 3 prometheus_tsdb_* size metrics (B evaluates no rules).
5. rules/health.rules.yaml: node:gpu_maintenance:info (KSM node label allowlist
   nvidia.com/gpu-driver-upgrade-state + kube_node_spec_unschedulable), GpuDriverUpgradeStuck,
   KubeStateMetricsDown, PrometheusRemoteWriteFailing (samples_failed rate > 0 or samples_pending > 0;
   not the sent-timestamp lag, which is normal with hourly-only remote write), VllmMetricsMissing (Ready pod,
   up{job="vllm"}==0), KueueMetricsMissing (LocalQueues exist, kueue scrape down), KueueAdmittedPodPending
   (pod label kueue.x-k8s.io/cluster-queue-name, add to KSM pod label allowlist; names the non-Kueue GPU
   holder from gpu:assignment_info), Watchdog.
6. rules/alerts.rules.yaml: layer label + dashboard annotation on every alert; maintenance `unless on (node)`
   on DcgmExporterDown and GpuNodeWithoutMetrics; split GpuXidError into GpuXidApplication (13, 31, 43, 45,
   warning, owner labels) and GpuXidHardware (everything else, critical) over a recorded change-detected code;
   degraded label on ClientGpuIdle. Update rules/tests/alerts.test.yaml labels/annotations accordingly.
7. tools/check-alerts.py in make check: every alert has severity, layer, summary, description, dashboard.
8. Guide: add capacity + health to RULE_FILES with EXPLAIN entries, Thresholds table, inhibit_rules YAML,
   coverage matrix (7 layers x 5 columns), "By design vs real problem" table.
9. Dashboards: 80/90 steps on FB %, KV cache, temperature (as % of slowdown), GPU models allocated %,
   quota reserved %, new Prometheus storage stat.
10. make check, deploy server-side, check rules health ok (no waiting on `for:`), commit.

Exact next step: item 1, then item 2 (capacity tests), then run make check.

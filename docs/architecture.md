# Architecture and status

One namespace, `ai-infra-monitoring`. Cluster-wide monitoring is untouched. Related: [PromQL guide](promql-guide.md),
[install.md](install.md), [design doc](dev/superpowers/specs/2026-12-14-gpu-usage-dashboard-design.md).

## 1. Components and data flow

```mermaid
flowchart LR
  subgraph cluster["OpenShift cluster"]
    direction TB
    dcgm["dcgm-exporter<br/>(GPU Operator)<br/>per-GPU metrics"]
    vllm["vLLM pods<br/>KServe InferenceService"]
    llmd["llm-d<br/>vLLM engine + EPP router"]
    kueue["Kueue controller<br/>quota, admission"]
    litellm["LiteLLM gateway (optional)<br/>per key requests, 429s, spend"]
    ksm["kube-state-metrics<br/>(own instance)<br/>pods, nodes, namespaces,<br/>client label, requester"]
    loki[("LokiStack<br/>infrastructure + application")]
  end

  subgraph ns["namespace ai-infra-monitoring"]
    direction TB
    promA[("Prometheus A<br/>raw, 30 days<br/>all rules evaluated here")]
    promB[("Prometheus B<br/>finalized hourly, 180 days")]
    graf["Grafana<br/>behind oauth-proxy<br/>4 dashboards"]
  end

  am["Alertmanager<br/>(address is a parameter)"]

  dcgm -->|scrape 30s| promA
  vllm -->|scrape, vllm:* only| promA
  llmd -->|scrape, HTTPS + token| promA
  kueue -->|scrape, kept subset| promA
  litellm -->|scrape, kept subset + key| promA
  ksm -->|scrape| promA
  promA -->|remote write<br/>client:*_v1:1h and _v2:1h only| promB
  promA -->|alerts| am
  promB -->|alerts| am
  promA --> graf
  promB --> graf
  loki -->|read-only data source| graf
```

| Component | Role |
|-----------|------|
| Prometheus A | Scrapes everything, evaluates every rule. Raw data, 30 days. |
| Prometheus B | Gets only the finalized hourly per-client series (`client:*_v1:1h`, `client:*_v2:1h`) by remote write. Keeps 180 days. Evaluates only its watchdog and "finalized hour missing". |
| Grafana | Reads A, B and Loki. OpenShift: oauth-proxy, anyone who can `get` the `grafana` service gets in, others get 403. Kubernetes: `admin` login. |
| kube-state-metrics | Our own instance (allowlist for the `client` namespace label, `openshift.io/requester`, GPU node labels, Kueue LocalQueues). The platform one is not used. |

## 2. From a GPU to a client's GPU-hour

```mermaid
flowchart TB
  subgraph minute["Every minute (Prometheus A recording rules)"]
    direction TB
    g1["DCGM per GPU UUID:<br/>GR_ENGINE_ACTIVE (busy),<br/>SM_ACTIVE (efficiency), FB, power"]
    g2["GPU to pod<br/>(dcgm-exporter pod labels)"]
    g3["pod to namespace to client<br/>(kube-state-metrics)"]
    g4["gpu:assignment_info<br/>gpu:allocated:share<br/>gpu:busy:ratio"]
    g5["client:gpu_allocated:count<br/>client:gpu_busy:sum<br/>gpu:collection:up heartbeat"]
    g1 --> g4
    g2 --> g4
    g3 --> g4
    g4 --> g5
  end
  subgraph hour["At minute 0 of each UTC hour"]
    direction TB
    h1["sum_over_time(...[1h] offset 1m) / 60<br/>allocated, busy, idle GPU-hours,<br/>weighted efficiency, tokens<br/>(_v1 per client, _v2 per client and GPU model)"]
    h2{"collected in at least<br/>59 of 60 minutes, and all of the<br/>client's GPUs (of that model) counted?"}
    h3["client:gpu_hour_complete_v1:1h = 1<br/>(_v2: per client and model)"]
    h4["= 0: hour excluded from totals,<br/>shown as a gap, never as zero"]
    h1 --> h2
    h2 -->|yes| h3
    h2 -->|no| h4
  end
  g5 --> h1
  h3 --> rw["remote write to Prometheus B (180 days)"]
  h4 --> rw
  rw --> dash["GPU clients dashboard:<br/>per client totals, per client and GPU model<br/>totals, wasted GPU-hours per day in a chosen<br/>time zone, top wasters, coverage"]
```

Each hourly series exists twice:

- `client:*_v1:1h`: per client and workload type, all GPU models added together.
- `client:*_v2:1h`: same, plus `modelName`, so an L4 hour and a B300 hour are never summed. Starts on its deploy date.
- `_v1` keeps being written. Tokens and Kueue quota have no GPU model and stay `_v1` only.

Definitions are frozen. A change creates a new `_v` series; old series are never rewritten.

| Term | Meaning |
|------|---------|
| Allocated | GPU requests of running pods, joined by GPU UUID. A shared GPU is split between its pods. |
| Busy | `DCGM_FI_PROF_GR_ENGINE_ACTIVE`. Falls back to `GPU_UTIL` (`degraded="true"`) without profiling fields. |
| Idle GPU-hours | Allocated minus busy. |
| Efficiency | `DCGM_FI_PROF_SM_ACTIVE`, weighted by allocation. For depth only, never used to call something waste. |
| Complete hour | A collected at least 59 of 60 minutes and every GPU the client requested was counted. |
| Complete hour (`_v2`) | Same, per client and model. A requested GPU with no readable model counts against every model of the client. |
| GPU model | DCGM `modelName`. |

### Who is the client?

```mermaid
flowchart LR
  ns["namespace of the pod"] --> l{"label client= ?"}
  l -->|yes| c1["client = label value<br/>attribution_source = label"]
  l -->|no| r{"annotation<br/>openshift.io/requester ?"}
  r -->|yes| c2["client = requester<br/>attribution_source = requester"]
  r -->|no| c3["client = unattributed<br/>attribution_source = none<br/>NamespaceWithoutOwner alert"]
```

`tools/attribute-namespaces.sh` lists namespaces by source. With `--apply` it writes the `client` label from the requester.

## 3. Alerts: layers and correlation

74 alerts in 7 layers (72 on A, 2 on B). Each has `layer`, `severity`, a `dashboard` link and a `runbook_url` into
[runbooks.md](runbooks.md) (`tools/check-alerts.py` fails on a missing section).

| Layer | Count | Covers |
|-------|-------|--------|
| hardware | 15 | Xid, ECC, row remap, PCIe, NVLink, temperature, throttle, GPU missing, Fabric Manager |
| workload | 4 | application Xid, GPU memory, pod restarts |
| serving | 19 | queue, preemption, SLO burn (TTFT, inter-token), llm-d router, LiteLLM, MaaS, model server not ready, Llama Stack, Guardrails |
| scheduling | 6 | Kueue quota, wait, evictions, reserved not allocated, unschedulable GPU pod |
| accounting | 9 | client and workbench idle, unattributed, shared GPU, finalized hour missing |
| platform | 6 | capacity 80/90%, driver upgrade, maintenance too long, OpenShift AI component |
| monitoring | 15 | exporters down, rule failures, remote write, watchdogs A and B, backup age |

Rules the set follows:

- **Correlation lives in Alertmanager.** Inhibit rules ([list](promql-guide.md#alertmanager-inhibit-rules-recommended))
  match on the same GPU, node or pod, across layers. A suppressed alert stays in Prometheus and in the Start here
  table, below its cause. Only maintenance windows (`unless on (node) node:gpu_maintenance:info`) and
  warning-`unless`-critical are done inside rules. Serving SLO alerts are never inhibited; `related` names the upstream alerts.
- **By-design states never alert.** `GpuMemoryUsage` skips vLLM and llm-d pods (they preallocate). Remote-write
  relabel drops are not failures. Using your own Kueue quota is not blocked. Xids NVIDIA marks IGNORE (108, 147) never alert.
- **Absence is not health.** Missing data has its own alerts and its own dashboard text ("no data" is not "zero").
- Thresholds: 80% warning and 90% critical (`capacity:warning:ratio`, `capacity:critical:ratio`). SLO targets:
  `serving:slo:ratio` (99%), `serving:latency_slo:ratio` (95%).

## 4. Dashboards

Generated by `tools/gen-dashboards.py` (never edit by hand; `make check` fails on drift). All share annotations (new
Xid, node maintenance, firing criticals) and links that keep the time range.

| Dashboard | Data | Answers |
|-----------|------|---------|
| Start here (home) | A and B | One tile per alert layer, plus every firing alert sorted by layer then severity (root causes first). |
| GPU fleet | A | GPUs allocated and busy, capacity forecast per model (30-day linear projection, 80% / 90%), who holds each GPU, limits, temperature, power, NVLink, setup check. |
| GPU clients | B (finalized), A (live) | GPU-hours per client and per client and model (allocated, busy, idle, efficiency, coverage, gaps), wasted hours per day, top wasters, Kueue quota vs use, cost per client, idle cost, cost per million tokens. |
| Serving and platform | A and Loki | vLLM rate, TTFT, inter-token, queue, KV cache, tokens per client, llm-d router, component health, GPU and operator errors, Xid table. |

## 5. Repository layout

| Path | What |
|------|------|
| `manifests/base/` | Platform-neutral base. `params.env`: retention, storage, Loki. |
| `manifests/overlays/openshift/` | Base plus oauth-proxy, Route, service-ca, LokiStack CA. |
| `manifests/overlays/kubernetes/` | Base plus Grafana login, security contexts, `ingress.yaml`. |
| `manifests/overlays/dcgm-profiling/` | DCGM metrics CSV and ClusterPolicy patch (profiling, ECC, row remap, PCIe). |
| `manifests/overlays/agg-backup/` | Optional daily CSI snapshot of Prometheus B, newest 14 kept. |
| `charts/ai-infra-dashboard/` | Helm chart generated by `tools/gen-chart.py` (`make chart`). |
| `rules/` | Recording and alert rules; `rules/agg/` for B; `rules/tests/` promtool tests. |
| `dashboards/` | Generated Grafana JSON. |
| `tools/` | Generators, attribution helper, Loki preflight, alert linter. |
| `examples/` | Alertmanager, Kueue, demo model, llm-d, Loki, multi-GPU node. |
| `fixtures/` | Live metric dumps that tests check names against. |
| `scripts/build-package.sh` | Builds the air-gapped tarball with `.sha256` and digest-pinned `images.txt`. |

Change rules or dashboards in `rules/` or `tools/gen-dashboards.py`, then `make check`. `make package` builds the
tarball and chart; `make test-package` verifies them.

## 6. What was tested, and where

Sandbox: OpenShift 4.20 SNO on AWS, GPU Operator 26.7, dcgm-exporter 4.9, three GPU nodes (1x L4, 4x T4, 4x L4),
OpenShift AI 3.5.6 then 3.6.0-ea.2, Red Hat Kueue 1.5.1, Logging 6.6.3 with a demo LokiStack.

| Area | Result |
|------|--------|
| Install from the tarball, re-apply | Converges cleanly. |
| Per-GPU attribution | Correct with four clients on three nodes. |
| Finalized hours in B | Complete hours match; 2 minutes of A down marks the hour incomplete. |
| KServe vLLM and llm-d | 2,400 requests, all 200; router split evenly; tokens per client. |
| Alertmanager | Alerts and watchdog delivered to a test instance; inhibit rule checked. |
| Grafana access | Real OpenShift sign-in; token allowed 200, denied 403. |
| Loki | Every log panel returns data. |
| Rules | 126 rules on A, 0 errors; promtool covers firing and quiet cases. |

Not tested: [limitations.md](limitations.md).

## 7. Open items

1. Confirm the B300 NVLink5 counters on hardware ([day-one checklist](operations.md#day-one-checklist), step 11).

Stages 1 and 2 of the [best-practice gap analysis](dev/best-practices-gaps-2026-12-15.md) are done.

# Architecture and status

GPU usage per client on OpenShift AI: who holds which GPU, how much of it they use, what it costs in GPU-hours,
and whether the hardware, the serving stack and the scheduler are healthy. Everything runs in one namespace,
`ai-infra-monitoring`, and does not change cluster-wide monitoring. Design rationale:
[design doc](dev/superpowers/specs/2026-12-14-gpu-usage-dashboard-design.md); every rule: [PromQL guide](promql-guide.md);
install: [install.md](install.md).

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

- **Prometheus A** scrapes everything and evaluates every recording and alert rule. Raw data lives 30 days.
- **Prometheus B** receives only the finalized hourly per-client series (`client:*_v1:1h`, and `client:*_v2:1h` per GPU model) by remote write and keeps
  them 180 days. It is the long-term accounting record; it evaluates only its own watchdog and a "finalized hour
  missing" check.
- **Grafana** reads both Prometheus and Loki. On OpenShift, access goes through the oauth-proxy: any user who can
  `get` the `grafana` service in the namespace gets in, everyone else gets 403. On other Kubernetes, Grafana's own
  login (`admin`, Secret `grafana-admin`).
- **kube-state-metrics** is our own instance with an allowlist for the `client` namespace label, the
  `openshift.io/requester` annotation, GPU node labels and Kueue LocalQueues. The platform instance is not relied on.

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

Each hourly GPU-time series exists twice. `client:*_v1:1h` is per client and workload type and adds all GPU
models together. `client:*_v2:1h` (allocated, busy, busy degraded, idle, efficiency, coverage, complete, plus a
`_v2` heartbeat) has the same meaning plus `modelName`, so an L4 hour and a B300 hour are never summed. `_v2`
starts on its deploy date; `_v1` keeps being written, so the dashboard panels that need older history stay on
`_v1`. Tokens and Kueue quota have no GPU model and stay `_v1` only.

Definitions (frozen; a change creates a `_v2` series, old series are never rewritten):

| Term | Meaning |
|------|---------|
| Allocated | GPU requests of running pods, joined by GPU UUID. A GPU shared by several pods is split between them. |
| Busy | `DCGM_FI_PROF_GR_ENGINE_ACTIVE`. Falls back to `GPU_UTIL` (marked `degraded="true"`) on GPUs without profiling fields. |
| Idle GPU-hours | Allocated minus busy. |
| Efficiency | `DCGM_FI_PROF_SM_ACTIVE`, weighted by allocation. Shown for depth, never used to call something waste. |
| Complete hour | Prometheus A collected in at least 59 of 60 minutes and every GPU the client requested was counted. |
| Complete hour (`_v2`) | The same, per client and GPU model: only the GPUs of that model must be counted. A requested GPU whose model cannot be read (no DCGM series for its pod) counts against every model of the client. |
| GPU model | DCGM's `modelName` label of the GPU (as in `model:gpu_allocated:ratio`). |

### Who is the client?

```mermaid
flowchart LR
  ns["namespace of the pod"] --> l{"label client= ?"}
  l -->|yes| c1["client = label value<br/>attribution_source = label"]
  l -->|no| r{"annotation<br/>openshift.io/requester ?"}
  r -->|yes| c2["client = requester<br/>attribution_source = requester"]
  r -->|no| c3["client = unattributed<br/>attribution_source = none<br/>NamespaceWithoutOwner alert"]
```

`tools/attribute-namespaces.sh` lists namespaces by source and, only when asked, writes the `client` label from the
requester (dry run by default).

## 3. Alerts: layers and correlation

74 alerts in 7 layers (72 on Prometheus A, 2 on B). Each alert carries `layer`, `severity`, a `dashboard` link to the panel that explains it, and a `runbook_url` to
its section in [runbooks.md](runbooks.md) (`tools/check-alerts.py` fails if the section is missing).

```mermaid
flowchart TB
  hw["hardware (15)<br/>Xid, ECC, row remap, PCIe, NVLink,<br/>temperature, clock throttle,<br/>GPU missing, Fabric Manager"]
  wl["workload (4)<br/>application Xid, GPU memory,<br/>pod restarts"]
  sv["serving (19)<br/>queue, preemption, error budget burn,<br/>TTFT / inter-token SLO, llm-d router,<br/>LiteLLM spam, 429s, budget, backends,<br/>model server not ready, MaaS limits, errors, enforcers,<br/>Llama Stack and Guardrails not Ready"]
  sc["scheduling (6)<br/>Kueue quota, admission wait,<br/>evictions, reserved not allocated,<br/>GPU pod unschedulable"]
  ac["accounting (9)<br/>client idle, workbench idle, unattributed,<br/>shared GPU, finalized hour missing"]
  pl["platform (6)<br/>capacity 80/90%, driver upgrade,<br/>maintenance too long, OpenShift AI component"]
  mo["monitoring (15)<br/>exporters down, LiteLLM scrape, rule failures,<br/>remote write, watchdogs A and B,<br/>backup age"]

  mo -.->|"collector down: inhibits alerts<br/>that need its data (same node/target)"| hw
  mo -.-> ac
  hw -.->|"critical throttle inhibits<br/>temperature (same GPU)"| hw
  hw -.->|"broken GPU inhibits its pod's restarts,<br/>missing metrics, queue (same pod)"| wl
  hw -.-> sv
  hw -.->|"lost GPU or fabric inhibits NVLink errors,<br/>GPU missing from metrics (same node)"| hw
  hw --- wl
  wl --- sv
  sv --- sc
  sc --- ac
  ac --- pl
```

Rules the alert set follows:

- **Correlation is in Alertmanager, never hidden.** Inhibit rules ([recommended list](promql-guide.md#alertmanager-inhibit-rules-recommended))
  match on the same GPU, node or pod, also across layers (a broken GPU quiets its pod's restarts and queue), so a
  suppressed alert is still in Prometheus and in the Start here alert table, sorted below its cause. Two things are
  done inside rules by design: maintenance windows (`unless on (node) node:gpu_maintenance:info`, shown as an
  annotation on every dashboard) and warning `unless` critical of one alert. Nothing disappears silently. Serving SLO
  alerts are never inhibited (client impact, another owner); their `related` annotation names the upstream alerts.
- **By-design states never alert.** vLLM preallocates GPU memory, so `GpuMemoryUsage` skips vLLM and llm-d pods;
  remote-write relabel drops are not failures; a team using its own Kueue quota (or borrowing within its limit)
  is not blocked; Xids NVIDIA marks IGNORE (108, 147) never alert.
- **Absence is not health.** Missing data has its own alerts (exporter down, GPU missing from metrics, serving pod
  without metrics, finalized hour missing) and its own dashboard text ("no data" differs from "zero").
- Thresholds 80% (warning) and 90% (critical) are one recording rule each (`capacity:warning:ratio`,
  `capacity:critical:ratio`); SLO targets are `serving:slo:ratio` (99%) and `serving:latency_slo:ratio` (95%).

## 4. Dashboards

All generated by `tools/gen-dashboards.py` (never edited by hand; `make check` fails if the JSON drifts). Every
dashboard shows the same annotations (new Xid, GPU node maintenance, firing critical alerts) and links between them
(user, pod, GPU, node, model keep the time range).

| Dashboard | Data | Answers |
|-----------|------|---------|
| Start here (Grafana home) | Prometheus A and B | One tile per alert layer (OK / Warning / Critical from firing alerts, plus one key number) and every firing alert sorted by layer (`layer:rank:info`) then severity: root causes first. |
| GPU fleet | Prometheus A | How many GPUs, how many allocated and busy, capacity forecast per GPU model (allocated share, 30-day linear projection from Prometheus A, 80% / 90% levels; GPU counts are not sent to B), who holds each GPU (user, namespace, pod, model), per-model limits, temperature, power, NVLink bandwidth and errors, a setup check for GPU nodes without data. |
| GPU clients | Prometheus B (finalized) and A (live) | GPU-hours per client (and per client and GPU model, from `_v2`): allocated, busy, idle, efficiency, coverage, hours with gaps, wasted GPU-hours per day in a local time zone, top wasting teams, Kueue quota vs use; cost per client, idle cost and cost per million tokens (prompt + output) from a price per GPU-hour variable. |
| Serving and platform | Prometheus A and Loki | vLLM request rate, latency (TTFT, inter-token, end-to-end), queue, KV cache, tokens per client; llm-d router; platform component health; GPU and operator errors with a table of what the Xid codes mean. |

## 5. Repository layout

| Path | What |
|------|------|
| `manifests/base/` | Platform-neutral base: namespace, Prometheus A and B, kube-state-metrics, Grafana, rules and dashboards, RBAC, NetworkPolicy, Services. `params.env` holds retention, storage and Loki settings. |
| `manifests/overlays/openshift/` | Base plus oauth-proxy sign-in, Route, service-ca certificate and CA for LokiStack. |
| `manifests/overlays/kubernetes/` | Base plus Grafana login (Secret `grafana-admin`), pod security contexts, and `ingress.yaml` for `--ingress-host`. |
| `manifests/overlays/dcgm-profiling/` | DCGM metrics CSV and ClusterPolicy patch that enable profiling, ECC, row remap and PCIe fields. |
| `manifests/overlays/agg-backup/` | Optional add-on next to a platform overlay: a daily CSI VolumeSnapshot of Prometheus B's volume, keeping the newest 14. |
| `charts/ai-infra-dashboard/` | Helm chart generated from the overlays by `tools/gen-chart.py` (`make chart`); `tests/check-chart.sh` keeps it equal to the kustomize render. |
| `rules/` | Recording and alert rules by concern; `rules/agg/` for Prometheus B; `rules/tests/` promtool unit tests. |
| `dashboards/` | Generated Grafana JSON. |
| `tools/` | Dashboard and guide generators, namespace attribution helper, Loki preflight, alert linter. |
| `examples/` | Tested examples: Alertmanager, Kueue, demo model, llm-d (OpenShift AI 3.5.6 and 3.6), Loki, multi-GPU node. |
| `fixtures/` | Metric dumps captured live (DCGM, vLLM, llm-d) that tests and generators check names against. |
| `scripts/build-package.sh` | Builds the air-gapped tarball from `git archive HEAD` with a `.sha256` and a digest-pinned `images.txt`. |

Checks: `make check` runs promtool on every rule and test, kustomize builds, the Helm chart against them, dashboard and guide drift checks,
fixture name checks and the doc link check. To change rules or dashboards, edit `rules/` or `tools/gen-dashboards.py`,
then `make check`. `make package` builds the tarball and the chart `.tgz`; `make test-package` verifies them.

## 6. What was tested, and where

Sandbox: OpenShift 4.20 SNO on AWS, GPU Operator 26.7, dcgm-exporter 4.9, three GPU nodes (1x L4, 4x T4, 4x L4),
OpenShift AI 3.5.6 then 3.6.0-ea.2, Red Hat Kueue 1.5.1, Logging 6.6.3 with a demo LokiStack.

| Area | Result |
|------|--------|
| Install from the tarball, re-apply | Converges cleanly. |
| Per-GPU attribution | Correct with four clients at once on three nodes (inference, training jobs, idle pod, llm-d). |
| Finalized hours in Prometheus B | Complete hours match; an hour with Prometheus A down for 2 minutes is marked incomplete. |
| KServe vLLM and llm-d | Requests through the Gateway and the llm-d router (2,400 requests, all 200); router split evenly; tokens per client. |
| Alertmanager | Alerts and the watchdog delivered to a test Alertmanager; inhibit rule checked with synthetic alerts. |
| Grafana access | Real browser sign-in through OpenShift; token allowed 200, denied 403. |
| Loki | Every log panel returns data on the sandbox LokiStack. |
| Rules | 126 rules on Prometheus A, 0 evaluation errors; promtool tests cover firing and by-design quiet cases. |

Not tested: see [limitations.md](limitations.md).

## 7. Open items

1. Confirm the B300 NVLink5 counters on hardware ([day-one checklist](operations.md#day-one-checklist), step 11).

Stages 1 and 2 of the [best-practice gap analysis](dev/best-practices-gaps-2026-12-15.md) are done.

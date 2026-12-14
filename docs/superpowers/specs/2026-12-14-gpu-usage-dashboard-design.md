# GPU usage accounting and dashboards for OpenShift AI: design

Date: 2026-12-14. Status: draft v2, awaiting approval.

## Intent and why

The DevOps team needs to see, per client, how much of the GPU capacity a client was given is actually used, keep that history, and be alerted when a client leaves allocated GPUs idle. Management uses the same numbers to decide budgets ("really important for higher ranks, and also for us to calculate the budgets").

Source: the team's tracker issue, in short:
- research how to get live metrics of the real usage of each GPU card;
- research existing products that expose GPU usage metrics;
- plan and deploy how to index and store the data, then build a visualisation dashboard (1 month retention for all data, 6 months only for finalized numbers);
- optional: alert when clients do not use their resources at full capacity.

**Client = an OpenShift user** who logs in to the platform. One client can own several namespaces.

Audience: DevOps. The dashboard answers "what is wasted, what is failing, who should we talk to", not "how is my model doing".

## Goals

- Real GPU usage per card, per node and per GPU model, using the DCGM profiling fields and not only the coarse `DCGM_FI_DEV_GPU_UTIL`.
- Usage vs allocation per client, so idle allocated GPU is visible and can be priced.
- Layered dashboards: hardware and nodes, GPU by model, platform operators, vLLM serving, llm-d routing, client accountability and budget, and one overview that ties them together.
- Retention: all raw data 30 days; finalized per-client aggregates 180 days.
- Alerts for allocated-but-idle GPU per client.
- Everything shipped as one file that can be carried into the closed network and installed there.

## Non-goals (version 1)

- Hardware other than NVIDIA.
- GPU sharing (MIG, time-slicing, MPS). The requester confirmed it is not used. The design depends on this: one GPU belongs to one pod at a time. A rule alerts if the assumption breaks (see Alerts).
- Per-client access control on the dashboards (the audience is DevOps only).
- Money: dashboards report GPU-hours and utilisation; converting to currency belongs to whoever owns the budget.
- Building a log pipeline. Kernel and operator logs are in scope for reading (see "Logs and kernel errors"), but the package only reads from the existing Loki. It does not install a collector or change how logs get into Loki.
- Changing the cluster-wide monitoring configuration.

## Anti-goals (a failure even if it works)

- A dashboard that shows `GPU_UTIL` as "usage" and hides that a GPU can be busy but barely computing.
- Usage that silently disappears because a namespace has no owner. It must appear as an explicit "unattributed" client.
- Data dropped at a retention boundary without anyone noticing, or finalized numbers that change after they were published.
- Anything that needs the internet at install or run time.

## Constraints

- Target network has no internet. Every image must be listed for mirroring and pinned (digest where possible).
- The hardware is mixed and changes over time. Today it includes NVIDIA L40, RTX 6000 (exact variant not stated) and B300, but no model list may be written into the dashboards or rules: hardware is discovered (see "Dynamic hardware discovery").
- The requester states that drivers and operators on the target are at the latest versions, so current GPUs are expected to be supported. Even so, `DCGM_FI_PROF_*` availability is not assumed per model: it is checked per GPU at query time. Where a GPU has no profiling series, its number falls back to `GPU_UTIL` and is marked "degraded", so it is never mistaken for the real measure.
- Development and testing happen on a sandbox: OpenShift 4.20, one node with one NVIDIA L4, GPU Operator and DCGM exporter running, no model deployed yet, user-workload monitoring off. It can show whether profiling fields work on an L-class card, but not on the target models.
- The requester states OpenShift AI 3.4.2; the sandbox runs 3.5.6. vLLM and llm-d metric names may differ. Only 3.5.6 can be tested here.
- Installation needs cluster-admin. The package must not change cluster-wide monitoring settings.

## Approaches considered

1. **Two Prometheus instances (chosen).** One keeps raw data 30 days and evaluates recording rules; a second keeps only the per-client aggregates 180 days. No object storage needed, PromQL everywhere, few images.
2. **Thanos with per-resolution retention.** Fits the retention rule directly, but needs S3-compatible storage and several more components, and downsampled averages are not the same as finalized per-client numbers.
3. **Existing platform in the network.** The network has Loki, a log store: no PromQL, no recording rules, no metric alerting. Rejected as the metrics store.

Decision: approach 1, confirmed by the requester.

## Design

### Layers

1. **Collect.** DCGM exporter (deployed by the GPU Operator; profiling fields may need enabling in its metrics configuration), vLLM metrics from model pods, llm-d scheduler metrics, namespace metadata from a kube-state-metrics instance shipped in the package, node and operator health.
2. **Store.** Prometheus A (raw, 30 days) and Prometheus B (aggregates only, 180 days) in their own namespace.
3. **Visualise.** Grafana with both as data sources; dashboards as JSON files.
4. **Alert.** Prometheus rules, sent to an Alertmanager whose address is a parameter.

### Dynamic hardware discovery

Requirement from the requester: the dashboards follow whatever hardware exists, by hardware type and by server name and contents, with no fixed list.

- **Inventory comes from the cluster, not from the package.** Per node: name, instance type, CPU, memory, GPU model, GPU count and GPU memory. Sources: DCGM series (model name, host, GPU UUID, memory) and node labels that the GPU Operator and Node Feature Discovery already set. kube-state-metrics is run with an allowlist for those node labels.
- **Dashboards use variables filled from the data** (model, node, GPU), so a new node or a new GPU model shows up without editing a dashboard. The hardware dashboards are built from these variables, with panels grouped by model and by node.
- **Limits come from metrics, not from a table of models.** Power limit, memory size and slowdown temperature are read from DCGM per GPU. Panels such as "percent of power limit" and "percent of memory" use them.
- **Profiling support is decided per GPU**, in the recording rules: the profiling series is used when it exists for that GPU, otherwise `GPU_UTIL` with the degraded marker. A GPU model that is added later needs no change.
- **A hardware inventory dashboard** lists every node with its GPUs and flags nodes that have GPUs but no DCGM data.
- Non-NVIDIA hardware remains out of scope (see Non-goals); a node without NVIDIA GPUs appears in the node dashboards but not in the GPU ones.

### Attributing usage to a client

How namespaces get an owner today is not known, and usernames may contain characters that Kubernetes label values do not allow (for example `@`). So attribution is a chain, and the dashboards show which link was used:

1. `client` namespace label, if set. Label-safe values only.
2. else the `openshift.io/requester` namespace annotation (who created the project). Annotation values can hold any username, so this works for email-style names.
3. else `client="unattributed"`.

A series `attribution_source` (label, requester, none) is exported so a data-quality panel shows how much usage rests on each link. Requester is unreliable for projects created by admins or service accounts and for shared projects, so the package includes a helper that lists namespaces by attribution source and, only when asked, writes the `client` label from the annotation (dry-run by default). This is the day-one backfill step.

kube-state-metrics (own instance, restricted to namespaces and pods) is run with an allowlist for the `client` label and the requester annotation; the platform instance is not relied on.
It also reads PersistentVolumeClaims and, through CustomResourceState, Kueue LocalQueues (`ocpai_localqueue_info`, the namespace to ClusterQueue mapping); Kueue is optional, and without it the quota series are simply empty.

Recording rules join GPU metrics (which carry `namespace` and `pod`) to this ownership data.

### What "used" means (frozen definition)

My call, to be confirmed before the first budget numbers are published:
- **Busy** = `DCGM_FI_PROF_GR_ENGINE_ACTIVE`, the fraction of time the GPU engine was active. This is the budget number. It does not mislead on memory-bound vLLM decoding, where SM active can look low on a healthy, loaded pod.
- **Efficiency** = `DCGM_FI_PROF_SM_ACTIVE` (and tensor active), shown next to it for depth. It is never used to call something waste.
- **Allocated** = GPU requests of running pods, joined by GPU UUID.
- **Idle GPU-hours** = allocated hours minus busy hours.
- The same rule applies to notebooks, training and inference pods in version 1. Workload type (workbench, inference, other, taken from pod labels) is a dimension so the team can see which kind of workload the idle time belongs to.
- If a model has no profiling fields, busy falls back to `GPU_UTIL` and is marked degraded.
- The finalized series carry a definition version in their name. A change of definition creates a new series, it never rewrites old ones.

### Retention and finalized numbers

My reading: finalized numbers are **hourly per-client aggregates** (allocated GPU-hours, busy GPU-hours, idle GPU-hours, average efficiency) aligned to UTC hours and computed once. Daily and local-time-zone daily numbers are derived from the hourly series at query time, so the day boundary can follow local time without storing a second copy. Prometheus A evaluates the rules; Prometheus B pulls only these series and keeps them 180 days. Raw series are never copied to B.

An hour in which Prometheus A was not available is marked incomplete in the finalized series and is not shown as a normal value.

Prometheus B holds the only copy of the 180-day record. The package documents backup of its volume (snapshot or export) as an install step to be done with the storage class of the target.

### Dashboards (Grafana JSON, three dashboards in folder "GPU usage")

All three are generated by `tools/gen-dashboards.py`. Repeated or long expressions are recording rules in `rules/dashboard.rules.yaml` (group `gpu-dashboard`, display only, never read by the finalized series).

- **GPU fleet** (`gpu-fleet`): model, node and GPU variables from the data. Fleet stats (GPUs, allocated, busy, idle allocated, power, XID), a table of who holds each GPU (user, attribution source, namespace, pod, InferenceService or notebook, vLLM served model, busy, FB used), a per-model row with limits, per-GPU busy, efficiency, FB, power vs limit and temperature vs slowdown, and a collapsed inventory row that flags GPU nodes without DCGM data.
- **GPU clients** (`gpu-clients`): finalized hourly numbers from Prometheus B (fleet and per client allocated, busy, idle and efficiency hours, coverage, missing hours from the heartbeat, age of the newest finalized hour, top idle clients, daily and hourly trends) and live attribution from Prometheus A (GPU assignments per user, allocated and busy per client, attribution source, workload type, unattributed GPUs).
- **Serving and platform** (`serving-platform`): collapsed rows for vLLM (request rate, running vs waiting, time to first token, time between tokens, end-to-end latency, tokens, queue, KV cache), llm-d (router rate, latency, ready endpoints), platform health (component pod readiness, scrape targets, restarts) and kernel and operator errors from Loki.

### Alerts

- Client has allocated GPU and busy is below a threshold for a duration. Threshold and duration are configuration; defaults are placeholders that need a decision from the team.
- Assumption broken: more than one pod mapped to the same GPU (sharing detected), so attribution is not valid.
- Collector problems: DCGM exporter down, a GPU node with no metrics, namespaces without an owner.
- Alerts go to an Alertmanager address given as a parameter. If none is reachable at install, the rules are still installed and the wiring is documented.

### Logs and kernel errors

Requirement from the requester: kernel errors and logs from the servers and from the operators, for everything relevant.

- **Source:** the existing Loki, added to Grafana as a read-only data source. URL, tenant and credentials are parameters. Log retention belongs to Loki, not to this package.
- **Kernel and node logs to surface** (my proposed list, please add to it): NVIDIA driver errors (`NVRM`, Xid codes), GPU fell off the bus, ECC and uncorrectable memory errors, PCIe errors, thermal and power throttling, out-of-memory kills, and disk or filesystem errors on GPU nodes.
- **Operator and component logs:** GPU Operator components (driver, device plugin, DCGM exporter, validator), Node Feature Discovery, the OpenShift AI operator and its serving components (KServe, llm-d scheduler, vLLM pods). Namespaces are parameters with defaults to be checked against the target.
- **Dashboard "GPU, kernel and operator errors":** error counts over time by node and by type, a table of the latest errors with node and GPU, and an operator log view filtered by severity. It shares the node variable and the time range with the GPU dashboards so a utilisation drop can be read next to the error that caused it. Linking an error to a specific GPU uses the PCI address in the log line and in the DCGM labels (to be verified).
- **Xid codes** are shown with a short meaning from a small lookup table taken from NVIDIA documentation (to be verified, not complete).
- **Alerts:** Xid and other GPU health alerts are metric-based, from DCGM, so they work even when logs are missing. Log-based alert rules are added only if the Loki in the target has a ruler, as a parameter.
- **Honesty about gaps:** a panel shows "no logs found" differently from "no errors", so missing log forwarding is not mistaken for a healthy node.

### Package

One tarball, for example `ai-infra-dashboard-<version>.tar.gz`:
- `manifests/`: kustomize base with namespace, both Prometheus instances (with storage claims), kube-state-metrics, Grafana, data sources, rules, RBAC;
- `dashboards/`: the JSON files, also generated into ConfigMaps by kustomize;
- `tools/`: the namespace attribution helper;
- `images.txt`: every image needed, for mirroring;
- `README`: install in a few commands, how to label namespaces, how to change thresholds, retention and the Alertmanager address, how to back up Prometheus B.

### Verification

- `promtool check rules` and `promtool test rules` with unit tests for the aggregation, attribution and alert rules.
- `kustomize build` and a server-side dry-run apply on the sandbox.
- Dashboard JSON validated, then loaded in Grafana on the sandbox and checked against real DCGM data from the L4.
- A short list of what was not verified: L40, RTX 6000 and B300 behaviour, 3.4.2 metric names, real Alertmanager routing, real username formats.

## Decisions

Made by the requester: layered dashboards; client = OpenShift user with several namespaces; the retention rule; two-Prometheus approach; a single file for a closed network; target network has Loki; hardware is discovered dynamically by type, node name and contents, with no fixed model list (today L40, RTX 6000 and B300); drivers and operators on the target are the latest versions; no GPU sharing.

Not known to the requester: how namespaces get an owner today and what usernames look like. Handled by the attribution chain above.

My calls (please check): the definition of busy, efficiency and idle, and that it applies to all workload types in version 1; hourly UTC finalized numbers with the daily view derived at query time; attribution chain label, requester, unattributed, with a backfill helper; own kube-state-metrics; "degraded" fallback to `GPU_UTIL`; incomplete hours are marked and never shown as normal; backup documented and not automated; Alertmanager address as a parameter; own namespace and own Prometheus instances; Grafana as the UI; kernel and operator logs read from the existing Loki through a read-only data source (the list of errors and namespaces above); GPU health alerts come from metrics, log-based alerts only if Loki has a ruler.

Not known to the requester: how logs get into Loki today and which log types and node journals it holds. My calls: assume OpenShift Logging with a LokiStack (infrastructure and application tenants, labels such as `kubernetes_namespace_name` and `log_type`); keep every LogQL label name and tenant a parameter; add a preflight script in the package that asks Loki which labels, tenants and node journals exist and prints what is missing. If kernel messages are not forwarded, the log panels say "no logs found" until the team forwards them; the package does not change log forwarding.

## Left to the builder

- How the two Prometheus instances are deployed (plain StatefulSets with Kubernetes service discovery, or the Cluster Observability Operator if installed in the target). Default: no dependency on any extra operator.
- Storage sizing: derive volume sizes from GPU count, series per GPU and scrape interval; make them parameters.
- Exact rule design so hourly numbers are aligned to the UTC hour and never change once written.
- Which Grafana image and how users log in (OpenShift login preferred).
- Which metric names exist for vLLM and llm-d on the tested version, and how model pods are discovered for scraping.
- Whether the DCGM exporter configuration needs the profiling fields enabled, which fields each target model supports, and how to ship that change safely.

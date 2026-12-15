# GPU Usage Accounting and Dashboards Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship one offline-installable tarball that measures per-client GPU usage on OpenShift AI, keeps 30 days raw and 180 days of finalized hourly numbers, shows layered Grafana dashboards, and alerts on idle allocated GPU.

**Architecture:** Prometheus A (raw, 30d) scrapes DCGM, kube-state-metrics, vLLM and llm-d, evaluates recording and alert rules, and remote-writes only the finalized hourly series to Prometheus B (180d). Grafana reads A, B and the existing Loki. Everything is plain kustomize manifests, rule files and dashboard JSON, with no extra operator.

**Tech Stack:** kustomize, Prometheus (`promtool`), kube-state-metrics, Grafana, Loki (read-only), bash, `jq`, `oc`.

**Spec:** `docs/dev/superpowers/specs/2026-12-14-gpu-usage-dashboard-design.md`

## Global Constraints

- Retention: raw data 30 days (Prometheus A); finalized per-client aggregates 180 days (Prometheus B).
- Closed network: no internet at install or run time; every image listed in `images.txt` and pinned by digest where possible.
- NVIDIA only. No GPU sharing (MIG, time-slicing, MPS): one GPU, one pod.
- "Busy" = `DCGM_FI_PROF_GR_ENGINE_ACTIVE`; "efficiency" = `DCGM_FI_PROF_SM_ACTIVE`; never call efficiency waste. Fallback `DCGM_FI_DEV_GPU_UTIL / 100` carries `degraded="true"`.
- Finalized series are hourly, UTC-aligned, and named with the suffix `_v1`; a change of definition creates new names, never rewrites old series.
- Attribution chain: namespace label `client`, else annotation `openshift.io/requester`, else `client="unattributed"`.
- No hardware model list in any rule or dashboard; hardware comes from metrics and node labels.
- The package must not change cluster-wide monitoring settings. Install needs cluster-admin.
- Alertmanager address, Loki URL, tenant and LogQL label names are parameters.
- Live checks run on the sandbox cluster (OpenShift 4.20, one L4) through the bastion; other GPU models, 3.4.2 metric names and real Alertmanager routing are not testable there.

## Review Focus

1. Username that is an email: label value impossible, annotation `a@b.com` must still attribute (Task 5).
2. A GPU with no profiling series must fall back to `GPU_UTIL` marked degraded, without double counting (Task 5).
3. Two pods mapped to the same GPU UUID (sharing assumption broken) must alert and not double-count allocated hours (Task 7).
4. Prometheus A restarted mid-hour: that hour is marked incomplete, never reported as zero busy (Task 6).
5. A new node or GPU model appears: dashboards show it with no edit; no model name hard-coded (Task 9).

---

## File Structure

```
Makefile                         check, test-rules, test-manifests, test-dashboards, package
tools/sandbox.sh                 run oc on the sandbox through the bastion
tools/operators.sh               list / update operators on the sandbox
tools/capture-dcgm.sh            save real DCGM and kube-state-metrics samples to fixtures/
tools/attribute-namespaces.sh    attribution report and optional label backfill
tools/loki-preflight.sh          ask Loki which labels, tenants and journals exist
fixtures/                        real captured samples (dcgm.prom, ksm.prom)
manifests/base/                  namespace, rbac, ksm, prometheus-raw, prometheus-agg, grafana, datasources
manifests/overlays/dcgm-profiling/  optional: enable profiling fields in the DCGM exporter
rules/attribution.rules.yaml     ownership and per-GPU busy / efficiency / allocation series
rules/hourly.rules.yaml          finalized hourly per-client series (_v1)
rules/alerts.rules.yaml          idle, sharing, collector and GPU health alerts
rules/tests/*.test.yaml          promtool unit tests
dashboards/*.json                one file per layer
scripts/build-package.sh         builds the tarball and images.txt
README.md
```

---

### Task 1: Repository and test harness

**Files:** Create `Makefile`, `README.md` (stub), `.gitignore`; run `git init` in `ai-infra-dashboard/` (own repository).

**Interfaces:** Produces `make check` = `check-tools test-rules test-manifests test-dashboards`; each target exits non-zero on failure.

- [ ] **Step 1:** Write `make check-tools`, failing when any of `promtool`, `kubectl` (for `kubectl kustomize`), `jq`, `shellcheck` is missing. Run `make check-tools`; expected: FAIL listing what is missing.
- [ ] **Step 2:** Install the missing tools locally (Homebrew), rerun; expected: PASS.
- [ ] **Step 3:** Commit.

### Task 2: Sandbox access and operator update

**Files:** Create `tools/sandbox.sh`, `tools/operators.sh`, `docs/dev/sandbox-versions.md`.

**Interfaces:** Produces `tools/sandbox.sh <oc args...>`: runs `oc <args>` on the bastion over SSH with key auth (`BASTION` env, default `lab-user@bastion.22w5c.sandbox5154.opentlc.com`); exits non-zero if SSH or `oc` fails. Produces `tools/operators.sh list|update`.

- [ ] **Step 1:** The user installs their SSH key once (`ssh-copy-id`); the agent never types the password. Write `sandbox.sh`; run `tools/sandbox.sh get nodes`; expected: the single node, `Ready`.
- [ ] **Step 2:** `operators.sh list`, read-only: for every Subscription print current CSV, channel, and the default channel and head version from its PackageManifest. Run it; expected: a table the user can read.
- [ ] **Step 3:** `operators.sh update`: for each Subscription move to the PackageManifest default channel when it differs, then approve pending InstallPlans. Ask for confirmation before it runs the first time. It may restart GPU driver pods on the single node; acceptable on the sandbox.
- [ ] **Step 4:** Run `update`, wait, then `operators.sh list`; expected: every CSV `Succeeded` and at head version. Record versions in `docs/dev/sandbox-versions.md` (note whether OpenShift AI still differs from the 3.4.2 target).
- [ ] **Step 5:** Commit.

### Task 3: Real metric fixtures from the sandbox

**Files:** Create `tools/capture-dcgm.sh`, `fixtures/dcgm.prom`, `fixtures/ksm.prom` (ksm captured in Task 4), `manifests/overlays/dcgm-profiling/` (only if needed), `tests/check-fixtures.sh`.

**Interfaces:** Produces fixtures that later tests copy label sets from. Settles three open facts: exact XID metric name (docs disagree between `DCGM_FI_DEV_XID_ERRORS` and a singular form), the DCGM label spelling (`Hostname` vs `hostname`), and whether `DCGM_FI_PROF_GR_ENGINE_ACTIVE` and `DCGM_FI_PROF_SM_ACTIVE` exist on the L4.

- [ ] **Step 1:** Write `tests/check-fixtures.sh` asserting `fixtures/dcgm.prom` contains `DCGM_FI_PROF_GR_ENGINE_ACTIVE`, `DCGM_FI_PROF_SM_ACTIVE`, `DCGM_FI_DEV_GPU_UTIL` and labels `UUID`, `modelName`, `pci_bus_id`, plus `namespace` and `pod` on a series for a running GPU pod. Run it; expected: FAIL (no fixture).
- [ ] **Step 2:** `capture-dcgm.sh`: curl the dcgm-exporter metrics endpoint from inside the cluster via `sandbox.sh`, save to `fixtures/dcgm.prom`. A GPU test pod must be running so `namespace`/`pod` appear (any pod requesting `nvidia.com/gpu: 1`).
- [ ] **Step 3:** If profiling fields are missing, add the overlay `manifests/overlays/dcgm-profiling/` (a metrics ConfigMap enabling the profiling fields, referenced from the GPU Operator ClusterPolicy), apply it, recapture.
- [ ] **Step 4:** Run `tests/check-fixtures.sh`; expected: PASS. Write the confirmed XID metric name and label spelling at the top of `rules/attribution.rules.yaml` as a comment for later tasks.
- [ ] **Step 5:** Commit.

### Task 4: Core manifests deployed on the sandbox

**Files:** Create `manifests/base/{kustomization,namespace,rbac,kube-state-metrics,prometheus-raw,prometheus-agg,grafana,datasources}.yaml`.

**Interfaces:** Namespace `ai-infra-monitoring`. Services `prometheus-raw:9090` (retention `30d`), `prometheus-agg:9090` (retention `180d`, `--web.enable-remote-write-receiver`), `grafana:3000`, `kube-state-metrics:8080`. kube-state-metrics runs with `--resources=namespaces,pods,nodes` and allowlists `--metric-labels-allowlist=namespaces=[client],nodes=[nvidia.com/gpu.product,nvidia.com/gpu.count,nvidia.com/gpu.memory,node.kubernetes.io/instance-type]` and `--metric-annotations-allowlist=namespaces=[openshift.io/requester]`. Prometheus A scrapes DCGM, kube-state-metrics, and pods labelled for vLLM/llm-d by Kubernetes service discovery; remote-writes with `write_relabel_configs` keeping only `client:.*_v1:1h`. Retention, storage size and Alertmanager address are kustomize parameters.

- [ ] **Step 1:** Test: `make test-manifests` runs `kubectl kustomize manifests/base`, `promtool check config` on both rendered configs, and fails on any image without a digest or tag in `images.txt` input. Run; expected: FAIL (no manifests).
- [ ] **Step 2:** Write the manifests (plain StatefulSets, no operator dependency).
- [ ] **Step 3:** `make test-manifests` passes; then `tools/sandbox.sh apply --dry-run=server -k` equivalent passes on the sandbox.
- [ ] **Step 4:** Deploy to the sandbox; expected: all pods Running, Prometheus A targets for DCGM and kube-state-metrics `up`.
- [ ] **Step 5:** Capture `fixtures/ksm.prom`; settle the real label names for namespace labels and the requester annotation (the docs show `label_<name>` and `annotation_<name>` forms inconsistently). Commit.

### Task 5: Attribution and per-GPU series

**Files:** Create `rules/attribution.rules.yaml`, `rules/tests/attribution.test.yaml`.

**Interfaces:** Produces recording rules (names fixed):
- `namespace:client:info{namespace, client, attribution_source}` value 1; `attribution_source` is `label`, `requester` or `none`.
- `gpu:busy:ratio{UUID, modelName, Hostname, namespace, pod, degraded}` 0..1, from the profiling series or `GPU_UTIL/100` with `degraded="true"`.
- `gpu:efficiency:ratio{UUID, namespace, pod}` from `DCGM_FI_PROF_SM_ACTIVE`.
- `client:gpu_allocated:count{client, workload_type}` from GPU requests of running pods.

- [ ] **Step 1:** Write `promtool` tests with fixture-derived series: `test_label_wins_over_requester`, `test_requester_email_attributes` (annotation `a@b.com` gives `client="a@b.com"`, source `requester`), `test_unlabelled_namespace_is_unattributed`, `test_missing_profiling_falls_back_degraded`, `test_profiling_present_not_degraded`. Run `make test-rules`; expected: FAIL.
- [ ] **Step 2:** Implement the rules until the tests pass.
- [ ] **Step 3:** Load on Prometheus A; query on the sandbox and confirm the L4 test pod appears with its client.
- [ ] **Step 4:** Commit.

### Task 6: Finalized hourly series

**Files:** Create `rules/hourly.rules.yaml`, `rules/tests/hourly.test.yaml`.

**Interfaces:** Produces, one sample per UTC hour per client: `client:gpu_allocated_hours_v1:1h`, `client:gpu_busy_hours_v1:1h`, `client:gpu_idle_hours_v1:1h`, `client:gpu_efficiency_v1:1h`, `client:gpu_hour_complete_v1:1h` (1 when at least 90% of expected samples exist, else 0). Rule group `interval: 1m`, each expression gated by `and on() (minute() == 0)` so exactly one sample is written at the start of each hour covering the previous one (an algorithm choice: verified by the test, not assumed). Deviation from the spec text: B receives these by remote write, not federation, so sample timestamps are preserved and exactly one sample per hour is stored.

- [ ] **Step 1:** Tests: `test_one_sample_per_hour`, `test_idle_equals_allocated_minus_busy`, `test_gap_marks_hour_incomplete` (series missing for 20 minutes), `test_two_hours_do_not_change_after_publish`. Run; expected: FAIL.
- [ ] **Step 2:** Implement; tests pass.
- [ ] **Step 3:** On the sandbox, after the next hour boundary, confirm `prometheus-agg` holds the `_v1` series and none of the raw DCGM series.
- [ ] **Step 4:** Commit.

### Task 7: Alerts

**Files:** Create `rules/alerts.rules.yaml`, `rules/tests/alerts.test.yaml`.

**Interfaces:** Alerts `ClientGpuIdle` (allocated and busy below parameter `idle_threshold` for `idle_for`), `GpuSharedByMultiplePods`, `DcgmExporterDown`, `GpuNodeWithoutMetrics`, `NamespaceWithoutOwner`, `GpuXidError` (uses the XID name confirmed in Task 3).

- [ ] **Step 1:** Tests: `test_idle_client_alerts_after_duration`, `test_busy_client_does_not_alert`, `test_two_pods_one_uuid_alerts_and_allocated_not_doubled`, `test_xid_alerts`. Run; expected: FAIL.
- [ ] **Step 2:** Implement; pass. Defaults for threshold and duration are placeholders marked in the file and in the README for the team to decide.
- [ ] **Step 3:** Commit.

### Task 8: Grafana, data sources, dashboard provisioning

**Files:** Modify `manifests/base/grafana.yaml`, `datasources.yaml`; create `tests/check-dashboards.sh`.

**Interfaces:** Data sources `prometheus-raw`, `prometheus-agg`, `loki` (URL, tenant, token from parameters). Dashboards load from ConfigMaps generated from `dashboards/*.json`. `make test-dashboards` runs `jq` validity, requires a `uid` and `title` on each file, and fails if any file contains a literal GPU model name.

- [ ] **Step 1:** Write `tests/check-dashboards.sh`; run with one empty placeholder dashboard; expected: FAIL.
- [ ] **Step 2:** Implement provisioning; Grafana on the sandbox shows the three data sources (Loki shows as unreachable unless one exists there).
- [ ] **Step 3:** Commit.

### Task 9: Hardware, inventory and GPU-by-model dashboards (dynamic)

**Files:** Create `dashboards/hardware.json`, `dashboards/gpu-by-model.json`, `dashboards/inventory.json`.

**Interfaces:** Variables filled with `label_values(...)` for model, node and GPU. Limits come from DCGM per GPU (power limit, framebuffer total, slowdown temperature), not from a table. Inventory lists every node with GPU model, count and memory from node labels and flags nodes that have GPUs but no DCGM data.

- [ ] **Step 1:** Extend `check-dashboards.sh`: no literal model names (Review Focus 5), every GPU panel uses a variable. Run; expected: FAIL.
- [ ] **Step 2:** Build the dashboards; checks pass.
- [ ] **Step 3:** Load on the sandbox; the L4 node appears through the variables only. Screenshot for review. Commit.

### Task 10: Client accountability and overview dashboards

**Files:** Create `dashboards/clients.json`, `dashboards/overview.json`.

**Interfaces:** Reads `_v1` series from `prometheus-agg` for history and `gpu:*` from `prometheus-raw` for live. Panels: busy vs allocated per client, idle GPU-hours, trend, attribution source share, unattributed share, hours with missing or incomplete data shown as gaps; day boundary uses a Grafana time-zone variable over hourly data.

- [ ] **Step 1:** Add a check that every panel on `clients.json` queries `_v1` names or `gpu:`/`namespace:` names. Fail first, build, pass.
- [ ] **Step 2:** Verify on the sandbox with two test namespaces labelled for two clients running GPU pods in turn. Commit.

### Task 11: Serving dashboards (vLLM, llm-d)

**Files:** Create `dashboards/vllm.json`, `dashboards/llm-d.json`.

**Interfaces:** Panels: request rate, time to first token, time between tokens, queue length, KV cache usage, running vs waiting. Metric names come from a live model on the sandbox, not from memory.

- [ ] **Step 1:** Ensure a model is serving on the sandbox (the Llama 3.2 3B endpoint from the lab notes, or deploy one); confirm its pods are scraped; save the real vLLM and llm-d metric names in `fixtures/vllm.prom`.
- [ ] **Step 2:** Add a check that every metric name in the two dashboards appears in `fixtures/vllm.prom`; fail, build, pass. Commit.

### Task 12: Platform health, kernel and operator log dashboards, Loki preflight

**Files:** Create `dashboards/platform.json`, `dashboards/errors-and-logs.json`, `tools/loki-preflight.sh`.

**Interfaces:** `loki-preflight.sh <url> <tenant>` prints which labels, tenants and node journals exist and exits non-zero if kernel messages are missing. Log panels distinguish "no logs found" from "no errors". LogQL label names are Grafana variables with the OpenShift Logging defaults.

- [ ] **Step 1:** `shellcheck tools/loki-preflight.sh` and a test run against a stub server returning an empty label list; expected: non-zero exit with "no kernel messages".
- [ ] **Step 2:** Build both dashboards; `make test-dashboards` passes. Not testable on the sandbox if it has no Loki: say so in the README.
- [ ] **Step 3:** Commit.

### Task 13: Namespace attribution helper

**Files:** Create `tools/attribute-namespaces.sh`.

**Interfaces:** `attribute-namespaces.sh [--apply]` prints namespaces by attribution source; with `--apply` writes `client` from the requester annotation only where the value is a valid label value, and lists the rest for manual handling. Dry run by default.

- [ ] **Step 1:** `shellcheck`; test on the sandbox with three namespaces (labelled, requester only, neither): dry run changes nothing and reports three groups; `--apply` labels only the valid one.
- [ ] **Step 2:** Commit.

### Task 14: Package for the closed network

**Files:** Create `scripts/build-package.sh`, finish `README.md`.

**Interfaces:** `make package` produces `ai-infra-dashboard-<version>.tar.gz` with `manifests/`, `dashboards/`, `rules/`, `tools/`, `images.txt`, `README.md`; `images.txt` lists every image in the rendered manifests.

- [ ] **Step 1:** Test: extract the tarball in an empty directory with no network access (blocked in the test), run `kubectl kustomize manifests/base`, and assert every rendered image is in `images.txt`. Fail, build, pass.
- [ ] **Step 2:** README covers install, labelling namespaces, thresholds, retention, Alertmanager and Loki parameters, backup of Prometheus B, and what was not verified.
- [ ] **Step 3:** Commit.

### Task 15: Live acceptance on the sandbox

- [ ] **Step 1:** Install from the extracted tarball on the sandbox (not from the working tree).
- [ ] **Step 2:** Two test clients run GPU pods; confirm in Grafana per-client usage, an idle alert firing for the idle one, and the first finalized hour in Prometheus B.
- [ ] **Step 3:** Write the list of unverified items (other GPU models, 3.4.2 metric names, Alertmanager routing, real usernames, Loki content) at the top of the README. Final commit.

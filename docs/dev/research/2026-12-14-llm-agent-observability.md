# LLM, agent and GPU observability on OpenShift AI 3.x: best practices (research, 2026-12-14)

Scope: OpenShift 4.20, OpenShift AI 3.x (sandbox has 3.5.6), KServe + vLLM (sandbox fixture: vLLM v0.35.0),
llm-d, GPU Operator v26.7.3 with dcgm-exporter 4.9.0, L40 / RTX 6000 / B300, no MIG, air-gapped, Loki available.

How claims are marked: `[Sn]` means checked against source n in [Sources](#sources) on 2026-12-14.
**(uncertain)** means not verified, inferred, or taken from a search snippet only. `fixture` means our own live capture
(`fixtures/vllm.prom`, `fixtures/dcgm.prom`, `fixtures/NOTES.md`). docs.redhat.com returned HTTP 403 to automated
fetches, so Red Hat product-doc claims rely on Red Hat Developer articles, the upstream `opendatahub-io/models-as-a-service`
repo and search snippets.

## Summary

1. The OTel GenAI conventions moved to their own repo (`semantic-conventions-genai` v0.1.0, 2026-11-21). Every part is still "Development", and v0.1.0 replaced `gen_ai.client.token.usage` [S1][S3].
2. Agents: one trace per task. `invoke_agent` is the root span, with `chat` and `execute_tool` / MCP child spans, and `gen_ai.conversation.id` marks the session. Watch steps (`gen_ai.invoke_agent.inference_calls`), tool calls, tokens per task, and the `finished_reason` values `repetition` and `length` [S1][S2][fixture].
3. vLLM emits Prometheus metrics, plus OTel *traces* that use the old `gen_ai.usage.prompt_tokens` names. It emits no OTel metrics, and it ignores the OpenAI `user` field [S6][S7].
4. Llama Stack upstream is now "OGX" (v2.0.0). Its telemetry is OTel auto-instrumentation plus `ogx.*` metrics, with content capture off by default. Which version RHOAI ships is **(uncertain)** [S9].
5. Serving gaps today: our vLLM dashboard lacks e2e and queue time, token rates, preemptions, prefix-cache hit rate, `finished_reason` and admission rejections. The metrics are already exposed [fixture].
6. GPU: use `GR_ENGINE`/`SM` activity, not `GPU_UTIL`. All `DCGM_FI_PROF_*` fields are profiling fields. `SM_UTIL`, `SM_OCCUPANCY` and NVLink TX/RX are off by default [S17][S18].
7. Per-user tokens: vLLM has no user label, so attribution must happen at a gateway. RHOAI 3.4+ MaaS (Kuadrant/Limitador) gives `authorized_hits_total{user,subscription,model}`, which counts total tokens only. Its per-user label is off by default [S20][S23][S25].
8. MaaS upstream also writes per-call structured access logs to LokiStack (tech preview), which avoids the cardinality cost. llm-d's EPP labels token histograms with `fairness_id` [S24][S11][S14].
9. Recommended: client-level tokens now, from vLLM metrics joined to `namespace:client:info`. Then MaaS for per-user/per-key usage, with user IDs kept in Loki rather than Prometheus. Use traces with `user.hash` for debugging only.
10. Smallest first step: one recording-rule group, `client:vllm_tokens:rate5m` plus an hourly finalized version. It needs no new components (see the last section).

## Agents

### What to observe (practice, not a standard unless cited)

| Signal | Why | How to get it |
|---|---|---|
| Tokens per request (in / out / cached) | Cost, context bloat | `chat` span `gen_ai.usage.input_tokens`, `output_tokens`, `cache_read.input_tokens` [S1]; vLLM span `gen_ai.usage.prompt_tokens`/`completion_tokens` [S6] |
| Tokens per session/task | Agents resend context every step, so cost grows roughly quadratically with steps **(uncertain, common practitioner observation)** | Sum over spans with the same `gen_ai.conversation.id` [S1] |
| Steps per task | Main runaway signal | `gen_ai.invoke_agent.inference_calls` histogram [S2] |
| Tool calls per task, tool errors, tool latency | Tool flakiness is the top agent failure **(uncertain)** | `gen_ai.invoke_agent.tool_calls`, `execute_tool` spans with `error.type`, `gen_ai.execute_tool.duration` [S2] |
| Latency per step and end to end | Step latency adds up: 10 steps × p95 TTFT dominates UX | `gen_ai.invoke_agent.duration`, `gen_ai.client.inference.duration` [S2]; vLLM `gen_ai.latency.time_to_first_token`, `time_in_queue` [S6] |
| MCP calls | Separate failure domain (remote servers, sessions) | `mcp.client.operation.duration`, `mcp.client.session.duration`, attributes `mcp.method.name`, `mcp.session.id`, `gen_ai.tool.name`, `rpc.status_code` [S4][S3] |
| Loops / runaways | Same tool+args repeated; context keeps growing; hits `max_tokens` | Framework hard limit (max steps / recursion limit) as the guard; alert on p99 steps per task > N; vLLM `request_success_total{finished_reason="repetition"|"length"}` [fixture]; per-user token rate limit at the gateway (Kuadrant) [S27] |
| Cost | Showback | Tokens × internal price, or GPU-hours share (see the correlation section); llm-d ships an OpenCost recipe with `llm_cost_per_million_tokens` [S16] |

### Standard trace shape (OTel GenAI semconv, v0.1.0, all "Development")

- `invoke_agent {gen_ai.agent.name}` (INTERNAL, or CLIENT for a remote agent) is the root of the task. It carries `gen_ai.agent.name`,
  `gen_ai.agent.id` and `gen_ai.conversation.id`. Children: `chat {model}` for each model call, `execute_tool {gen_ai.tool.name}`
  (INTERNAL) for each tool, and optional `plan` and `invoke_workflow` spans. `create_agent` is CLIENT [S1].
- MCP client/server spans and metrics are defined in `mcp.md` [S4]. Since v0.1.0 the JSON-RPC error is in `rpc.status_code` [S3].
- Token metrics changed in v0.1.0. `gen_ai.client.token.usage` + `gen_ai.token.type` were replaced by the histograms
  `gen_ai.client.inference.operation.input_tokens` / `.output_tokens` and the counters `gen_ai.client.inference.usage.input_tokens`,
  `.output_tokens`, `.cache_read.input_tokens`, `.cache_write.input_tokens` and `.reasoning.output_tokens` [S3]. Expect a mix:
  most emitters (OGX, Envoy AI Gateway) still use the old `gen_ai.client.token.usage` [S9][S29]. Pin your dashboards to the emitter, not the spec.
- Server-side metrics in the spec: `gen_ai.server.request.duration`, `gen_ai.server.time_to_first_token` and
  `gen_ai.server.time_per_output_token` [S2]. vLLM does not emit them; it uses its own Prometheus names (next section) [S6][fixture].
- User identity on spans: `user.id`, `user.name`, and `user.hash` (meant for anonymized correlation) [S5]. `enduser.id` is deprecated [S5].

### What each component emits natively

| Component | Traces | Metrics | GenAI semconv fit |
|---|---|---|---|
| vLLM (v0.35 main) | One `llm_request` span per request when `--otlp-traces-endpoint` is set; reads W3C `traceparent` [S6] | Prometheus `vllm:*` only [fixture] | Old names: `gen_ai.usage.prompt_tokens`/`completion_tokens`, `gen_ai.request.id`, `gen_ai.response.model`, plus vLLM-specific `gen_ai.latency.*` (queue, TTFT, e2e, prefill, decode). No `gen_ai.operation.name` [S6] |
| Llama Stack / OGX (upstream v2.0.0, 2026-11-26) | OTel auto-instrumentation (`opentelemetry-instrument`); spans for inference, tools, vector IO [S9][S10] | `ogx.inference.duration_seconds`, `ogx.inference.time_to_first_token_seconds`, `ogx.inference.tokens_per_second`, `ogx.tools.invocations_total`, `ogx.tools.duration_seconds`, `ogx.requests_total`, plus `gen_ai.client.token.usage` (exported as `ogx_gen_ai_client_token_usage_*`) [S9] | Partial: custom attributes `model`, `tool_name`, `provider`, `status`. Prompt/response capture off unless `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` [S9] |
| Llama Stack 0.2.x / 0.3.x (what RHOAI 3.0-era docs show) | `telemetry` provider with `sinks: otel_trace` (0.2.x), env vars only (0.3.x). Spans like `InferenceRouter.openai_chat_completion` [S10] | none documented [S10] | No `gen_ai.*` names shown. Trace context is **not** passed to MCP servers in Responses API calls; workaround is to inject `traceparent` into the MCP tool `headers` [S10] |
| llm-d EPP | Trace exemplars on `llm_d_epp_request_duration_seconds` [S11]; tracing guide exists | `llm_d_epp_*`, incl. per-request TTFT/TPOT/ITL and in/out/cached token histograms [S11] | Own names |
| Frameworks (LangGraph, CrewAI, etc.) | Through OpenLLMetry / OpenInference / OTel contrib instrumentations | varies | Attribute versions vary by library **(uncertain)** |

Which Llama Stack version (and therefore `llama_stack_*`, `ogx_*`, or no metrics at all) OpenShift AI 3.5 ships: **(uncertain)**.
Check the running image and `/metrics` before building panels.

### Air-gapped practice

- Collector and backends: Red Hat build of OpenTelemetry (collector), Tempo (traces), and your existing Loki (logs, plus
  OTel log events if content capture is ever enabled). All install through the mirrored `redhat-operators` catalog
  **(uncertain: catalog availability not checked for 4.20)**. Point `OTEL_EXPORTER_OTLP_ENDPOINT` of vLLM, Llama Stack and the agents
  at the in-cluster collector. vLLM defaults to gRPC; set `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf` if needed [S6 via search].
- Turn agent spans into Prometheus metrics with the collector's `spanmetrics` connector, using `gen_ai.agent.name`, `gen_ai.tool.name`,
  `gen_ai.request.model` and `error.type` as dimensions. **Never** use `conversation.id`, `user.id` or `gen_ai.request.id` (cardinality).
- Sample traces (for example, a tail-sampling policy that keeps errors and slow or long tasks). Never use sampled traces for billing.
- Keep message-content capture off (the default in OGX and in OTel GenAI instrumentations) [S9].

## Serving + GPU metrics

"Ours today": **D** = on a dashboard or in a rule, **E** = exposed in our scrape but unused, **A** = absent (needs config),
**docs** = llm-d is not deployed on the sandbox, so names come from the docs fixture.
Latency thresholds are workload dependent. Numbers marked **(uncertain)** are common practitioner defaults, not vendor guidance.

### vLLM (names as in `fixtures/vllm.prom`, v0.35.0)

| Metric | Why it matters | Suggested alert / SLO | Ours today |
|---|---|---|---|
| `vllm:time_to_first_token_seconds` (hist) | User-perceived wait; includes queue + prefill | SLO for interactive chat: p95 < 1-2 s **(uncertain)**; agents need a tighter per-step budget | D (`vllm.json`) |
| `vllm:inter_token_latency_seconds` (hist) | Streaming smoothness (decode) | p95 < 50-100 ms **(uncertain)** | D |
| `vllm:request_time_per_output_token_seconds` (hist) | Per-request TPOT (request average) | Same budget as ITL; use for per-model comparison | E |
| `vllm:e2e_request_latency_seconds` (hist) | Whole request; what agents see per step | p95 by model; burn-rate alert on the SLO | E |
| `vllm:request_queue_time_seconds` (hist) | Saturation before TTFT moves | p95 > 0.5 s for 10m means scale out **(uncertain)** | E |
| `vllm:request_prefill_time_seconds`, `vllm:request_decode_time_seconds` (hist) | Splits TTFT/e2e into compute phases | diagnostic | E |
| `vllm:num_requests_running` / `vllm:num_requests_waiting` | Concurrency and backlog. Non-zero waiting means saturated; the primary autoscaling signal [S12] | waiting > 0 for 10m | D |
| `vllm:num_requests_waiting_by_reason{reason}` | Separates `capacity` from `deferred` | diagnostic | E |
| `vllm:kv_cache_usage_perc` | Above 0.9 risks preemption or rejection [S12] | > 0.9 for 15m warn | D |
| `vllm:num_preemptions_total` | KV eviction, recompute, tail-latency spikes | rate > 0 for 10m warn | E |
| `vllm:prefix_cache_hits_total` / `vllm:prefix_cache_queries_total` | Hit ratio; a falling ratio means routing or prompt changes [S12]. High value for agents (shared system prompt, growing context) | Track the ratio; alert on a drop vs the 7d baseline | E |
| `vllm:prompt_tokens_by_source_total{source}`, `vllm:prompt_tokens_cached_total` | Compute vs cache-hit vs external KV tokens | showback input | E |
| `vllm:prompt_tokens_total`, `vllm:generation_tokens_total` | Throughput and the token basis for attribution | tokens/s per model; drop with traffic means degradation [S12] | E |
| `vllm:request_prompt_tokens`, `vllm:request_generation_tokens` (hist) | Per-request size; context bloat from agents | p99 prompt tokens near `max_model_len` | E |
| `vllm:request_success_total{finished_reason}` | `stop`/`length`/`abort`/`error`/`repetition`; `repetition` and `length` are loop/runaway hints | (error+abort)/all > 5% for 10m; repetition rate > 0 warn | D (used without the reason split) |
| `vllm:admission_rejections_total{reason}` | Hard load shedding (`max_num_queued_reqs`/`tokens`) | increase > 0 warn | E |
| `vllm:engine_sleep_state{sleep_state}` | Sleep mode: allocated GPU but weights offloaded | info; join with GPU-idle alerts | E |
| `vllm:estimated_flops_per_gpu_total`, `..._read_bytes_...`, `..._write_bytes_...` | Model-side MFU / bandwidth estimate. Was 0 in our capture | **(uncertain)**: verify before use | E |
| `http_requests_total{handler,status}` | 4xx/5xx at the API layer | 5xx ratio > 5% for 10m | E |

### llm-d router (EPP) and gateway (`llm_d_epp_*`, llm-d v1.1.0 docs [S11][S13])

| Metric | Why it matters | Suggested alert / SLO | Ours today |
|---|---|---|---|
| `llm_d_epp_request_total`, `llm_d_epp_request_error_total{error_code}` | Per-model / per-`fairness_id` throughput and errors | `EPPHighErrorRatio` > 5% for 10m (warn), > 20% for 5m (crit) [S13] | D (docs) |
| `llm_d_epp_request_duration_seconds` | Primary latency SLO at the router, with trace exemplars [S11] | p95 by model | D (docs) |
| `llm_d_epp_request_ttft_seconds`, `..._streaming_tpot_seconds`, `..._streaming_itl_seconds`, `..._ntpot_seconds` | Router-side TTFT/TPOT/ITL, labelled by `fairness_id` and priority | SLO per tenant / priority band | A |
| `llm_d_epp_request_input_tokens`, `..._output_tokens`, `..._cached_tokens` | Token histograms **per `fairness_id`**, the tenant attribution hook | showback | A |
| `llm_d_epp_ready_endpoints` | Pool health | `== 0` for 2m crit; `absent()` 5m crit [S13] | D (docs) |
| `llm_d_epp_average_kv_cache_utilization`, `..._average_queue_size`, `..._per_endpoint_queue_size`, `..._std_dev_*` | Pool saturation and imbalance | high std-dev means routing imbalance | D (docs, std-dev A) |
| `llm_d_epp_flow_control_pool_saturation`, `..._requests_total{outcome}`, `..._request_queue_duration_seconds` | > 1.0 means flow control is throttling; `RejectedCapacity` rejections [S11] | saturation > 1 for 10m; rejection rate > 0 | A |
| `llm_d_epp_scheduler_attempts_total`, `..._scheduler_e2e_duration_seconds` | Scheduler failures and overhead | failure ratio rising | D (docs) |
| `llm_d_epp_request_slo_violation_total` | Router-native SLO-violation counter [S11] | primary SLO alert when `x-llm-d-slo-*` headers are used | A |

Gateway API Inference Extension: the upstream repo is at v1.6.2 (2026-09). Its EPP docs and metric reference now live under llm-d
(`llm_d_epp_` prefix), and the EPP header names moved to `x-llm-d-*`, with the `x-gateway-*` names kept as deprecated aliases [S14][S35].

### DCGM (dcgm-exporter 4.x names, as in `fixtures/NOTES.md`)

`PROF` = Datacenter Profiling (DCP) field. It needs the host engine with admin rights, is multiplexed when groups conflict,
can read as 0 at high sampling rates, and is blanked while Nsight runs [S18]. The 4.10.0 default CSV enables only
`GR_ENGINE`, `TENSOR`, `DRAM` and `PCIE` among the PROF fields; `SM_UTIL`, `SM_OCCUPANCY` and `NVLINK_TX/RX` are commented out [S17].
PROF support on the RTX 6000 (workstation class) is **(uncertain)**. Run `dcgmi profile -l -i <gpu>` on each model [S18].

| Metric | Why it matters | Suggested alert / SLO | Ours today |
|---|---|---|---|
| `DCGM_FI_DEV_GPU_UTIL_RATIO` (not PROF) | Share of time *any* kernel ran (NVML). One tiny kernel reads 100%, so it overstates use **(uncertain: NVML definition not re-fetched)** | Fallback only | D (degraded fallback) |
| `DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO` (PROF, default on) | Share of time the graphics/compute engine was active [S18] | "Allocated but idle": < 0.05 for 1h (already `ClientGpuIdle`) | D |
| `DCGM_FI_PROF_SM_UTIL_RATIO` (PROF, off by default) | SM_ACTIVE: ≥ 0.8 is necessary but not sufficient; < 0.5 likely ineffective [S18] | efficiency KPI per model | D (overlay) |
| `DCGM_FI_PROF_SM_OCCUPANCY_RATIO` (PROF, off) | Warps resident; higher is not always better [S18] | diagnostic | A |
| `DCGM_FI_PROF_TENSOR_UTIL_RATIO` (PROF, default on) | Tensor pipe busy; LLM matmul efficiency. Read it with SM_ACTIVE [S18] | KPI: tensor/SM ratio per model | E |
| `DCGM_FI_PROF_DRAM_UTIL_RATIO` (PROF, default on) | Memory-bandwidth bound decode; the practical ceiling is about 0.8 [S18] | decode-bound diagnosis | E |
| `DCGM_FI_DEV_FB_USED_BYTES` / `_CAPACITY_BYTES` | vLLM pre-allocates (`gpu_memory_utilization`), so FB used is about 90% by design. Use it for "allocated vs empty", not for load | FB used ≈ 0 while a pod holds the GPU means the pod is broken (our crashloop case) | D |
| `DCGM_FI_DEV_BOARD_POWER_WATTS` vs `..._LIMIT_ENFORCED_WATTS` | Power is a good proxy for real work; capping causes throttling | power ≥ 0.98 × limit for 15m (info) | D (limit via overlay) |
| `DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL` | Energy per token (with vLLM tokens) | KPI | E |
| `DCGM_FI_DEV_GPU_TEMP_CELSIUS` vs `..._TEMP_SLOWDOWN_CELSIUS` | Thermal throttling | temp > slowdown − 5 °C for 10m | D |
| `DCGM_FI_DEV_XID_ERROR` (last value) | Xid buckets: 13/31/43/45 are usually the app; 48/64/79/95/119/120 need a GPU reset or support; 154 gives the required recovery action (may be a node reboot); 74 is not used on B-x00 [S19] | crit on {48,64,79,95,119,120,154}; warn on others | D (`GpuXidError`) |
| `DCGM_EXP_XID_ERRORS_TOTAL` (counter, off by default) | Counts every Xid; the last-value gauge misses repeats [S17] | `increase > 0` by Xid | A |
| `DCGM_FI_DEV_ROW_REMAP_FAILED`, `..._ROW_REMAP_UNCORRECTABLE_TOTAL` | HBM/GDDR health; remap failure leads to RMA path (Xid 64) [S19] | `ROW_REMAP_FAILED == 1` crit | E |
| `DCGM_FI_DEV_PCIE_REPLAY_TOTAL` | PCIe link quality | increase rate > baseline | E |
| `DCGM_FI_DEV_NVLINK_THROUGHPUT_BYTES_PER_SECOND`, `DCGM_FI_DEV_NVLINK_RECOVERY_*_TOTAL` (Blackwell) | Only the B300 has NVLink here (tensor parallelism traffic). L40 and RTX 6000 report nothing **(uncertain for the RTX model; L4 on the sandbox reports nothing [fixture])** | recovery failed > 0 crit (B300) | E / A |
| `DCGM_FI_PROF_PCIE_TX/RX_BYTES` | Renamed to `..._BYTES_PER_SECOND` in the 4.10.0 CSV vs our 4.9.0 capture [S17][fixture]. Pin the names on upgrade | n/a | E |

## User↔model correlation

vLLM metrics carry `model_name` and `engine`, plus the `namespace`/`pod` labels added at scrape. They carry no user label [fixture][S23].
vLLM ignores the OpenAI `user` field (source comment: "this will be ignored by vLLM") [S7]. Attribution must happen in front of vLLM.

### Options

| Option | What it gives | Air-gapped OpenShift | Cardinality | Privacy |
|---|---|---|---|---|
| **A. Namespace join (today's model)**: `vllm:*_tokens_total * on(namespace) group_left(client) namespace:client:info` | Prometheus, by **client (namespace owner)** and model, with prompt/generation split. Not the caller | Nothing to install | Low (clients × models) | None new |
| **B. KServe token auth** (`security.opendatahub.io/enable-auth: "true"`, kube-rbac-proxy sidecar with TokenReview + SubjectAccessReview, SA tokens) [S33 snippet] | AuthN/AuthZ per InferenceService only. kube-rbac-proxy can forward the caller as `x-remote-user`/`x-remote-groups` headers [S31], but vLLM neither logs nor labels them. Whether RHOAI enables those flags is **(uncertain)** | Built in | n/a | Identity is a ServiceAccount, so per-app, not per-person |
| **C. RHOAI MaaS** (GA in 3.4; 3.3 had tiers; Developer Preview in 3.0). Gateway `maas-default-gateway`, Kuadrant/RHCL (Authorino + Limitador), `MaaSSubscription` + `MaaSAuthPolicy`, API keys in PostgreSQL [S20][S21][S22 snippets][S25] | Prometheus: `authorized_hits_total{user,subscription,model,tenant_*}` = **total** tokens (no in/out split), `authorized_calls_total`, `limited_calls_total{limitador_namespace}` [S23][S24]. Tech-preview usage dashboard [S20]. Upstream also has per-call structured access logs → LokiStack with admin and user-scoped Perses dashboards (tech preview; RHOAI version **uncertain**) [S24] | Red Hat-supported operators (RHCL ≥ 1.3, COO, Loki operator) from the mirror, plus PostgreSQL ≥ 14 [S20 snippet][S25 README]. Needs User Workload Monitoring / the monitoring stack [S20] | `user` label is off by default (`captureUser: false`, "privacy-sensitive"); `captureGroup` off ("higher cardinality") [S25]. Default retention of 15 days is too short for monthly billing [S20] | User IDs in Prometheus are visible to every metrics reader. Logs have a separate `logs.captureUser` switch [S25]. Authorino strips the caller's credential before the backend [S25 README] |
| **D. llm-d EPP `fairness_id`** | Prometheus token histograms (`llm_d_epp_request_input/output/cached_tokens`) and TTFT per `fairness_id` [S11], with the in/out split | Part of RHOAI's llm-d (LLMInferenceService) | Use a tenant/client ID, **not** a user ID | The header is client-assertable: strip incoming `x-llm-d-*` and inject from verified token claims [S15] |
| **E. Kuadrant directly** (TokenRateLimitPolicy + TelemetryPolicy, which MaaS is built on) | Same Limitador counters, with custom labels from CEL (`auth.identity.userid`, groups, etc.) [S26][S28] | RHCL from the mirror | You choose the labels; every label multiplies series | A CEL expression that can't be evaluated fails the request (HTTP 500 by default) unless guarded. Reading `authorization` is rejected [S26]. Streaming needs `stream_options.include_usage`, or tokens go uncounted (fail-open by default) [S27] |
| **F. Envoy AI Gateway** (now "Agent Router") | Prometheus `gen_ai_client_token_usage` with header→label mapping (`metricsRequestHeaderAttributes`, e.g. `x-user-id:user.id`) [S29 snippet] | Not Red Hat-supported; brings Envoy Gateway next to OpenShift's Istio-based Gateway API **(uncertain how well they coexist)**; images must be mirrored | Their docs warn about high-cardinality labels [S29 snippet] | As in E |
| **G. LiteLLM proxy** | Prometheus `litellm_spend_metric` and token metrics labelled by `user`, `hashed_api_key`, `api_key_alias`, `team`, `end_user` (end_user off by default; capped at 10k series per metric with a TTL) [S30 snippet] | Not supported; its own key DB (Postgres) parallel to OpenShift identity; mirror the image. Some features may need an enterprise licence **(uncertain)** | High unless labels are trimmed (`include_labels`) [S30] | A second identity silo; spend logs stored in its DB |
| **H. Gateway access logs → Loki, joined** | Logs only: user (from auth metadata or an `x-remote-user`-style header), model, `x-request-id`, status, duration. Token counts appear **only** if the gateway extracts them (the MaaS EnvoyFilter/OTLP does [S24]; a plain Envoy access log cannot read response-body usage) | Uses your Loki; OTel collector or EnvoyFilter config | Keep user **out of Loki stream labels** (put it in the log line or structured metadata) | Log retention = data retention. Never log prompts or `Authorization` |
| **I. OpenAI `user` field** | Nothing by itself. Client-asserted and untrusted; vLLM ignores it [S7]. OpenAI deprecated it in favour of `safety_identifier` + `prompt_cache_key` [S32] | n/a | n/a | Clients may put emails in it |
| **J. OTel traces with `user.id` / `user.hash`** [S5] | Traces: gateway or agent root span has the user; vLLM span (same trace via `traceparent`) has the tokens [S6]. Per-request drill-down | Tempo + the Red Hat OTel collector from the mirror **(uncertain availability)** | Fine in span attributes; fatal as a `spanmetrics` dimension | Use `user.hash`. Traces are sampled, so not for billing |

### Correlating the two chains

- **Today:** user → namespace (`client` label / `openshift.io/requester`) → pod → GPU (DCGM `namespace`/`pod`, joined on `UUID`).
  This answers "whose project holds the GPU". It breaks when one shared model namespace serves many callers, because everything lands on the model owner's client.
- **Request chain:** user/API key → gateway (MaaS: `user`, `subscription`, `model`) → `x-request-id` / `traceparent` → HTTPRoute /
  InferencePool → vLLM pod (`model_name`, `namespace`, `pod`) → GPU UUID. Metrics join on (`namespace`, `model`); logs and traces join on request/trace ID.
- **Cost split for shared models:** per-user GPU-hours = model pod GPU-hours × (user tokens ÷ all tokens for that model) in the hour.
  The model label differs between layers: MaaS `model` (published name, from `x-gateway-model-name` [S23 PR #1798 via search]) vs vLLM `model_name`
  (served name). Keep a small mapping (an info metric or a recording rule) **(uncertain whether they match by default)**.

### Recommendation for this air-gapped OpenShift AI 3.x platform

1. **Now (no new components):** option A. Client-level prompt/generation tokens per model, finalized hourly next to the GPU-hours, in the 180d Prometheus.
   Label it honestly: "tokens served by models owned by client X".
2. **Per-user / per-key:** adopt **MaaS** (option C) for shared models. It is the Red Hat-supported path on RHOAI 3.4+ (the sandbox runs 3.5.6), is built on
   Kuadrant/RHCL, which is already partly present (Authorino operator v1.4.5 in `docs/dev/sandbox-versions.md`), and is fully mirrorable.
   Keep `metrics.captureUser: false` and put per-user detail in **Loki** via the usage access logs (`logs.captureUser` set by your privacy decision).
   Prometheus then keeps only `subscription`/`organization_id`/`model`. This matches Red Hat's own direction (metrics → structured access logs) [S20][S24].
3. **llm-d models:** have the gateway inject `x-llm-d-inference-fairness-id = <client>` from verified claims. That gives tenant-level in/out token
   split and TTFT from `llm_d_epp_*` without user cardinality [S11][S14][S15].
4. **Agents and debugging:** OTel traces with `user.hash` + `gen_ai.conversation.id`, tail-sampled, in Tempo. Never use them for billing.
5. **Skip** Envoy AI Gateway and LiteLLM unless you need provider fan-out. Both add an unsupported, second identity and policy plane. Skip the `user` field.

**Smallest first step:** add the `client:vllm_tokens:rate5m` rule and its hourly finalized version (below). Then, in the sandbox, enable MaaS
for one model with `captureUser: false` and check that `authorized_hits_total{subscription,model}` matches `increase(vllm:prompt_tokens_total + vllm:generation_tokens_total)`
for that model over 1h. Mismatches point to streaming requests without `include_usage` [S27].

## Concrete additions to our dashboards/rules

Recording rules (follow the existing `client:*` / `*_v1:1h` style in `rules/`; vLLM series carry `namespace` from the scrape [fixture]):

```yaml
# rules/attribution.rules.yaml (5m raw, Prometheus A)
- record: client:vllm_tokens:rate5m        # token_type = prompt | generation
  expr: |
    sum by (client, model_name, token_type) (
      (
          label_replace(rate(vllm:prompt_tokens_total[5m]), "token_type", "prompt", "", "")
        or
          label_replace(rate(vllm:generation_tokens_total[5m]), "token_type", "generation", "", "")
      )
      * on (namespace) group_left (client) namespace:client:info
    )
# rules/hourly.rules.yaml (finalized, Prometheus B, 180d): tokens in the past hour
- record: client:vllm_tokens_v1:1h
  expr: avg_over_time(client:vllm_tokens:rate5m[1h] offset 1m) * 3600 and on () (minute() == 0)
```
These rules are untested; add a `promtool` case under `rules/tests/` using `fixtures/vllm.prom` values. A pod restart resets the counters, and `rate()` handles that.

- `model:vllm_ttft_seconds:p95_5m`, `model:vllm_itl_seconds:p95_5m`, `model:vllm_e2e_seconds:p95_5m`, `model:vllm_queue_seconds:p95_5m`:
  `histogram_quantile(0.95, sum by (namespace, model_name, le) (rate(<hist>_bucket[5m])))`.
- `model:vllm_prefix_cache_hit:ratio_5m` = `rate(vllm:prefix_cache_hits_total[5m]) / rate(vllm:prefix_cache_queries_total[5m])`.
- `model:vllm_finished:ratio_5m{finished_reason}` from `vllm:request_success_total`, to track `repetition` and `length` (agent loops) and `error`/`abort`.
- `pod:vllm_generation_tokens_per_gpu:rate5m` = generation-token rate ÷ `count by (namespace,pod) (DCGM_FI_DEV_GPU_UTIL_RATIO)`.
  Mind `exported_namespace`/`exported_pod` unless `honorLabels` is set (NOTES). This gives tokens per GPU-second, the key efficiency KPI.
- `model:joules_per_token:rate5m` = `rate(DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL)` summed per pod ÷ token rate.
- If MaaS is adopted: `subscription:maas_tokens_v1:1h` = `increase(authorized_hits_total[1h])` by `subscription, model`, plus a per-user Loki (LogQL) panel instead of a user label.
- If llm-d is deployed: `client:epp_tokens:rate5m` from `llm_d_epp_request_input_tokens_sum` / `_output_tokens_sum` by `fairness_id`.

Alerts to add (`rules/alerts.rules.yaml`):
- `VllmKvCacheSaturated`: `vllm:kv_cache_usage_perc > 0.9` for 15m. `VllmBacklog`: `vllm:num_requests_waiting > 0` for 10m.
- `VllmPreempting`: `rate(vllm:num_preemptions_total[5m]) > 0` for 10m. `VllmAdmissionRejections`: `increase(vllm:admission_rejections_total[10m]) > 0`.
- `VllmErrorRatio`: `finished_reason=~"error|abort"` share > 5% for 10m, with a request-rate floor (as in llm-d [S13]).
- `VllmTtftSloBurn`: multi-window burn rate on the TTFT SLO once a target is agreed per model.
- `GpuXidCritical`: `DCGM_FI_DEV_XID_ERROR` in {48,64,79,95,119,120,154}. Enable `DCGM_EXP_XID_ERRORS_TOTAL` so repeats are counted [S17][S19].
- `GpuRowRemapFailed`: `DCGM_FI_DEV_ROW_REMAP_FAILED == 1`. `GpuNearThermalSlowdown`. `GpuNvlinkRecoveryFailed` (B300 only).
- Copy llm-d's `EPPHighErrorRatio`, `EPPNoReadyEndpoints` and `EPPMetricsAbsent` when llm-d lands [S13].

Dashboard panels: add to `dashboards/vllm.json` e2e, queue, prefill/decode, token rates, preemptions, prefix-cache hit ratio,
the `finished_reason` split and admission rejections. Add a "tokens by client and model" panel to `clients.json` next to GPU-hours.

## Sources

- [S1] OTel GenAI agent spans, semantic-conventions-genai (v0.1.0, 2026-11-21): https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-agent-spans.md
- [S2] OTel GenAI metrics: https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-metrics.md
- [S3] semantic-conventions-genai CHANGELOG v0.1.0: https://github.com/open-telemetry/semantic-conventions-genai/blob/main/CHANGELOG.md
- [S4] OTel MCP conventions: https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/mcp.md
- [S5] OTel `user.*` / `enduser.*` registry (core semconv v1.45.0): https://github.com/open-telemetry/semantic-conventions/blob/main/docs/registry/attributes/user.md
- [S6] vLLM tracing attributes (main, v0.35.0 latest release 2026-12-08): https://github.com/vllm-project/vllm/blob/main/vllm/tracing/utils.py ; https://docs.vllm.ai/en/stable/api/vllm/tracing/
- [S7] vLLM chat protocol, `user` ignored: https://github.com/vllm-project/vllm/blob/main/vllm/entrypoints/openai/chat_completion/protocol.py
- [S9] OGX (formerly Llama Stack) telemetry doc, v2.0.0: https://github.com/ogx-ai/ogx/blob/main/docs/docs/building_applications/telemetry.mdx
- [S10] Red Hat Developer, Distributed tracing for agentic workflows with OpenTelemetry (2026-04-06): https://developers.redhat.com/articles/2026/04/06/distributed-tracing-agentic-workflows-opentelemetry
- [S11] llm-d router (EPP) metrics (llm-d v1.1.0, 2026-12-07): https://github.com/llm-d/llm-d/blob/main/docs/operations/observability/router-metrics.md
- [S12] llm-d model-server metrics: https://github.com/llm-d/llm-d/blob/main/docs/operations/observability/model-server-metrics.md
- [S13] llm-d alerting: https://github.com/llm-d/llm-d/blob/main/docs/operations/observability/alerting.md
- [S14] llm-d EPP HTTP headers: https://github.com/llm-d/llm-d/blob/main/docs/api-reference/epp-http-headers.md
- [S15] llm-d flow-control guide (trust boundary): https://github.com/llm-d/llm-d/blob/main/guides/flow-control/README.md
- [S16] llm-d inference cost: https://github.com/llm-d/llm-d/blob/main/docs/operations/observability/inference-cost.md
- [S17] dcgm-exporter default counters (4.10.0, 2026-11-30): https://github.com/NVIDIA/dcgm-exporter/blob/main/etc/default-counters.csv
- [S18] NVIDIA DCGM feature overview, profiling metrics: https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html
- [S19] NVIDIA Xid catalog (updated 2026-12-04): https://docs.nvidia.com/deploy/xid-errors/analyzing-xid-catalog.html
- [S20] Red Hat Developer, Track model usage with the OpenShift AI 3.4 usage dashboard (2026-07-06): https://developers.redhat.com/articles/2026/07/06/track-model-usage-openshift-ai-usage-dashboard
- [S21] RHOAI 3.4/3.5 "Govern LLM access with Models-as-a-Service" (search snippet only, HTTP 403): https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.5/html/govern_llm_access_with_models-as-a-service/deploy-and-manage-models-as-a-service
- [S22] Red Hat blog, MaaS with OpenShift AI 3.4 (search snippet only): https://www.redhat.com/en/blog/scaling-enterprise-ai-delivering-models-service-openshift-ai-34 ; intro (3.0): https://developers.redhat.com/articles/2025/11/25/introducing-models-service-openshift-ai
- [S23] MaaS metrics and dashboards (upstream main): https://github.com/opendatahub-io/models-as-a-service/blob/main/docs/content/observability/metrics-and-dashboards.md ; PR #1798: https://github.com/opendatahub-io/models-as-a-service/pull/1798
- [S24] MaaS observability setup (usage logs → LokiStack) and known limitations: https://github.com/opendatahub-io/models-as-a-service/blob/main/docs/content/observability/setup.md ; https://github.com/opendatahub-io/models-as-a-service/blob/main/docs/content/observability/operations.md
- [S25] MaaS setup, `MaasTenantConfig.spec.telemetry`: https://github.com/opendatahub-io/models-as-a-service/blob/main/docs/content/install/maas-setup.md ; README: https://github.com/opendatahub-io/models-as-a-service/blob/main/README.md
- [S26] Kuadrant TelemetryPolicy: https://github.com/Kuadrant/kuadrant-operator/blob/main/doc/overviews/telemetrypolicy.md
- [S27] Kuadrant token rate limiting: https://github.com/Kuadrant/kuadrant-operator/blob/main/doc/overviews/token-rate-limiting.md
- [S28] Kuadrant token metrics guide: https://github.com/Kuadrant/kuadrant-operator/blob/main/doc/user-guides/observability/token-metrics.md
- [S29] Envoy AI Gateway / Agent Router metrics (search snippet only): https://aigateway.envoyproxy.io/docs/0.5/capabilities/observability/metrics/
- [S30] LiteLLM Prometheus (search snippet only): https://docs.litellm.ai/docs/proxy/prometheus
- [S31] kube-rbac-proxy README (`--auth-header-*` flags): https://github.com/brancz/kube-rbac-proxy
- [S32] openai-python, `user` replaced by `safety_identifier` / `prompt_cache_key`: https://github.com/openai/openai-python/blob/main/src/openai/types/chat/completion_create_params.py
- [S33] RHOAI 3.3 Deploying models, `enable-auth` (search snippet only): https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.3/html/deploying_models/deploying_models ; RHOAI 3.5 behaviour per community issue: https://github.com/smuda/home-cluster-argo/issues/124
- [S35] Gateway API Inference Extension repo (v1.6.2, 2026-09-17): https://github.com/kubernetes-sigs/gateway-api-inference-extension
- Our fixtures: `fixtures/vllm.prom` (vLLM v0.35.0 live), `fixtures/dcgm.prom` + `fixtures/NOTES.md` (dcgm-exporter 4.9.0 live), `fixtures/llm-d.docs.prom` (docs only).

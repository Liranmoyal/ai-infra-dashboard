# OpenShift AI CRDs, operator metrics and external tools for the GPU dashboards (research, 2026-12-14)

Scope: what OpenShift AI 3.x state can be brought into our stack (Prometheus A/B and the three Grafana dashboards)
and which external tools are worth adding. This builds on `docs/dev/research/2026-12-14-llm-agent-observability.md`
(vLLM, llm-d, DCGM, MaaS, the user↔model options). That material is not repeated here.

How claims are marked:
- `[oc]` means read live on the sandbox on 2026-12-14 (OpenShift 4.20.49, RHOAI 3.5.6). Only `get`, `explain`,
  `api-resources` and `get --raw` (API-server service proxy, GET only) were used.
- `[Sn]` means checked against source n in [Sources](#8-sources) on 2026-12-14.
- **(uncertain)** means inferred, from memory, or not testable here.

docs.redhat.com was not used: it returns HTTP 403 to automated fetches (see the earlier research). Red Hat claims
below come from the live cluster, the operator catalog (`packagemanifest`) or upstream GitHub repos.

## 1. Summary

1. On the sandbox, the DSC marks KServe, workbenches, Ray, Trainer (v2), the Training Operator (v1), Model Registry, TrustyAI, pipelines and Feast as Managed. Kueue, MaaS, AI Gateway, MLflow, OGX and Spark are Removed. Kueue, Kuadrant/Limitador, RHCL and LWS are not installed at all [oc].
2. Only 2 InferenceServices exist (one Ready, one Stopped). There are no Notebooks, Ray, training, Kueue or LLMInferenceService objects, so every CR-state snippet here is untested against live objects [oc].
3. Few operators export useful metrics. The GPU Operator does (`gpu_operator_*`, ServiceMonitor present), and so does the Training Operator v1 (`training_operator_jobs_*`). KServe binds its metrics to 127.0.0.1. KubeRay runs without `--enable-metrics`. DSPO, TrustyAI and odh-model-controller expose only controller-runtime metrics [oc][S7][S8].
4. Our pinned kube-state-metrics v2.21.0 is the latest release (2026-12-09) and supports CustomResourceState. That feature is now feature-frozen in favour of `resource-state-metrics`, but it is still the only zero-new-component path [S1][S2][S3].
5. Kueue is the budget answer: nominal GPU quota vs reserved vs pending per ClusterQueue. The Red Hat build of Kueue operator turns on `enableClusterQueueResources` by itself. Per-namespace LocalQueue usage needs a feature gate the operator doesn't set, so read it with ksm CRS [S4][S6].
6. LiteLLM's Prometheus metrics are open source now. Only the managed-batch metrics are "Enterprise only". JWT/OIDC auth, however, needs an Enterprise license, and the default labels include `user_email`, `client_ip` and `user_agent` [S10][S11][S12].

Ranked recommendations:
1. **Adopt:** scrape the GPU Operator and node-status exporter. It costs 2 scrape jobs and adds GPU-stack health per node.
2. **Adopt:** ksm CRS for InferenceService, Notebook (with `last-activity`), RayCluster/RayJob, PyTorchJob/TrainJob and LLMInferenceService.
3. **Adopt, once Kueue is deployed on the target:** native `kueue_*` metrics plus LocalQueue CRS give a quota → reserved → allocated → busy funnel per client.
4. **Pilot:** MaaS for per-user tokens (as in the earlier research), and OpenLLMetry only for agent teams.
5. **Skip for now:** LiteLLM, Kubecost/OpenCost, Langfuse and Envoy AI Gateway. Each one duplicates our stack or adds a second identity plane.

## 2. CRDs on the cluster

294 CRDs are installed; the OpenShift AI-related groups are listed below [oc: `oc get crd`, `oc api-resources`].
Not present at all: `kueue.x-k8s.io`, `kuadrant.io`, `limitador.kuadrant.io`, `llamastack.io`, `codeflare.dev`
(CodeFlare is gone in 3.x; Ray goes straight to KubeRay) [oc]. The DSC lists `llamastackoperator: Managed` but has no
condition and no CRD for it. OGX (the Llama Stack successor) is Removed. My reading is that it was superseded in 3.5 **(uncertain)**.

Component releases from `datasciencecluster.status.components` [oc]: KServe v0.19.0, vLLM v0.24.0 (RHOAI-shipped;
our `fixtures/vllm.prom` v0.35.0 came from the custom `vllm-upstream` runtime of `aid-demo`), llm-d-router v0.10.0,
KubeRay 1.4.2, Kubeflow Trainer 2.1.0, Training Operator 1.9.0, Notebook Controller 1.10.0, Model Registry v0.3.10,
TrustyAI operator v1.37.0, KFP 2.16.0, Feast 0.65.0.

| CRD (storage version) | Group | State on sandbox | Useful status/spec fields | Native metrics | Grafana panel idea |
|---|---|---|---|---|---|
| InferenceService (v1beta1) | serving.kserve.io | Managed; 2 objects [oc] | conditions `Ready`, `PredictorReady`, `IngressReady`, `Stopped`; `status.url`; `status.deploymentMode`; `status.modelStatus.states.activeModelState` (enum Pending/Standby/Loading/Loaded/FailedToLoad); `modelStatus.lastFailureInfo.reason`; `spec.predictor.model.runtime`, `.modelFormat.name`, `.resources.requests["nvidia.com/gpu"]`, `min/maxReplicas`; annotations `serving.kserve.io/stop`, `opendatahub.io/hardware-profile-name` [oc] | Controller: no (bound to `127.0.0.1:8080`) [oc]. vLLM pods: yes; odh-model-controller auto-creates a ServiceMonitor per ISVC (owner ref `InferenceService`) [oc] | Model inventory table (runtime, format, profile, Ready, Stopped, GPU/replica) joined to the GPU holder table; "not Ready and not Stopped" counter |
| LLMInferenceService (v1alpha2) | serving.kserve.io | CRD present, 0 objects. Condition `KserveLLMInferenceServiceDependencies=False`: "Red Hat Connectivity Link not installed", plus "LeaderWorkerSet not installed" [oc] | conditions; `status.url`, `addresses`; `status.router.{gateways,scheduler}`, `status.workloads.{primary,prefill,scheduler}`; `spec.model.name/uri`, `spec.replicas`, `spec.prefill`, `spec.parallelism` [oc] | llm-d EPP `llm_d_epp_*` (earlier research) | llm-d deployments, Ready, replicas, prefill/decode split |
| ServingRuntime, ClusterServingRuntime, InferenceGraph, TrainedModel, ClusterStorageContainer, LLMInferenceServiceConfig | serving.kserve.io | 2 ServingRuntimes [oc] | runtime name, supported formats | no | Runtime column in the inventory (comes from the ISVC) |
| InferencePool (v1, and x-k8s v1alpha2) | inference.networking.k8s.io | 0 objects [oc] | `status.parents` (Gateway acceptance); `spec.endpointPickerRef`, `selector` [oc] | via EPP | Pool → EPP health (Accepted condition) |
| Notebook (v1) | kubeflow.org | Workbenches Managed; 0 objects [oc] | `status.readyReplicas`, `conditions`, `containerState` [oc]; annotations `kubeflow-resource-stopped` (RFC3339) and `notebooks.kubeflow.org/last-activity` (RFC3339) [S9]; GPU in `spec.template.spec.containers[0].resources` | `notebook_running{namespace}`, `notebook_create_total`, `notebook_culling_total` (source [S9]). Endpoint reachable, but no series with 0 notebooks; no ServiceMonitor [oc] | GPU notebooks by client: running/stopped, idle hours since last activity |
| RayCluster (v1) | ray.io | Ray Managed; 0 objects [oc] | `status.state` (ready/failed/suspended [S7]), `desiredGPU`, `desiredWorkerReplicas`, `readyWorkerReplicas`, `availableWorkerReplicas`, conditions [oc] | `kuberay_cluster_*` exist in 1.4.2 but need `--enable-metrics` (default false); RHOAI runs without it [oc][S7] | Ray clusters: desired GPU vs ready workers per client |
| RayJob, RayService, RayCronJob | ray.io | 0 objects [oc] | RayJob `jobStatus` (PENDING/RUNNING/STOPPED/SUCCEEDED/FAILED), `jobDeploymentStatus`, `startTime`/`endTime` [oc][S7] | as above | Job outcomes, run time |
| PyTorchJob (v1), plus TFJob, MPIJob, XGBoostJob, PaddleJob, JAXJob | kubeflow.org | Training Operator Managed [oc] | conditions (Created/Running/Restarting/Succeeded/Failed); `replicaStatuses` map Master/Worker → `active/succeeded/failed` [oc]; GPU in `spec.pytorchReplicaSpecs.Worker` | `training_operator_jobs_{created,deleted,successful,failed,restarted}_total{job_namespace,framework}` [S8]; PodMonitor present [oc] | Jobs started/failed per client; active GPU workers |
| TrainJob (v1alpha1), (Cluster)TrainingRuntime | trainer.kubeflow.org | Trainer Managed; 12 ClusterTrainingRuntimes [oc] | conditions; `status.jobsStatus[]` {name, active, ready, succeeded, failed, suspended}; `spec.trainer.numNodes`, `resourcesPerNode`; `spec.runtimeRef.name` [oc] | PodMonitor present [oc]; job-level metrics **(uncertain)** | TrainJobs by runtime and state per client |
| ClusterQueue, LocalQueue, Workload, ResourceFlavor, Cohort | kueue.x-k8s.io | **Not installed**; DSC `kueue: Removed`. `kueue-operator` v1.5.1 (stable-v1.5) available in redhat-operators [oc] | CQ `flavorsUsage/flavorsReservation[].resources[] {name,total,borrowed}`, pending/admitted/reserving counts; LQ the same, per namespace; Workload `spec.queueName`, `status.admission`, conditions `QuotaReserved`/`Admitted`/`Evicted` [S5] | Yes, rich `kueue_*` (section 4) [S4] | Quota vs used per client and flavor; pending GPU demand; admission wait |
| HardwareProfile (v1) | infrastructure.opendatahub.io | 2 profiles (`default-profile`, `gpu-profile` with `nvidia.com/gpu` 1..4) [oc] | `spec.identifiers[]`, `spec.scheduling.type` Node or Queue, `scheduling.kueue` (LocalQueue) [oc] | no | Profile column; which profiles route to Kueue |
| DataScienceCluster, DSCInitialization, `components.platform.opendatahub.io/*` (12 kinds), Monitoring/Auth/GatewayConfig | opendatahub.io family | `default-dsc` Ready [oc] | `spec.components.*.managementState`; conditions `<Component>Ready` with reason (e.g. `Removed`); `status.components.*.releases[]` (versions) [oc] | no | Platform row: component Ready/Removed matrix with versions |
| Monitoring (services.platform) | opendatahub.io | Ready, but `MonitoringStackAvailable=False (MetricsNotConfigured)`; Tempo/OTel/Perses not configured [oc] | conditions | n/a | Signals that the RHOAI built-in stack is off (no overlap today) |
| ModelRegistry (v1beta1) | modelregistry.opendatahub.io | Managed; 0 registries [oc] | conditions, `hosts` | Operator: secure `:8443` (authn), controller-runtime only **(uncertain)**; not reachable read-only [oc] | Registry Available (low value) |
| TrustyAIService, LMEvalJob, GuardrailsOrchestrator, NemoGuardrails, EvalHub | trustyai.opendatahub.io | Managed; 0 objects [oc] | TAS `phase`, `ready`; LMEvalJob `state`, `reason`, `results`; Guardrails `phase` [oc] | Operator: controller-runtime only [oc]. TrustyAIService serves fairness metrics `trustyai_spd`/`trustyai_dir` **(uncertain, not checked)** | Eval job outcomes; fairness only if TrustyAI is actually used |
| DataSciencePipelinesApplication | datasciencepipelinesapplications.opendatahub.io | 0 objects [oc] | `conditions`, `components` [oc] | DSPO: controller-runtime only [oc] | Skip |
| ClusterPolicy, NVIDIADriver | nvidia.com | `gpu-cluster-policy` state=ready [oc] | `status.state`, conditions Ready/Error [oc] | **Yes:** `gpu_operator_reconciliation_status`, `gpu_operator_gpu_nodes_total`, `gpu_operator_nodes_upgrades_*`, node-status `gpu_operator_node_{driver,toolkit,plugin,cuda}_ready`, `gpu_operator_node_device_plugin_devices_total` [oc] | GPU stack health per node; advertised GPUs vs GPUs seen by DCGM |
| ComputeDomain, ComputeDomainClique | resource.nvidia.com | present, 0 objects [oc] | DRA (multi-node NVLink, relevant to B300/GB-class) **(uncertain whether used on the target)** | no | Later |
| NodeFeatureDiscovery, NodeFeature(Rule/Group) | nfd.openshift.io / nfd.k8s-sigs.io | 1 NFD [oc] | conditions | NFD ServiceMonitor [oc] | Already covered by node labels in ksm |
| AuthConfig, Authorino | authorino.kuadrant.io | operator only (authorino-operator v1.4.5), 0 AuthConfigs [oc] | AuthConfig Ready | Authorino metrics **(uncertain)** | MaaS only |
| JobSet, FeatureStore, Account (NIM) | jobset.x-k8s.io, feast.dev, nim.opendatahub.io | 0 objects [oc] | conditions | JobSet ServiceMonitor [oc] | Skip |

Not scraped by us today, although ServiceMonitors exist [oc]: `nvidia-gpu-operator/{gpu-operator,nvidia-node-status-exporter}`,
`redhat-ods-applications/{odh-model-controller,model-serving-api,data-science-pipelines-operator,trustyai-service-operator}`,
and PodMonitors for the Trainer and Training Operator. User-workload monitoring is off (`cluster-monitoring-config` is absent),
so nobody scrapes these targets [oc].

## 3. Getting CRD state into Prometheus

### 3.1 kube-state-metrics CustomResourceState (CRS)

Facts [S1][S2]: flags `--custom-resource-state-config-file` or inline `--custom-resource-state-config`. The old config key
`custom_resource_config_file` was removed in v2.21.0. Metric types are Gauge (`path`, `valueFrom`, `labelsFromPath`,
`labelFromKey`, `nilIsZero`), StateSet and Info. Strings `"True"`/`"False"` become 1/0, and RFC3339 strings become Unix
timestamps. Quantities (`"2"`, `"512Gi"`) are parsed. A path that is an array or map emits one series per element. The path
syntax supports `"0"` indexing and `"[key=value]"` lookup. Default names are `kube_customresource_<name>`, and
`metricNamePrefix` overrides that. RBAC needs list/watch on `customresourcedefinitions` and on each resource. One entry per
GVK; duplicates are a startup error. ksm v2.21.0 is what `manifests/base/kube-state-metrics.yaml` pins, so no image change.

Changes to our base (not applied, a proposal):
- Add a ConfigMap `ksm-crs` mounted at `/etc/ksm/crs.yaml`, plus the arg `--custom-resource-state-config-file=/etc/ksm/crs.yaml`.
  Keep `--resources=namespaces,pods,nodes`.
- Extend ClusterRole `ai-infra-monitoring-kube-state-metrics` with `list, watch` on `apiextensions.k8s.io/customresourcedefinitions`
  and on each of `serving.kserve.io/{inferenceservices,llminferenceservices}`, `kubeflow.org/{notebooks,pytorchjobs}`,
  `ray.io/{rayclusters,rayjobs}`, `trainer.kubeflow.org/trainjobs`, and `kueue.x-k8s.io/{clusterqueues,localqueues,workloads}`.
- Every resource gets `namespace` from `metadata.namespace`, so the existing `namespace:client:info` join works unchanged.
- What ksm does when a configured CRD is absent (Kueue on the sandbox) **(uncertain)**. Test it on the sandbox first: that is
  exactly the target's situation before Kueue is installed.
- Use `errorLogV` on the Notebook resource: `kubeflow-resource-stopped` may hold a non-RFC3339 value in some flows **(uncertain)**.

Snippets (syntax per [S1]; field paths per the live CRD schemas [oc] and API types [S5][S7]; not run against real objects):

```yaml
kind: CustomResourceStateMetrics
spec:
  resources:
  # KServe InferenceService. Pods already carry GPU requests; this adds identity and state, incl. Stopped objects (no pod).
  - groupVersionKind: {group: serving.kserve.io, version: v1beta1, kind: InferenceService}
    metricNamePrefix: ocpai_isvc
    labelsFromPath: {namespace: [metadata, namespace], isvc: [metadata, name]}
    metrics:
    - name: info
      help: InferenceService identity
      each:
        type: Info
        info:
          labelsFromPath:
            runtime: [spec, predictor, model, runtime]
            model_format: [spec, predictor, model, modelFormat, name]
            deployment_mode: [status, deploymentMode]
            hardware_profile: [metadata, annotations, opendatahub.io/hardware-profile-name]
            url: [status, url]
    - name: condition
      help: Status conditions, 1 = True (Ready, PredictorReady, IngressReady, Stopped)
      each:
        type: Gauge
        gauge: {path: [status, conditions], labelsFromPath: {condition: [type]}, valueFrom: [status]}
    - name: model_state
      help: status.modelStatus.states.activeModelState
      each:
        type: StateSet
        stateSet:
          labelName: state
          path: [status, modelStatus, states, activeModelState]
          list: [Pending, Standby, Loading, Loaded, FailedToLoad]
    - name: gpu_requested_per_replica
      help: spec.predictor.model GPU request (custom-container predictors use another path)
      each:
        type: Gauge
        gauge: {path: [spec, predictor, model, resources, requests, nvidia.com/gpu], nilIsZero: true}
    - name: min_replicas
      help: spec.predictor.minReplicas
      each: {type: Gauge, gauge: {path: [spec, predictor, minReplicas], nilIsZero: true}}

  # llm-d (LLMInferenceService), once RHCL + LWS are installed.
  - groupVersionKind: {group: serving.kserve.io, version: v1alpha2, kind: LLMInferenceService}
    metricNamePrefix: ocpai_llmisvc
    labelsFromPath: {namespace: [metadata, namespace], llmisvc: [metadata, name]}
    metrics:
    - name: info
      help: LLMInferenceService identity
      each: {type: Info, info: {labelsFromPath: {model: [spec, model, name], url: [status, url]}}}
    - name: condition
      help: Status conditions, 1 = True
      each: {type: Gauge, gauge: {path: [status, conditions], labelsFromPath: {condition: [type]}, valueFrom: [status]}}
    - name: replicas
      help: spec.replicas
      each: {type: Gauge, gauge: {path: [spec, replicas], nilIsZero: true}}

  # Workbenches. Absent stopped_timestamp series = running.
  - groupVersionKind: {group: kubeflow.org, version: v1, kind: Notebook}
    metricNamePrefix: ocpai_notebook
    errorLogV: 10
    labelsFromPath: {namespace: [metadata, namespace], notebook: [metadata, name]}
    metrics:
    - name: stopped_timestamp_seconds
      help: kubeflow-resource-stopped annotation (RFC3339)
      each: {type: Gauge, gauge: {path: [metadata, annotations, kubeflow-resource-stopped]}}
    - name: last_activity_timestamp_seconds
      help: notebooks.kubeflow.org/last-activity annotation (RFC3339), set by the culler
      each: {type: Gauge, gauge: {path: [metadata, annotations, notebooks.kubeflow.org/last-activity]}}
    - name: ready_replicas
      help: status.readyReplicas
      each: {type: Gauge, gauge: {path: [status, readyReplicas], nilIsZero: true}}
    - name: gpu_limit
      help: GPU limit of the first (notebook) container
      each: {type: Gauge, gauge: {path: [spec, template, spec, containers, "0", resources, limits, nvidia.com/gpu], nilIsZero: true}}
    - name: info
      help: Notebook identity
      each: {type: Info, info: {labelsFromPath: {hardware_profile: [metadata, annotations, opendatahub.io/hardware-profile-name]}}}

  - groupVersionKind: {group: ray.io, version: v1, kind: RayCluster}
    metricNamePrefix: ocpai_raycluster
    labelsFromPath: {namespace: [metadata, namespace], raycluster: [metadata, name]}
    metrics:
    - name: desired_gpu
      help: status.desiredGPU (sum over head + workers)
      each: {type: Gauge, gauge: {path: [status, desiredGPU], nilIsZero: true}}
    - name: ready_workers
      help: status.readyWorkerReplicas
      each: {type: Gauge, gauge: {path: [status, readyWorkerReplicas], nilIsZero: true}}
    - name: desired_workers
      help: status.desiredWorkerReplicas
      each: {type: Gauge, gauge: {path: [status, desiredWorkerReplicas], nilIsZero: true}}
    - name: state
      help: status.state
      each: {type: StateSet, stateSet: {labelName: state, path: [status, state], list: [ready, failed, suspended]}}

  - groupVersionKind: {group: ray.io, version: v1, kind: RayJob}
    metricNamePrefix: ocpai_rayjob
    labelsFromPath: {namespace: [metadata, namespace], rayjob: [metadata, name]}
    metrics:
    - name: status
      help: status.jobStatus
      each: {type: StateSet, stateSet: {labelName: status, path: [status, jobStatus], list: [PENDING, RUNNING, STOPPED, SUCCEEDED, FAILED]}}

  - groupVersionKind: {group: kubeflow.org, version: v1, kind: PyTorchJob}
    metricNamePrefix: ocpai_pytorchjob
    labelsFromPath: {namespace: [metadata, namespace], job: [metadata, name]}
    metrics:
    - name: condition
      help: Created/Running/Restarting/Succeeded/Failed, 1 = True
      each: {type: Gauge, gauge: {path: [status, conditions], labelsFromPath: {condition: [type]}, valueFrom: [status]}}
    - name: replicas_active
      help: status.replicaStatuses.<type>.active
      each: {type: Gauge, gauge: {path: [status, replicaStatuses], labelFromKey: replica_type, valueFrom: [active], nilIsZero: true}}
    - name: worker_gpu_limit
      help: GPU limit per Worker replica (first container)
      each: {type: Gauge, gauge: {path: [spec, pytorchReplicaSpecs, Worker, template, spec, containers, "0", resources, limits, nvidia.com/gpu], nilIsZero: true}}

  - groupVersionKind: {group: trainer.kubeflow.org, version: v1alpha1, kind: TrainJob}
    metricNamePrefix: ocpai_trainjob
    labelsFromPath: {namespace: [metadata, namespace], job: [metadata, name], runtime: [spec, runtimeRef, name]}
    metrics:
    - name: condition
      help: TrainJob conditions, 1 = True
      each: {type: Gauge, gauge: {path: [status, conditions], labelsFromPath: {condition: [type]}, valueFrom: [status]}}
    - name: jobs_active
      help: status.jobsStatus[].active per replicated job
      each: {type: Gauge, gauge: {path: [status, jobsStatus], labelsFromPath: {replicated_job: [name]}, valueFrom: [active]}}
    - name: gpu_per_node
      help: spec.trainer.resourcesPerNode.limits nvidia.com/gpu
      each: {type: Gauge, gauge: {path: [spec, trainer, resourcesPerNode, limits, nvidia.com/gpu], nilIsZero: true}}
    - name: num_nodes
      help: spec.trainer.numNodes
      each: {type: Gauge, gauge: {path: [spec, trainer, numNodes], nilIsZero: true}}

  # Kueue: per-namespace usage (native LocalQueue metrics need a gate the Red Hat operator does not set, section 4).
  - groupVersionKind: {group: kueue.x-k8s.io, version: v1beta2, kind: LocalQueue}
    metricNamePrefix: ocpai_localqueue
    labelsFromPath: {namespace: [metadata, namespace], local_queue: [metadata, name], cluster_queue: [spec, clusterQueue]}
    metrics:
    - name: gpu_usage
      help: status.flavorsUsage[].resources[name=nvidia.com/gpu].total (admitted)
      each: {type: Gauge, gauge: {path: [status, flavorsUsage], labelsFromPath: {flavor: [name]}, valueFrom: [resources, "[name=nvidia.com/gpu]", total]}}
    - name: gpu_reservation
      help: status.flavorsReservation[]... (quota reserved)
      each: {type: Gauge, gauge: {path: [status, flavorsReservation], labelsFromPath: {flavor: [name]}, valueFrom: [resources, "[name=nvidia.com/gpu]", total]}}
    - name: pending_workloads
      help: status.pendingWorkloads
      each: {type: Gauge, gauge: {path: [status, pendingWorkloads], nilIsZero: true}}
  - groupVersionKind: {group: kueue.x-k8s.io, version: v1beta2, kind: ClusterQueue}
    metricNamePrefix: ocpai_clusterqueue
    labelsFromPath: {cluster_queue: [metadata, name]}
    metrics:
    - name: info
      help: ClusterQueue owner, from metadata.labels.client
      each: {type: Info, info: {labelsFromPath: {client: [metadata, labels, client], cohort: [spec, cohortName]}}}
```

Notes:
- Kueue v1beta2 is the storage version on upstream main [S5]. Confirm what kueue-operator 1.5 serves with `oc get crd clusterqueues.kueue.x-k8s.io` after install **(uncertain)**.
- `valueFrom` with `"[name=nvidia.com/gpu]"` follows the documented path syntax [S1]. Lookup inside `valueFrom` is not shown in the docs examples **(uncertain)**. Test it with a promtool-free check: `curl ksm:8080/metrics | grep ocpai_localqueue`.

### 3.2 Native operator metrics

| Component | Metrics | Reachable on sandbox | Attribution |
|---|---|---|---|
| GPU Operator | `gpu_operator_reconciliation_status`, `_gpu_nodes_total`, `_nodes_upgrades_{pending,in_progress,done,failed}`, `_openshift_driver_toolkit_*` (svc `gpu-operator:8080`); node-status `gpu_operator_node_{driver,toolkit,plugin,cuda}_ready`, `_device_plugin_devices_total`, `_nvidia_pci_devices_total` (svc `nvidia-node-status-exporter:8000`) | yes, plain HTTP [oc] | per node; joins the `node` label of the fleet dashboard |
| Kueue (Red Hat build) | section 4 [S4]; TLS `:8443`. The operator creates the ServiceMonitor when the CRD exists [S6] | not installed [oc] | `cluster_queue`, plus LocalQueue `namespace` → `namespace:client:info` |
| Training Operator v1 | `training_operator_jobs_{created,deleted,successful,failed,restarted}_total{job_namespace,framework}` [S8] | PodMonitor present [oc]; series appear on first job | `label_replace(job_namespace → namespace)` then join the client |
| Notebook controller | `notebook_running{namespace}`, `notebook_create_total`, `notebook_create_failed_total`, `notebook_culling_total{namespace,name}`, `last_notebook_culling_timestamp_seconds` [S9] | svc `notebook-controller-service:8080` serves controller-runtime metrics only, with 0 notebooks [oc]; no ServiceMonitor | `namespace` |
| KubeRay 1.4.2 | `kuberay_cluster_info`, `kuberay_cluster_condition_provisioned`, `kuberay_cluster_provisioned_duration_seconds`, `kuberay_job_*`, `kuberay_service_*` [S7]. None carries GPU counts | off: RHOAI passes only `--metrics-cert-path` [oc]; `--enable-metrics` defaults to false [S7] | `namespace`; CRS is better (desiredGPU) |
| KServe / llmisvc controller | controller-runtime | bound to `127.0.0.1` [oc]: not scrapeable without changing the managed Deployment (don't) | n/a |
| Model Registry operator | controller-runtime via secure `:8443` **(uncertain content)** | needs an authorized SA token [oc] | n/a, low value |
| DSPO, TrustyAI operator, odh-model-controller | controller-runtime only [oc] | yes | n/a |

Scraping a TLS, auth-protected endpoint (Kueue, Model Registry) from Prometheus A needs `scheme: https`, the service CA
(`/var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt`), `authorization.credentials_file` with the SA token, and
`nonResourceURLs: [/metrics] verbs: [get]` in the Prometheus ClusterRole **(uncertain whether kueue-operator's metrics RBAC
expects a specific SA; it ships `clusterrole-metrics-reader` [S6])**.

## 4. Kueue and budgets

Why it matters: our dashboards measure allocated vs busy GPU, and Kueue adds the layer above that: what each team
was promised. The full funnel per client becomes **nominal quota → reserved (admitted) → allocated (running pods) → busy (DCGM)**,
plus **pending** (demand the quota refused). Each gap tells a different budget story:

| Gap | Meaning | Source |
|---|---|---|
| quota − reserved | Promised but unused; lendable to the cohort | `kueue_cluster_queue_nominal_quota` − `kueue_cluster_queue_resource_reservation` [S4] |
| reserved − allocated | Admitted but pods not running yet (image pull, scheduling) | Kueue reservation vs our `client:gpu_allocated:count` |
| allocated − busy | Our existing idle GPU-hours | existing rules |
| pending > 0 for long | Quota too small: an argument for more budget | `kueue_cluster_queue_resource_pending{resource="nvidia.com/gpu"}`, `kueue_pending_workloads{status="inadmissible"}` [S4] |
| allocated − reserved | GPU pods that bypass Kueue (no queue label) | our pods minus Kueue usage |

Verified facts:
- `kueue_cluster_queue_nominal_quota`, `_resource_usage`, `_resource_reservation`, `_borrowing_limit` and `_lending_limit` (labels `cohort, cluster_queue, flavor, resource`) appear only if `metrics.enableClusterQueueResources` is on [S4]. The Red Hat kueue-operator hard-codes it to `true` [S6].
- Always on: `kueue_pending_workloads{cluster_queue,status}`, `kueue_admitted_active_workloads`, `kueue_cluster_queue_resource_pending{cluster_queue,resource}`, `kueue_admission_wait_time_seconds`, `kueue_cluster_queue_status`, `kueue_evicted_workloads_total` and `kueue_preempted_workloads_total` [S4].
- `kueue_local_queue_*` (including `_resource_usage{namespace,name,flavor,resource}`) needs the `LocalQueueMetrics` feature gate [S4]. The operator's `buildFeatureGates` does not set it [S6]. Hence the LocalQueue CRS snippet in 3.1.
- Custom metric labels (`CustomMetricLabels`, beta and default-on in Kueue 0.21; alpha via `spec...metrics.customLabels` in kueue-operator 1.5) can copy a ClusterQueue/LocalQueue label such as `client` into metrics as `custom_client` [S6]. That is an alternative to the ClusterQueue info CRS.
- RHOAI ties in through HardwareProfiles with `scheduling.type: Queue` and `scheduling.kueue` (a LocalQueue) [oc]. Workloads must carry `kueue.x-k8s.io/queue-name` **(uncertain how each RHOAI workload type sets it in 3.x)**.
- Latest upstream: Kueue v0.21.1 (2026-12-10); the operator's default channel is stable-v1.5 → v1.5.1 [oc]. In RHOAI 3.x the DSC `kueue` component is expected to be `Unmanaged`, with the Red Hat build of Kueue operator installed separately **(uncertain, docs.redhat.com not readable)**.

Attribution design: give each client one ClusterQueue labelled `client=<name>` with `namespaceSelector: {matchLabels: {client: <name>}}`,
and one LocalQueue per namespace. This reuses the namespace label that is already link 1 of our chain. If several clients share a
ClusterQueue, there is no per-client quota at all, only fair-share weights. Then show per-client usage from LocalQueues,
and leave quota at ClusterQueue level.

Rules (untested; follow the `client:*` and `_v1:1h` conventions in `rules/`):

```yaml
# Prometheus A, group gpu-attribution (1m)
- record: client:kueue_gpu_quota:sum          # promised GPUs
  expr: |
    sum by (client, flavor) (
      kueue_cluster_queue_nominal_quota{resource="nvidia.com/gpu"}
      * on (cluster_queue) group_left (client) ocpai_clusterqueue_info
    )
- record: client:kueue_gpu_reserved:sum       # admitted, per namespace via LocalQueue
  expr: |
    sum by (client, flavor) (
      ocpai_localqueue_gpu_reservation * on (namespace) group_left (client) namespace:client:info
    )
- record: client:kueue_gpu_pending:sum
  expr: |
    sum by (client) (
      kueue_cluster_queue_resource_pending{resource="nvidia.com/gpu"}
      * on (cluster_queue) group_left (client) ocpai_clusterqueue_info
    )
# Prometheus B (finalized), same pattern as client:gpu_allocated_hours_v1:1h
- record: client:gpu_quota_hours_v1:1h
  expr: sum by (client) (sum_over_time(client:kueue_gpu_quota:sum[1h] offset 1m)) / 60 and on () (minute() == 0)
```
The `client:kueue_*` rules must sit in the 1m `gpu-attribution` group, because the hourly rule counts samples, as
`hourly.rules.yaml` already assumes. Add promtool tests. Note that `ocpai_clusterqueue_info` also carries `cohort`.
Aggregate it with `group by (cluster_queue, client)` first, or the join fails on many-to-many matching.

## 5. LiteLLM

Version checked: v1.113.4 (2026-12-13); docs page fetched on 2026-12-14 [S10].

### 5.1 Metrics (all exposed as `<name>_total` for counters [S10])

| Metric | Type | Labels (default) | Note |
|---|---|---|---|
| `litellm_spend_metric` | counter | end_user, hashed_api_key, api_key_alias, model, team, team_alias, user, user_email, client_ip, user_agent, requested_model, model_id, api_provider, service_tier | Spend comes from the price map; set a custom price for self-hosted models |
| `litellm_total_tokens_metric`, `litellm_input_tokens_metric`, `litellm_output_tokens_metric` | counter | end_user, hashed_api_key, api_key_alias, model, team, team_alias, user, user_email, requested_model, model_id, api_provider | The name is `litellm_total_tokens_metric`, not `litellm_total_tokens` |
| `litellm_input_cached_tokens_metric`, `litellm_output_reasoning_tokens_metric` (and others) | counter | same as input/output | Sparse |
| `litellm_proxy_total_requests_metric`, `litellm_proxy_failed_requests_metric` | counter | end_user, hashed_api_key, api_key_alias, requested_model, team, team_alias, user, user_email, status_code / exception_*, route, client_ip, user_agent | `litellm_requests_metric` is deprecated |
| `litellm_deployment_{success_responses,failure_responses,total_requests}` | counter | model_group, requested_model, litellm_model_name, model_id, api_base, api_provider, hashed_api_key, api_key_alias, team, team_alias, client_ip, user_agent | Per backend (per ISVC) |
| `litellm_deployment_state` (0/1/2), `litellm_deployment_latency_per_output_token`, `_cooled_down`, `_successful_fallbacks`, `_failed_fallbacks` | gauge/counter | model, model_id, api_base | Backend health |
| `litellm_request_total_latency_metric`, `litellm_llm_api_latency_metric`, `litellm_llm_api_time_to_first_token_metric`, `litellm_request_queue_time_seconds`, `litellm_overhead_latency_metric` | histogram | model_group, end_user, hashed_api_key, api_key_alias, requested_model, team, team_alias, user, model, model_id, api_provider(, service_tier) | Caller identity is switchable to `user_email` |
| `litellm_{team,api_key,user,org,customer}_max_budget_metric`, `litellm_remaining_*_budget_metric`, `*_budget_remaining_hours_metric` | gauge | team/team_alias, hashed_api_key/api_key_alias, user, org_id, end_user | `prometheus_initialize_budget_metrics: true` emits them for idle entities |
| `litellm_remaining_api_key_{requests,tokens}_for_model` | gauge | hashed_api_key, api_key_alias, model, model_id | Only with per-key rpm/tpm |
| `litellm_in_flight_requests`, `litellm_admission_*` | gauge/counter | per worker | Proxy saturation |
| `litellm_guardrail_*`, `litellm_mcp_tool_calls_total`, `litellm_cache_*` | various | various | Optional |

Open source vs Enterprise [S10][S11][S12]:
- Open source: all of the above. Only the managed-batch metrics (`litellm_managed_batch_*`, `litellm_check_batch_cost_*`) are marked "Enterprise only". `litellm/integrations/prometheus.py` on main contains no `premium_user` check. Prometheus used to be an Enterprise feature; I did not pin down in which version that changed **(uncertain)**.
- Enterprise: JWT-based auth ("requires a LiteLLM Enterprise license", which also covers Kubernetes ServiceAccount token auth); SSO for the admin UI above 5 users; audit logs; tag budgets; per-team logging.
- Official dashboards are in the repo [S13]: "LiteLLM v2" (7 panels), "All Prometheus Metrics" (105 panels, 134 families) and "GenAI (OpenTelemetry)" (10 panels). They are importable as JSON, so they work air-gapped.

### 5.2 User identity

- Virtual keys (`sk-...`, stored hashed in Postgres) belong to an internal user, a team and an organization. Budgets and rpm/tpm limits are enforced on each of them. `end_user` is the OpenAI `user` field or a header: client-asserted, not authenticated [S10]. It is off in Prometheus by default (`enable_end_user_cost_tracking_prometheus_only`) and capped at 10000 series per metric.
- OIDC/JWT from Keycloak: possible, but Enterprise [S12]. The sandbox runs Red Hat build of Keycloak 26.6.9 (`docs/dev/sandbox-versions.md`).
- The OpenShift OAuth server issues opaque `sha256~` tokens, not JWTs, so LiteLLM cannot validate them as JWTs. You would need Keycloak, or OpenShift 4.20 external OIDC **(uncertain for the target)**.
- Without Enterprise, the open-source path is one virtual key per user or team, issued by an admin or a self-service UI. That is a second identity store next to OpenShift.

### 5.3 Deployment on OpenShift, air-gapped

- Image `ghcr.io/berriai/litellm` (mirror it). The Helm chart ships no database: you need your own PostgreSQL for keys, teams and budgets, plus Redis for multi-replica rate-limit coordination [S14]. It is not Red Hat-supported, and its OpenShift SCC compatibility (random UID) is untested **(uncertain)**.
- Air-gap settings: `LITELLM_LOCAL_MODEL_COST_MAP=True`, otherwise it fetches the price map from GitHub at start [S14]. Chart `billingMetrics.enabled: false` (default; it points at telemetry.litellm.ai) [S14]. Set `input_cost_per_token` / `output_cost_per_token` per model to an internal price, or leave spend at 0 **(uncertain field names for v1.113)**.
- Placement: `client → Route → LiteLLM → http://<isvc>-predictor.<ns>.svc` (provider `hosted_vllm/`, OpenAI-compatible), or → the llm-d Gateway/InferencePool URL. For KServe with `enable-auth`, LiteLLM must present a SA token as `api_key` (one identity for all callers). LiteLLM in front of llm-d hides the caller from the EPP, unless LiteLLM forwards a `x-llm-d-inference-fairness-id` header **(uncertain support for static per-team headers)**.
- Metrics: use the dedicated metrics port (`--prometheus_metrics_port 4001`, since v1.101.0). It has no auth, so it needs a NetworkPolicy. Add one scrape job to Prometheus A [S10].

### 5.4 Cardinality and privacy

- Spend and request metrics carry `user_email`, `client_ip` and `user_agent` by default [S10]. In our 30-day Prometheus A that is personal data. Set `prometheus_exclude_labels: [user_email, client_ip, user_agent, end_user]`, and also drop them with `metric_relabel_configs` as a second guard.
- Every label multiplies series: keys × models × teams × status. Cap it with `prometheus_metrics_max_series_per_metric` (overflow goes to an `other` series, so sums stay exact) and `prometheus_metrics_ttl_seconds`. The TTL is ignored in multi-process mode [S10]. Keep only `team, model` in anything finalized to Prometheus B.

### 5.5 LiteLLM vs OpenShift AI MaaS (Kuadrant/Limitador)

| | LiteLLM (OSS) | MaaS (RHOAI 3.4+, from the earlier research) |
|---|---|---|
| Support | community / BerriAI commercial | Red Hat, part of RHOAI; needs RHCL (catalog has rhcl-operator v1.4.3 [oc]) |
| Identity | own key DB; JWT/OIDC is Enterprise | OpenShift identity via Authorino; API keys in PostgreSQL |
| Tokens in Prometheus | input/output/cached split, per key/team/model | `authorized_hits_total{user,subscription,model}` = total tokens only; per-user label off by default |
| Budgets | in money, hard-enforced per key/team/user/org | token rate limits (TokenRateLimitPolicy) per subscription; no money |
| Per-user detail | Prometheus labels (risky) | structured access logs in Loki (tech preview) |
| Fit for vLLM/llm-d on RHOAI | an extra hop; hides the caller from llm-d | native Gateway API path to KServe/llm-d |
| Extra features | multi-provider routing, fallbacks, response cache, guardrails, UI | subscriptions/tiers in the RHOAI dashboard (`maas-ui` is deployed [oc]) |

Verdict: **skip** LiteLLM unless the platform must route to external providers, or needs hard money budgets that MaaS doesn't
offer. If it is piloted, scrape only `litellm_{input,output}_tokens_metric` and `litellm_spend_metric` by `team, requested_model`,
map `team` to our `client` through a small info series, and keep keys and emails out.

## 6. Other tools

| Tool | What it adds to Grafana | Duplicates ours? | Air-gapped weight on OpenShift | Recommendation |
|---|---|---|---|---|
| GPU Operator + node-status exporter metrics | Driver/toolkit/plugin/CUDA readiness per node, advertised GPUs, upgrade state | No | None: already running, ServiceMonitors exist [oc] | **Adopt** |
| ksm CRS (above) | Object state: ISVC, notebooks, Ray, jobs, Kueue LocalQueue | No | None: same ksm image | **Adopt** |
| Red Hat build of Kueue | Quota/reservation/pending/wait metrics | No, it is the missing budget layer | 1 operator from redhat-operators (v1.5.1) + cert-manager (present) [oc] | **Adopt** when the target uses quotas |
| OpenShift AI MaaS | Per-user/subscription tokens and limits | Partly (token counts) | RHCL + Authorino + PostgreSQL; Red Hat-supported | **Pilot** (earlier research) |
| RHOAI Monitoring service (COO MonitoringStack, Perses, Tempo, OTel) | RHOAI's own metrics/traces stack | Yes, for metrics | COO v1.5.6 in catalog [oc]; currently `MetricsNotConfigured` [oc] | **Skip** for metrics; consider it only for Tempo traces |
| OpenLLMetry / Traceloop SDK | OTel GenAI spans from agent apps (LangChain, LlamaIndex, OpenAI SDK) | No (traces) | A library in app images; needs an OTel collector + Tempo (Red Hat operators in catalog [oc]) | **Pilot** for agent teams only |
| Langfuse (self-hosted) | Prompt/trace UI, evals, per-user cost | Partly (tokens/cost) | Heavy: web + worker + PostgreSQL + ClickHouse + Redis/Valkey + S3 [S15]. Some features need a license key | **Skip** (or a team-owned pilot outside this package) |
| Envoy AI Gateway | `gen_ai_client_token_usage` with header-derived labels | Partly | A second Envoy Gateway next to OpenShift's Istio-based Gateway API; not supported | **Skip** |
| OpenCost / Kubecost | Currency cost per namespace/pod incl. GPU | Mostly: OpenCost already reads `DCGM_FI_PROF_GR_ENGINE_ACTIVE` for GPU usage [S16], our busy metric. Pricing is on-prem custom CSV | OpenCost: 1 pod + Prometheus. Kubecost operator v3.3.2 in certified-operators [oc]; Kubecost UI is commercial **(uncertain license limits)** | **Skip**; revisit if management wants currency instead of GPU-hours |
| NVIDIA DCGM Grafana dashboard (grafana.com 12239) | Generic per-GPU panels | Yes (our fleet dashboard is better attributed) | JSON import | **Skip** |
| OpenShift console NVIDIA GPU plugin | GPU cards in the OCP console | Partly | Console plugin from the GPU Operator **(uncertain packaging)** | Optional, outside the package |
| DCGM diagnostics (`dcgmi diag`) / GPU health checks | Active health tests, which complement Xid alerts | No | Run in the DCGM pod; no new image | **Pilot** as a runbook, not a dashboard |
| Kepler / power monitoring | Per-pod power (estimated) | Yes for GPUs (DCGM measures power) | Operator | **Skip** |
| llm-d Workload Variant Autoscaler | Autoscaling signals for llm-d | No | DSC `kserve.wva: Removed` [oc] | Later, with llm-d |

## 7. Concrete proposed additions

New scrape jobs (Prometheus A, `config/prometheus-raw.yml`):
- `gpu-operator`: endpointslices in `nvidia-gpu-operator`, keep ports `gpu-operator-metrics` (8080) and `node-status` (8000) [oc].
- `kueue` (when installed): HTTPS `:8443` with service CA and SA token (3.2).
- `training-operator`: pod `kubeflow-training-operator` in `redhat-ods-applications` **(uncertain metrics port)**.

New ksm config: section 3.1 plus the RBAC rows. New recording rules: section 4, plus:
- `node:gpu_advertised:count = max by (node) (gpu_operator_node_device_plugin_devices_total)` (relabel `instance` to `node` **(uncertain which label the exporter uses)**).
- `client:notebook_gpu_idle:count = count by (client) ((time() - ocpai_notebook_last_activity_timestamp_seconds > 4*3600) and on (namespace, notebook) (ocpai_notebook_gpu_limit > 0) unless on (namespace, notebook) ocpai_notebook_stopped_timestamp_seconds) * on (namespace) group_left (client) namespace:client:info` (rewrite with an explicit `sum by` before running it).
- `isvc:not_ready:bool = ocpai_isvc_condition{condition="Ready"} == 0 unless on (namespace, isvc) ocpai_isvc_condition{condition="Stopped"} == 1`.

| Dashboard | Panel | Query basis |
|---|---|---|
| GPU fleet | "GPU stack per node": driver/toolkit/plugin/CUDA ready, advertised vs DCGM GPUs | `gpu_operator_node_*_ready`, `node:gpu_advertised:count` vs `count by (node) (DCGM_FI_DEV_GPU_TEMP)` |
| GPU fleet | Holder table: add ISVC runtime, format, hardware profile, Ready | join `ocpai_isvc_info` on (namespace, isvc = pod label `serving.kserve.io/inferenceservice`) |
| GPU fleet | GPU Operator upgrades / reconcile status (stat) | `gpu_operator_reconciliation_status`, `gpu_operator_nodes_upgrades_*` |
| GPU clients | Quota → reserved → allocated → busy per client (bar gauge) | `client:kueue_gpu_quota:sum`, `client:kueue_gpu_reserved:sum`, `client:gpu_allocated:count`, `client:gpu_busy:sum` |
| GPU clients | Pending GPU demand and admission wait p95 per client | `client:kueue_gpu_pending:sum`, `kueue_admission_wait_time_seconds` |
| GPU clients | Finalized quota-hours next to allocated/busy hours (Prometheus B) | `client:gpu_quota_hours_v1:1h` |
| GPU clients | Idle GPU notebooks (> 4 h since last activity) | `client:notebook_gpu_idle:count` + table of names |
| GPU clients | GPU outside Kueue | `client:gpu_allocated:count − client:kueue_gpu_reserved:sum` |
| Serving and platform | Model inventory: ISVC/LLMISVC state, Stopped, model state, replicas | `ocpai_isvc_*`, `ocpai_llmisvc_*` |
| Serving and platform | Ray clusters desired GPU vs ready workers; RayJob states | `ocpai_raycluster_*`, `ocpai_rayjob_status` |
| Serving and platform | Training jobs by condition; created/failed rate | `ocpai_pytorchjob_condition`, `ocpai_trainjob_condition`, `training_operator_jobs_*_total` |
| Serving and platform | RHOAI component matrix (Ready/Removed, versions) | CRS on `DataScienceCluster` `status.conditions` (one more resource entry; cluster-scoped) |

Alerts: `IsvcNotReady` (`isvc:not_ready:bool` for 15m), `NotebookGpuIdle` (feeds the existing `ClientGpuIdle` story),
`KueueGpuPending` (`client:kueue_gpu_pending:sum > 0` for 30m), `GpuOperatorNodeNotReady` (`gpu_operator_node_driver_ready == 0` for 10m).

## 8. Sources

- [oc] Sandbox, 2026-12-14, read-only: `oc get crd`, `oc api-resources`, `oc get datasciencecluster/dscinitialization/monitorings -o json`, `oc get servicemonitor,podmonitor -A`, `oc get svc,deploy -n redhat-ods-applications`, `oc get isvc -A -o json`, `oc get crd <name> -o json` (status schemas), `oc explain`, `oc get packagemanifest -n openshift-marketplace`, `oc get csv -A`, `oc get --raw /api/v1/namespaces/<ns>/services/<svc>:<port>/proxy/metrics`.
- [S1] ksm CustomResourceState docs (main): https://github.com/kubernetes/kube-state-metrics/blob/main/docs/metrics/extend/customresourcestate-metrics.md
- [S2] ksm release v2.21.0 (2026-12-09): https://github.com/kubernetes/kube-state-metrics/releases/tag/v2.21.0
- [S3] resource-state-metrics: https://github.com/kubernetes-sigs/resource-state-metrics
- [S4] Kueue Prometheus metrics reference (main; latest release v0.21.1, 2026-12-10): https://github.com/kubernetes-sigs/kueue/blob/main/site/content/en/docs/reference/metrics.md
- [S5] Kueue API types v1beta2: https://github.com/kubernetes-sigs/kueue/tree/main/apis/kueue/v1beta2 (`localqueue_types.go`, `clusterqueue_types.go`, `workload_types.go`)
- [S6] Red Hat build of Kueue operator: https://github.com/openshift/kueue-operator/blob/main/pkg/configmap/configmap.go (`EnableClusterQueueResources: true`, feature gates), https://github.com/openshift/kueue-operator/blob/main/pkg/operator/target_config_reconciler.go (ServiceMonitor), https://github.com/openshift/kueue-operator/blob/main/docs/plans/features/custom-metrics.md
- [S7] KubeRay v1.4.2: https://github.com/ray-project/kuberay/tree/v1.4.2/ray-operator/controllers/ray/metrics , https://github.com/ray-project/kuberay/blob/v1.4.2/ray-operator/main.go (`--enable-metrics` default false), https://github.com/ray-project/kuberay/blob/v1.4.2/ray-operator/apis/ray/v1/raycluster_types.go , `rayjob_types.go`
- [S8] Training Operator v1.9.0 metrics: https://github.com/kubeflow/trainer/blob/v1.9.0/pkg/common/metrics.go
- [S9] Notebook controller (ODH fork): https://github.com/opendatahub-io/kubeflow/blob/main/components/notebook-controller/pkg/metrics/metrics.go , https://github.com/opendatahub-io/kubeflow/blob/main/components/notebook-controller/pkg/culler/culler.go
- [S10] LiteLLM Prometheus docs (fetched 2026-12-14; release v1.113.4): https://docs.litellm.ai/docs/proxy/prometheus
- [S11] LiteLLM Prometheus integration source: https://github.com/BerriAI/litellm/blob/main/litellm/integrations/prometheus.py
- [S12] LiteLLM Enterprise features: https://docs.litellm.ai/docs/enterprise ; JWT auth (Enterprise): https://docs.litellm.ai/docs/proxy/token_auth
- [S13] LiteLLM Grafana dashboards: https://github.com/BerriAI/litellm/tree/main/litellm/integrations/prometheus_helpers/grafana_dashboards
- [S14] LiteLLM Helm values: https://github.com/BerriAI/litellm/blob/main/litellm/deploy/helm/litellm/values.yaml ; offline cost map: https://github.com/BerriAI/litellm/blob/main/litellm/litellm_core_utils/get_model_cost_map.py
- [S15] Langfuse self-hosting architecture (release v4.98.0, 2026-12-11): https://langfuse.com/self-hosting
- [S16] OpenCost GPU allocation (`DCGM_FI_PROF_GR_ENGINE_ACTIVE`), release v1.121.5: https://github.com/opencost/opencost/blob/develop/pkg/costmodel/allocation_helpers.go , https://github.com/opencost/opencost/blob/develop/pkg/costmodel/metrics.go
- MaaS, Kuadrant, Envoy AI Gateway, llm-d, vLLM, DCGM: see sources S11–S35 in `docs/dev/research/2026-12-14-llm-agent-observability.md`.

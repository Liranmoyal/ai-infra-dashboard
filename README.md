<div align="center">

# AI Infra Dashboard

**GPU usage per client on OpenShift AI.**<br/>
Who holds each GPU, how much of it they really use, what it costs in GPU-hours,<br/>
and whether the hardware, the serving stack and the scheduler are healthy.

![OpenShift 4.20](https://img.shields.io/badge/OpenShift-4.20-EE0000?logo=redhatopenshift&logoColor=white)
![OpenShift AI 3.x](https://img.shields.io/badge/OpenShift%20AI-3.x-EE0000?logo=redhat&logoColor=white)
![NVIDIA DCGM](https://img.shields.io/badge/NVIDIA-DCGM-76B900?logo=nvidia&logoColor=white)
![Prometheus](https://img.shields.io/badge/Prometheus-30d%20raw%20%2B%20180d%20hourly-E6522C?logo=prometheus&logoColor=white)
![Grafana](https://img.shields.io/badge/Grafana-3%20dashboards-F46800?logo=grafana&logoColor=white)
![Alerts](https://img.shields.io/badge/alerts-68%20in%207%20layers-blue)
![Air-gapped](https://img.shields.io/badge/install-air--gapped%20tarball%20%7C%20Helm-555)

[Deploy](docs/install.md) ·
[Operations](docs/operations.md) ·
[Runbooks](docs/runbooks.md) ·
[Architecture](docs/architecture.md) ·
[Limits](docs/limitations.md)

</div>

Two Prometheus instances (A: raw, 30 days; B: finalized hourly GPU-hours per client, 180 days), kube-state-metrics, Grafana with four dashboards (Start here is the home page), recording and alert rules, all in namespace `ai-infra-monitoring`. Cluster-wide monitoring is left alone. Built for L40, RTX 6000 and B300 with the NVIDIA GPU Operator, vLLM (KServe), llm-d, Kueue and Loki.

## What it answers

| Question | Where |
|----------|-------|
| Which user, namespace and model is on each GPU right now, and is it busy? | **GPU fleet** dashboard |
| How many GPU-hours did each client hold, use and waste this month? | **GPU clients** dashboard (finalized hours, 180 days) |
| Who holds GPUs without using them? | `ClientGpuIdle` and `WorkbenchGpuIdle` alerts and the "Teams wasting the most GPU time" ranking |
| Is an OpenShift AI component or model server not ready? Who uses MaaS tokens, and is MaaS refusing or failing requests? | **Serving and platform** dashboard, row "OpenShift AI and MaaS"; `RhoaiComponentNotReady`, `InferenceServiceNotReady`, `Maas*` alerts |
| Is the fleet, a GPU model or a Kueue quota at 80% / 90%? | `GpuModelCapacity`, `KueueQuotaUsage` alerts |
| When will a GPU model reach 80% / 90%? | **GPU fleet** dashboard, Capacity forecast row (30-day linear projection) |
| Are models answering in time (TTFT, inter-token latency, errors)? | **Serving and platform** dashboard, SLO burn-rate alerts |
| Is a GPU failing (Xid, ECC, row remap, PCIe, heat), or missing? | Hardware alerts with a link to the panel that explains each |

## Dashboards

**GPU fleet**: every GPU, who holds it (user, namespace, pod, served model), how busy it is, power, temperature and Xid.

![GPU fleet dashboard](docs/images/gpu-fleet.png)

<table>
<tr>
<td width="50%"><b>GPU clients</b>: finalized GPU-hours per client (allocated, busy, idle), also split by GPU model, coverage and a ranking of the teams wasting the most.<br/><br/><img src="docs/images/gpu-clients.png" alt="GPU clients dashboard"/></td>
<td width="50%"><b>Serving and platform</b>: vLLM and llm-d request rate, TTFT, inter-token latency, queue and KV cache, plus GPU and operator errors from Loki.<br/><br/><img src="docs/images/serving-platform.png" alt="Serving and platform dashboard"/></td>
</tr>
</table>

<sub>Screenshots from the test sandbox: 9 GPUs (1x L4, 4x T4, 4x L4), five demo clients, a Qwen 2.5 0.5B model on KServe and on llm-d.</sub>

## At a glance

```mermaid
flowchart LR
  classDef src fill:#76B900,stroke:#4a7300,color:#fff
  classDef prom fill:#E6522C,stroke:#a3381e,color:#fff
  classDef graf fill:#F46800,stroke:#a84700,color:#fff
  classDef out fill:#4a5568,stroke:#2d3748,color:#fff

  dcgm["dcgm-exporter<br/>per-GPU metrics"]:::src
  serve["vLLM / llm-d<br/>tokens, latency, queue"]:::src
  kueue["Kueue<br/>quota, admission"]:::src
  ksm["kube-state-metrics<br/>pod → namespace → client"]:::src
  promA[("Prometheus A<br/>raw · 30 days<br/>all rules")]:::prom
  promB[("Prometheus B<br/>finalized hourly · 180 days")]:::prom
  graf["Grafana<br/>4 dashboards<br/>OpenShift sign-in"]:::graf
  loki[("Loki<br/>kernel, Xid, operator logs")]:::out
  am["Alertmanager"]:::out

  dcgm & serve & kueue & ksm -->|scrape| promA
  promA -->|"remote write<br/>client:*_v1:1h, client:*_v2:1h"| promB
  promA & promB --> graf
  loki --> graf
  promA & promB -->|alerts| am
```

## Deploy

| Platform | Method | Command (as cluster-admin) | Details |
|----------|--------|----------------------------|---------|
| OpenShift | install.sh | `./install.sh --alertmanager <host:port>` | [OpenShift](docs/install.md#openshift) |
| OpenShift | Helm | `helm install aid ai-infra-dashboard-<chart-version>.tgz -n ai-infra-monitoring --create-namespace` | [OpenShift](docs/install.md#openshift-with-helm) |
| OpenShift air-gapped | either | mirror `images.txt`, then add `--registry REG` or `--set global.imageRegistry=REG` | [Air-gapped](docs/install.md#air-gapped) |
| Kubernetes | install.sh | `./install.sh --platform kubernetes` | [Kubernetes](docs/install.md#kubernetes) |
| Kubernetes | Helm | `helm install ... --set platform=kubernetes --set gpuOperatorNamespace=gpu-operator` | [Kubernetes](docs/install.md#kubernetes-with-helm) |
| Kubernetes air-gapped | either | as OpenShift air-gapped | [Air-gapped](docs/install.md#air-gapped) |

`install.sh` (in the release tarball) detects the platform, storage class, GPU Operator, Kueue and LokiStack, runs a
health check and prints the Grafana URL. The Helm chart (release `.tgz`, or `charts/ai-infra-dashboard`) detects
nothing: set its [values](charts/ai-infra-dashboard/values.yaml). Build, checksums, upgrade and removal:
[docs/install.md](docs/install.md#build-and-publish).

## After install

1. Tell it who pays for each namespace (unlabelled GPU usage shows as `unattributed`):
   ```bash
   oc label namespace <ns> client=<team>
   tools/attribute-namespaces.sh    # lists namespaces by source; --apply backfills from openshift.io/requester
   ```
2. Open the Grafana URL and sign in with your OpenShift login (on Kubernetes: `admin`, password as printed). Dashboards are in the folder "GPU usage".
3. On new GPU hardware, run the [day-one checklist](docs/operations.md#day-one-checklist).

## Docs

- [Deploy](docs/install.md): OpenShift and Kubernetes with install.sh or Helm, air-gapped, build and publish, upgrade, removal.
- [Operations](docs/operations.md): namespace labels, GPU models, driver upgrades, backup and re-sync, thresholds.
- [Runbooks](docs/runbooks.md): one section per alert; every alert links to it.
- [Architecture](docs/architecture.md): data flow, GPU-hour accounting, alert layers, repository layout.
- [PromQL guide](docs/promql-guide.md): every recording rule, with queries to paste into Grafana Explore.
- [Limitations](docs/limitations.md): what was not verified.
- From Silicon to Token, AI infrastructure field guide (Hebrew): https://silicontotoken.web.app/

## Limits

Tested on a sandbox only (OpenShift 4.20, L4 and T4 GPUs). [Full list](docs/limitations.md).

- L40, RTX 6000 and B300 (including B300 NVLink counters) are checked against NVIDIA docs and tests, not on the cards.
- MIG and time-slicing are not tested.
- llm-d is checked on OpenShift AI 3.5.6 and 3.6.0-ea.2, not 3.4.2.
- Your own Alertmanager and production LokiStack are not tested; neither are the mirroring commands.

## License

[Apache 2.0](LICENSE)

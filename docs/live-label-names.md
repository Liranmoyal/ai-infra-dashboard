# Live kube-state-metrics series and label names

Read from Prometheus A (`prometheus-raw`, job `kube-state-metrics`) on the sandbox, 2026-12-14, kube-state-metrics v2.21.0
with the allowlists in `manifests/base/kube-state-metrics.yaml`. Every series also carries `job="kube-state-metrics"` and
`instance="kube-state-metrics:8080"`.

Allowlisted Kubernetes labels become `label_<name>` and annotations become `annotation_<name>`, with every character
that is not a letter, digit or underscore replaced by `_`. Settled forms:

| Source | Series | Label name | Live example |
|---|---|---|---|
| namespace label `client` | `kube_namespace_labels` | `label_client` | `label_client="label-check"` (test label, removed after reading) |
| namespace annotation `openshift.io/requester` | `kube_namespace_annotations` | `annotation_openshift_io_requester` | `annotation_openshift_io_requester="a@b.com"` (test annotation, removed) |
| node label `nvidia.com/gpu.product` | `kube_node_labels` | `label_nvidia_com_gpu_product` | `NVIDIA-L4` |
| node label `nvidia.com/gpu.count` | `kube_node_labels` | `label_nvidia_com_gpu_count` | `1` |
| node label `nvidia.com/gpu.memory` | `kube_node_labels` | `label_nvidia_com_gpu_memory` | `23034` (MiB) |
| node label `node.kubernetes.io/instance-type` | `kube_node_labels` | `label_node_kubernetes_io_instance_type` | `g6.8xlarge` |
| pod label `serving.kserve.io/inferenceservice` | `kube_pod_labels` | `label_serving_kserve_io_inferenceservice` | `llama-32-3b-instruct` |
| pod label `notebook-name` | `kube_pod_labels` | `label_notebook_name` | no notebook on the sandbox; name follows the same rule |

Other label sets:

- `kube_namespace_labels`, `kube_namespace_annotations`: `namespace` plus the allowlisted names. A namespace without any
  allowlisted label or annotation still has one series, with only `namespace`.
- `kube_node_labels`: `node` plus the allowlisted names.
- `kube_pod_labels`: `namespace`, `pod`, `uid` plus the allowlisted names.
- `kube_pod_status_phase`: `namespace`, `pod`, `uid`, `phase` (value 1 for the current phase).
- GPU requests: `kube_pod_container_resource_requests{resource="nvidia_com_gpu", unit="integer"}` with `namespace`, `pod`,
  `uid`, `container`. Live: `{container="kserve-container", namespace="my-first-model", pod="llama-32-3b-instruct-predictor-...", resource="nvidia_com_gpu", unit="integer"} 1`.

No namespace on the sandbox has the `client` label or the `openshift.io/requester` annotation (not even ones created in the
OpenShift AI dashboard), so the two namespace rows were checked by setting them briefly on `ai-infra-monitoring`.

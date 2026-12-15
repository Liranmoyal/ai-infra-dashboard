# Sandbox operator versions

Cluster: OpenShift 4.20 sandbox (one node, one NVIDIA L4). Recorded 2026-12-14 after `tools/operators.sh update --yes`.
Every Subscription follows its PackageManifest default channel; every CSV is `Succeeded`.

| Operator | Channel | CSV | Before |
|---|---|---|---|
| cert-manager | stable-v1 | cert-manager-operator.v1.21.0 | unchanged |
| Red Hat build of Keycloak | stable-v26.6 | rhbk-operator.v26.6.9-opr.2 | stable-v26.4, v26.4.18-opr.2 |
| NVIDIA GPU Operator | v26.7 | gpu-operator-certified.v26.7.3 | v25.3, v25.3.4 |
| JobSet | stable-v1.0 | jobset-operator.v1.0.1 | unchanged |
| NFD | stable | nfd.4.20.0-202611210552 | unchanged |
| Authorino | stable | authorino-operator.v1.4.5 | unchanged |
| OpenShift Pipelines | latest | openshift-pipelines-operator-rh.v1.24.4 | unchanged |
| OpenShift Serverless | stable | serverless-operator.v1.37.4 | unchanged |
| Red Hat OpenShift AI | stable-3.x | rhods-operator.3.5.6 | unchanged |

OpenShift AI is at 3.5.6, newer than the 3.4.2 target: it differs from the target, and the `stable-3.x` default channel head is 3.5.6, so it cannot be moved to 3.4.2 by channel choice alone (`stable-3.4` heads at 3.4.6).

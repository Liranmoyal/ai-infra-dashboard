# Loki on the sandbox (sandbox only)

The target cluster already has a LokiStack. The sandbox had none, so this installs the smallest one to
verify the log panels. It is not part of the package and is not referenced by `manifests/base`.

- Red Hat OpenShift Logging 6.6.3 and Loki Operator 6.6.3, channel `stable-6.6` from `redhat-operators`.
- Object storage: single-pod MinIO in `openshift-logging` with a 10 Gi volume. MinIO no longer publishes
  images on quay.io or Docker Hub, so this uses Chainguard's `minio` and `minio-client`, pinned by digest.
  A Job creates the bucket.
- LokiStack `logging-loki`, size `1x.demo`, tenancy mode `openshift-logging`, schema v13. Ingestion limit
  raised to 16 MB/s, because the default 4 MB/s answers 429 while the collector sends the node journal backlog.
- ClusterLogForwarder `collector` (`observability.openshift.io/v1`, ViaQ data model): application and
  infrastructure logs to the LokiStack, service account `collector` with `logging-collector-logs-writer`,
  `collect-application-logs` and `collect-infrastructure-logs`.
- Grafana's token: service account `loki-reader` from `manifests/base/loki-reader.yaml` (top-level README, Parameters).

```sh
oc apply -f examples/loki/operators.yaml
# wait until both CSVs are Succeeded: oc get csv -n openshift-logging
oc -n openshift-logging create secret generic logging-loki-s3 \
  --from-literal=access_key_id="loki$(openssl rand -hex 6)" \
  --from-literal=access_key_secret="$(openssl rand -hex 24)" \
  --from-literal=bucketnames=loki \
  --from-literal=endpoint=http://minio.openshift-logging.svc:9000 \
  --from-literal=region=us-east-1
oc apply -f examples/loki/minio.yaml
oc apply -f examples/loki/lokistack.yaml
oc apply -f examples/loki/forwarder.yaml
```

The default `LOKI_URL` and `LOKI_APP_URL` in `manifests/base/params.env` already point at this LokiStack's gateway.

After install, the collector sends the journal since boot, and for a while Loki refuses some of it with 429 until
it catches up. A range queried during that time can stay empty for a few minutes afterwards, because the
query frontend caches results.

Stream labels seen (ViaQ, Logging 6.6): `log_type`, `openshift_log_type`, `kubernetes_namespace_name`,
`kubernetes_pod_name`, `kubernetes_container_name`, `kubernetes_host`, and the same as `k8s_namespace_name`,
`k8s_pod_name`, `k8s_container_name`, `k8s_node_name`. Node journal lines have no namespace label. The line is
JSON, and kernel messages have `"TRANSPORT":"kernel"`. The application tenant's `/labels` returns no data to a
non-admin token. Queries work. For such a token the gateway also limits application-tenant queries to existing
namespaces: a namespace matcher must list names (`=~"a|b"`); a wildcard (`=~"aid-.*"`) gets 400 Bad Request. Logs of
a deleted namespace stop showing.

Remove it with `oc delete -f` on the same files, in reverse order, and delete the Secret `logging-loki-s3`.

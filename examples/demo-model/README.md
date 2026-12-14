# Demo model (sandbox only)

A small vLLM model used to produce real vLLM metrics on the sandbox cluster. It is not part of the
package and is not referenced by `manifests/base`.

- Namespace `aid-demo`, label `client=demo-team`.
- Upstream `docker.io/vllm/vllm-openai:v0.35.0` (CUDA 13.2, works with GPU driver 595.x), pinned by digest.
- Model `Qwen/Qwen2.5-0.5B-Instruct`, downloaded from Hugging Face at start-up into an emptyDir.
- KServe raw deployment (`Standard`), one `nvidia.com/gpu`, restricted SCC with a random UID.
- The pod gets the label `serving.kserve.io/inferenceservice` and the annotations `prometheus.io/port: "8080"`
  and `prometheus.io/path: /metrics`, which is what the `vllm` job of Prometheus A selects and scrapes.

The cluster has one GPU. Stop any other GPU model first, for example:

```sh
oc annotate isvc llama-32-3b-instruct -n my-first-model serving.kserve.io/stop=true --overwrite
oc apply -k examples/demo-model
oc wait isvc/qwen25-05b-instruct -n aid-demo --for=condition=Ready --timeout=15m
```

Remove it with `oc delete -k examples/demo-model`.

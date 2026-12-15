#!/usr/bin/env bash
# Air-gapped rehearsal, local only (not in make check, not in CI: pulls ~1 GB from the public registries once).
# A local registry stands in for the internal one; kind nodes pull only from it:
#   1. start registry:2 (pinned by digest), reachable from the kind nodes as $REG (kind's local-registry pattern);
#   2. skopeo copy --all every image of charts/ai-infra-dashboard/images.txt into it, digests preserved and verified;
#   3. helm package + helm push the chart to oci://localhost:$PORT/charts, helm install FROM that registry with
#      --set global.imageRegistry=$REG (platform=kubernetes: grafana, prometheus, kube-state-metrics);
#   4. every pod image is on the mirror with the pinned digest, the registry served the pulls, all pods are Ready.
# Needs podman (or CTR=docker), kind, skopeo, helm, kubectl, jq. Use KIND_EXPERIMENTAL_PROVIDER=podman with podman.
# registry.redhat.io needs `skopeo login registry.redhat.io`; SKIP_REDHAT=1 skips those two images (ose-oauth-proxy is
# openshift-only and ose-cli is backup-only, so neither runs on kind). KEEP=1 keeps cluster and registry.
set -euo pipefail
cd "$(dirname "$0")/.."
CTR=${CTR:-podman}
for t in "$CTR" kind skopeo helm kubectl jq; do command -v "$t" >/dev/null || { echo "test-airgap: $t not found" >&2; exit 1; }; done
REGISTRY_IMAGE=${REGISTRY_IMAGE:-docker.io/library/registry:2@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373}
NODE_IMAGE=${NODE_IMAGE:-kindest/node:v1.33.7@sha256:d26ef333bdb2cbe9862a0f7c3803ecc7b4303d8cea8e814b481b09949d353040}
PORT=${PORT:-5001}  # host port (macOS uses 5000 for AirPlay)
ns=ai-infra-monitoring
id=aid-airgap-$$
REG=$id-registry:5000  # the registry as the kind nodes see it
tmp=$(mktemp -d)
export KUBECONFIG=$tmp/kubeconfig
cleanup() {
  if [ -n "${KEEP:-}" ]; then echo "kept: cluster $id, registry container $id-registry (localhost:$PORT), KUBECONFIG=$KUBECONFIG" >&2; return; fi
  kind delete cluster --name "$id" >/dev/null 2>&1 || true
  "$CTR" rm -f "$id-registry" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }
images=charts/ai-infra-dashboard/images.txt

cat >"$tmp/kind.yaml" <<'EOF'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
containerdConfigPatches:
  - |-
    [plugins."io.containerd.grpc.v1.cri".registry]
      config_path = "/etc/containerd/certs.d"
EOF
kind create cluster --name "$id" --image "$NODE_IMAGE" --config "$tmp/kind.yaml" --kubeconfig "$KUBECONFIG" --wait 120s
"$CTR" run -d --name "$id-registry" --network kind -p "127.0.0.1:$PORT:5000" "$REGISTRY_IMAGE" >/dev/null
for node in $(kind get nodes --name "$id"); do
  "$CTR" exec "$node" mkdir -p "/etc/containerd/certs.d/$REG"
  printf '[host."http://%s"]\n' "$REG" | "$CTR" exec -i "$node" sh -c "cat >/etc/containerd/certs.d/$REG/hosts.toml"
done
for _ in $(seq 1 30); do curl -fsS "http://localhost:$PORT/v2/" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS "http://localhost:$PORT/v2/" >/dev/null || fail "registry does not answer on localhost:$PORT"
ok "registry $REG (host localhost:$PORT) and kind nodes configured"

# Mirror: REG/<path without the source registry>:<tag>, same digests (what global.imageRegistry computes).
mirrored=0
while read -r img; do
  repo=${img%@*} digest=${img#*@} tag=""
  [[ ${repo##*/} != *:* ]] || { tag=${repo##*:}; repo=${repo%:*}; }
  if [ "${repo%%/*}" = registry.redhat.io ] && [ -n "${SKIP_REDHAT:-}" ]; then echo "skipped (SKIP_REDHAT): $img"; continue; fi
  dest=localhost:$PORT/${repo#*/}
  skopeo copy --all --preserve-digests --dest-tls-verify=false "docker://$repo@$digest" "docker://$dest${tag:+:$tag}" >/dev/null ||
    fail "cannot copy $img (registry.redhat.io needs 'skopeo login registry.redhat.io'; SKIP_REDHAT=1 skips it)"
  got=sha256:$(skopeo inspect --raw --tls-verify=false "docker://$dest@$digest" | sha256sum | cut -d' ' -f1)
  [ "$got" = "$digest" ] || fail "digest of $dest changed: $got, wanted $digest"
  mirrored=$((mirrored + 1))
done <"$images"
ok "$mirrored images mirrored with their digests"

# The chart travels as an OCI artifact in the same registry.
plain=(); pushhelp=$(helm push --help); [[ $pushhelp != *--plain-http* ]] || plain=(--plain-http)
helm package charts/ai-infra-dashboard --version 0.0.0-airgap -d "$tmp" >/dev/null
helm push "$tmp/ai-infra-dashboard-0.0.0-airgap.tgz" "oci://localhost:$PORT/charts" "${plain[@]}" >/dev/null
helm install aid "oci://localhost:$PORT/charts/ai-infra-dashboard" --version 0.0.0-airgap "${plain[@]}" \
  -n "$ns" --create-namespace --set platform=kubernetes --set "global.imageRegistry=$REG" \
  --set prometheusRaw.size=1Gi --set prometheusAgg.size=1Gi --wait --timeout 8m
ok "helm install from oci://localhost:$PORT/charts finished (--wait: workloads ready)"

pods=$(kubectl -n "$ns" get pods -o json)
[ "$(jq '.items | length' <<<"$pods")" -ge 4 ] || fail "fewer than 4 pods"
jq -e '[.items[] | .spec.containers[], (.spec.initContainers // [])[] | .image | startswith("'"$REG"'/")] | all' <<<"$pods" >/dev/null ||
  fail "a container image is not on the mirror: $(jq -r '[.items[] | .spec.containers[].image] | unique | join(" ")' <<<"$pods")"
jq -e '[.items[] | .status.conditions[] | select(.type == "Ready") | .status == "True"] | all' <<<"$pods" >/dev/null || fail "a pod is not Ready"
while read -r imgid; do
  grep -q "${imgid##*@}" "$images" || fail "running image $imgid is not a pinned digest of images.txt"
done < <(jq -r '.items[].status.containerStatuses[].imageID' <<<"$pods")
ok "all $(jq '.items | length' <<<"$pods") pods Ready, every image from $REG, running digests = images.txt"
pulls=$("$CTR" logs "$id-registry" 2>&1 | grep -c 'GET /v2/.*/manifests/' || true)
[ "$pulls" -gt 0 ] || fail "the mirror registry served no manifest pulls"
ok "the mirror served $pulls manifest requests"
echo "air-gap rehearsal passed"

#!/usr/bin/env bash
# Helm upgrade test on a throwaway kind cluster (platform=kubernetes). Needs kind, a container runtime, helm, kubectl, jq, git.
# Not in `make check` (slow, needs a container runtime); CI job "helm-upgrade" runs it (.github/workflows/check.yml).
#   1. helm install the chart of PREV_REF (default HEAD~1; the working-tree chart if that commit has none), with the two
#      static ConfigMap names (grafana-dashboards, prometheus-rules) renamed, as if a dashboard and a rule had changed;
#      remember the pod UIDs and the Grafana admin password.
#   2. helm upgrade to the working-tree chart: the pods that mount a renamed ConfigMap restart, the others do not; Prometheus
#      loads the rules with 0 errors, Grafana answers and the admin password is the same.
#   3. helm upgrade again with a changed Alertmanager (renames prometheus-raw-config): the previous ConfigMap is kept
#      (helm.sh/resource-policy: keep), so `kubectl rollout undo` of the StatefulSet starts a pod that mounts it.
# KEEP_CLUSTER=1 leaves the cluster (kubeconfig path is printed). Set KIND_EXPERIMENTAL_PROVIDER=podman for podman.
set -euo pipefail
cd "$(dirname "$0")/.."
for t in kind helm kubectl jq git tar; do command -v "$t" >/dev/null || { echo "test-helm-upgrade: $t not found" >&2; exit 1; }; done
PREV_REF=${PREV_REF:-HEAD~1}
NODE_IMAGE=${NODE_IMAGE:-kindest/node:v1.33.7@sha256:d26ef333bdb2cbe9862a0f7c3803ecc7b4303d8cea8e814b481b09949d353040}
ns=ai-infra-monitoring
name=aid-upgrade-$$
tmp=$(mktemp -d)
export KUBECONFIG=$tmp/kubeconfig
cleanup() {
  if [ -n "${KEEP_CLUSTER:-}" ]; then echo "cluster $name kept: KUBECONFIG=$KUBECONFIG" >&2; return; fi
  kind delete cluster --name "$name" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }
k() { kubectl -n "$ns" "$@"; }

# Charts: prev/ (PREV_REF with renamed ConfigMaps) and cur/ (the working tree).
mkdir "$tmp/prev" "$tmp/cur"
if git cat-file -e "$PREV_REF:charts/ai-infra-dashboard/Chart.yaml" 2>/dev/null; then
  git archive "$PREV_REF" charts/ai-infra-dashboard | tar -x -C "$tmp/prev"
else
  echo "no chart in $PREV_REF: the previous release is the working-tree chart with other ConfigMap names" >&2
  cp -R charts "$tmp/prev/"
fi
cp -R charts "$tmp/cur/"
prev=$tmp/prev/charts/ai-infra-dashboard cur=$tmp/cur/charts/ai-infra-dashboard
sed -E 's/(grafana-dashboards|prometheus-rules)-[a-z0-9]{10}/\1-prevprev00/g' "$prev/templates/manifests.yaml" >"$tmp/m.yaml"
[ "$(grep -c -- '-prevprev00' "$tmp/m.yaml")" -ge 2 ] || fail "could not rename the previous ConfigMaps"
mv "$tmp/m.yaml" "$prev/templates/manifests.yaml"

vals=(-n "$ns" --set platform=kubernetes --set prometheusRaw.size=1Gi --set prometheusAgg.size=1Gi --wait --timeout 8m)
kind create cluster --name "$name" --image "$NODE_IMAGE" --kubeconfig "$KUBECONFIG" --wait 120s
helm install aid "$prev" --create-namespace "${vals[@]}"

uid() { k get pod "$1" -o jsonpath='{.metadata.uid}'; }
app_pod() { k get pods -l "app=$1" -o json | jq -r '[.items[] | select(.metadata.deletionTimestamp == null)] | if length == 1 then .[0].metadata.name else error("pods of app \($a): \(length)") end' --arg a "$1"; }
password() { k get secret grafana-admin -o jsonpath='{.data.password}' | base64 -d; }
exec_wget() { local p=$1 c=$2; shift 2; k exec "$p" -c "$c" -- wget -qO- "$@"; }
grafana0=$(app_pod grafana) ksm0=$(app_pod kube-state-metrics)
raw0=$(uid prometheus-raw-0) graf0=$(uid "$grafana0") ksm0uid=$(uid "$ksm0")
pw0=$(password)
[ -n "$pw0" ] || fail "no grafana-admin password after install"
ok "installed revision 1 (prev chart); grafana-admin password recorded"

# 2. Upgrade to the working-tree chart.
helm upgrade aid "$cur" "${vals[@]}"
[ "$(helm status aid -n "$ns" -o json | jq -r '.info.status + " " + (.version | tostring)')" = "deployed 2" ] || fail "release is not deployed at revision 2"
ok "helm upgrade: release deployed at revision 2"
[ "$(uid prometheus-raw-0)" != "$raw0" ] || fail "prometheus-raw-0 was not restarted (prometheus-rules was renamed)"
graf1=$(app_pod grafana)
[ "$(uid "$graf1")" != "$graf0" ] || fail "grafana was not rolled (grafana-dashboards was renamed)"
[ "$(k get rs -l app=grafana -o name | wc -l)" -ge 2 ] || fail "grafana has no new ReplicaSet"
[ "$(uid "$(app_pod kube-state-metrics)")" = "$ksm0uid" ] || fail "kube-state-metrics restarted although none of its ConfigMaps changed"
ok "pods that mount a renamed ConfigMap restarted (prometheus-raw-0, grafana, new ReplicaSet); kube-state-metrics did not"
k rollout status statefulset/prometheus-raw statefulset/prometheus-agg deployment/grafana deployment/kube-state-metrics --timeout=5m >/dev/null
rules=$(exec_wget prometheus-raw-0 prometheus http://localhost:9090/api/v1/rules)
[ "$(jq '[.data.groups[]] | length' <<<"$rules")" -gt 0 ] || fail "Prometheus A has no rule groups"
[ "$(jq '[.data.groups[].rules[] | select(.health == "err")] | length' <<<"$rules")" -eq 0 ] || fail "rule errors: $(jq -c '[.data.groups[].rules[] | select(.health == "err") | .name]' <<<"$rules")"
ok "Prometheus A: $(jq '[.data.groups[]] | length' <<<"$rules") rule groups loaded, 0 errors"
auth=$(printf 'admin:%s' "$(password)" | base64 | tr -d '\n')
grafana_ok=""
for _ in $(seq 1 30); do
  exec_wget "$(app_pod grafana)" grafana --header "Authorization: Basic $auth" http://localhost:3000/api/org >"$tmp/org.json" 2>/dev/null && grafana_ok=1 && break
  sleep 2
done
[ -n "$grafana_ok" ] || fail "Grafana does not answer /api/org with the admin password"
jq -e '.name' "$tmp/org.json" >/dev/null || fail "Grafana /api/org returned no organization"
[ "$(password)" = "$pw0" ] || fail "grafana-admin password changed on upgrade"
ok "Grafana answers with the unchanged admin password"

# 3. The ConfigMap an upgrade replaces stays, so an old revision still starts.
old_cm=$(helm template aid "$cur" -n "$ns" --set platform=kubernetes | sed -n 's/^  name: \(prometheus-raw-config-[a-z0-9]*\)$/\1/p' | head -1)
[ -n "$old_cm" ] || fail "cannot find the prometheus-raw-config name"
helm upgrade aid "$cur" "${vals[@]}" --set alertmanager=am.invalid:9093
k get configmap "$old_cm" >/dev/null || fail "ConfigMap $old_cm was deleted by the upgrade that replaced it"
[ "$(k get configmap "$old_cm" -o jsonpath='{.metadata.annotations.helm\.sh/resource-policy}')" = keep ] || fail "$old_cm lacks resource-policy keep"
k rollout undo statefulset/prometheus-raw >/dev/null
k rollout status statefulset/prometheus-raw --timeout=5m >/dev/null
k wait --for=condition=Ready pod/prometheus-raw-0 --timeout=2m >/dev/null
k get pod prometheus-raw-0 -o json | jq -e --arg c "$old_cm" '[.spec.volumes[].configMap.name] | index($c)' >/dev/null || fail "undo did not bring back the old revision"
ok "$old_cm survived its replacement and the rolled-back pod mounts it"
echo "helm upgrade test passed"

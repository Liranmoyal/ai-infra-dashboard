#!/usr/bin/env bash
# Offline checks for install.sh: syntax, shellcheck, and --dry-run against a stub oc
# (tests/fixtures/install/bin/oc). Runs on a copy, so a real manifests/overlays/site is never touched.
set -u
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if "$@"; then echo "ok: $*"; else echo "FAIL: $*"; fail=1; fi; }
images() { sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' "$1" | sort -u; }

check bash -n install.sh
if command -v shellcheck >/dev/null; then check shellcheck install.sh tests/fixtures/install/bin/oc; fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/repo"
cp -R install.sh manifests rules dashboards "$tmp/repo/"
rm -rf "$tmp/repo/manifests/overlays/site"
run() { PATH="$PWD/tests/fixtures/install/bin:$PATH" "$tmp/repo/install.sh" --dry-run "$@" 2>"$tmp/err"; }

# Defaults: the default storage class is detected and replaces the shipped gp3-csi.
run >"$tmp/plain.yaml"; rc=$?
check test "$rc" -eq 0
check grep -q "storage class: fast-sc" "$tmp/err"
check test "$(grep -c 'storageClassName: fast-sc' "$tmp/plain.yaml")" -eq 2
check grep -q "no LokiStack" "$tmp/err"
check test "$(grep -c 'kind: CronJob' "$tmp/plain.yaml")" -eq 0

# All overrides: no shipped PARAM default is left, every image is rewritten, the backup CronJob is in.
reg=reg.example:5000/mirror
run --registry "$reg" --alertmanager alertmanager:9093 --with-backup >"$tmp/all.yaml"; rc=$?
check test "$rc" -eq 0
check test "$(grep -c 'kind: CronJob' "$tmp/all.yaml")" -eq 1
check grep -q "SNAPSHOT_CLASS: example-vsc" "$tmp/all.yaml"
for shipped in 'targets: \[\]' 'openshift-kueue-operator' 'gp3-csi' 'csi-aws-vsc' 'kueue.x-k8s.io, version: v1beta2'; do
  check test "$(grep -c "$shipped" "$tmp/all.yaml")" -eq 0
done
check test "$(grep -c -- '- targets: \[alertmanager:9093\]' "$tmp/all.yaml")" -eq 2
check grep -q 'names: \[kueue-system\]' "$tmp/all.yaml"
# images.txt names: what build-package.sh lists for the agg-backup overlay, moved under $reg.
kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/overlays/agg-backup >"$tmp/upstream.yaml"
images "$tmp/upstream.yaml" | while read -r img; do echo "$reg/${img#*/}"; done | sort >"$tmp/want"
images "$tmp/all.yaml" >"$tmp/got"
check test -s "$tmp/want"
check diff "$tmp/want" "$tmp/got"
check bash tests/check-manifests.sh "$tmp/all.yaml"

# --with-profiling: the metrics ConfigMap goes to the GPU Operator namespace, the ClusterPolicy patch is announced.
run --with-profiling >"$tmp/prof.yaml"; rc=$?
check test "$rc" -eq 0
check grep -q "namespace: gpu-operator" "$tmp/prof.yaml"
check grep -q "would patch ClusterPolicy gpu-cluster-policy" "$tmp/err"

# Failures: one clear line each.
FAKE_NO_DEFAULT_SC=1 run >/dev/null; rc=$?
check test "$rc" -ne 0
check grep -q -- "pass --storage-class" "$tmp/err"
FAKE_NO_DEFAULT_SC=1 run --storage-class slow-sc >/dev/null; rc=$?
check test "$rc" -eq 0
run --storage-class nope >/dev/null; rc=$?
check test "$rc" -ne 0
check grep -q "storage class 'nope' not found" "$tmp/err"
run --alertmanager 'x]; evil' >/dev/null; rc=$?
check test "$rc" -ne 0

exit "$fail"

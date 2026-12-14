#!/usr/bin/env bash
# check-manifests.sh must reject unpinned images and accept tag or digest pins.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

expect_reject() { # $1 image
  printf 'kind: Pod\nspec:\n  containers:\n  - image: %s\n' "$1" >"$tmp/r.yaml"
  if bash tests/check-manifests.sh "$tmp/r.yaml" 2>"$tmp/err"; then
    echo "FAIL: accepted $1" >&2; exit 1
  fi
  grep -q "image" "$tmp/err" || { echo "FAIL: wrong error for $1: $(cat "$tmp/err")" >&2; exit 1; }
}
expect_reject quay.io/prometheus/prometheus
expect_reject quay.io/prometheus/prometheus:latest
expect_reject "quay.io/prometheus/prometheus:latest@sha256:0000000000000000000000000000000000000000000000000000000000000000"
expect_reject localhost:5000/prometheus

# Pinned images pass the image check and then fail only for the missing Prometheus config.
printf 'kind: Pod\nspec:\n  containers:\n  - image: localhost:5000/a:v1\n  - image: "q.io/b@sha256:00"\n' >"$tmp/ok.yaml"
if bash tests/check-manifests.sh "$tmp/ok.yaml" 2>"$tmp/err"; then echo "FAIL: no config accepted" >&2; exit 1; fi
grep -q "no prometheus.yml" "$tmp/err" || { echo "FAIL: pinned image rejected: $(cat "$tmp/err")" >&2; exit 1; }
echo "test-check-manifests: pass"

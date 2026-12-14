#!/usr/bin/env bash
# Save the sandbox DCGM exporter metrics page to fixtures/dcgm.prom (through the API server service proxy).
set -euo pipefail
cd "$(dirname "$0")/.."
ns="${DCGM_NAMESPACE:-nvidia-gpu-operator}"
svc="${DCGM_SERVICE:-nvidia-dcgm-exporter:9400}"
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
tools/sandbox.sh get --raw "/api/v1/namespaces/$ns/services/$svc/proxy/metrics" >"$tmp"
grep -q '^DCGM_FI_' "$tmp" || { echo "capture-dcgm.sh: no DCGM_FI_ series in the response, fixture left unchanged" >&2; exit 1; }
mkdir -p fixtures
mv "$tmp" fixtures/dcgm.prom
echo "wrote fixtures/dcgm.prom ($(grep -vc '^#' fixtures/dcgm.prom) series)"

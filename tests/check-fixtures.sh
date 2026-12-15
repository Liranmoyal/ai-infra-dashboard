#!/usr/bin/env bash
# Checks fixtures/dcgm.prom has the metrics and labels the rules and dashboards depend on.
# Names are the dcgm-exporter 4.x ones (see fixtures/NOTES.md for the 3.x names they replace).
set -u
cd "$(dirname "$0")/.." || exit 1
f=fixtures/dcgm.prom
fail=0
check() { if "$@"; then echo "ok: $*"; else echo "FAIL: $*"; fail=1; fi; }

check test -s "$f"
for m in DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO DCGM_FI_PROF_SM_UTIL_RATIO DCGM_FI_DEV_GPU_UTIL_RATIO \
  DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS; do
  check grep -q "^$m{" "$f"
done
for l in UUID modelName pci_bus_id hostname; do
  check grep -q "^DCGM_FI_DEV_GPU_UTIL_RATIO{.*[{,]$l=\"" "$f"
done
# a series attributed to a running GPU pod carries non-empty namespace and pod labels
# shellcheck disable=SC2329,SC2317 # invoked through check (SC2317 is the name in shellcheck < 0.10)
pod_series() { grep '^DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO{' "$f" | grep '[{,]namespace="[^"]' | grep -q '[{,]pod="[^"]'; }
check pod_series

exit "$fail"

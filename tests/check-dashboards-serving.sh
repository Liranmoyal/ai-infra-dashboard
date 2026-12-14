#!/usr/bin/env bash
# Every serving metric name used in the vLLM and llm-d dashboards must appear in fixtures/vllm.prom.
set -euo pipefail
cd "$(dirname "$0")/.."

fixture=fixtures/vllm.prom
dashboards=()
for f in dashboards/vllm.json dashboards/llm-d.json; do [ -f "$f" ] && dashboards+=("$f"); done
if [ ${#dashboards[@]} -eq 0 ]; then echo "no serving dashboards yet"; exit 0; fi
[ -f "$fixture" ] || { echo "missing $fixture" >&2; exit 1; }

# Names the fixture knows: sample names and the names in HELP/TYPE lines.
known=$(grep -v '^#' "$fixture" | sed -E 's/[{ ].*//' | grep . ; grep -E '^# (HELP|TYPE) ' "$fixture" | awk '{print $3}')
# shortcut: only names with the vllm: or llm_d_ prefix are checked; extend the pattern if another serving prefix is used.
pattern='(vllm:[A-Za-z0-9_:]+|llm_d_[A-Za-z0-9_]+)'

fail=0
for f in "${dashboards[@]}"; do
  used=$(jq -r '.. | strings' "$f" | grep -oE "$pattern" | sort -u || true)
  if [ -z "$used" ]; then echo "FAIL $f: no vllm: or llm_d_ metric names found" >&2; fail=1; continue; fi
  while read -r name; do
    if ! grep -qxF "$name" <<<"$known"; then echo "FAIL $f: $name not in $fixture" >&2; fail=1; fi
  done <<<"$used"
done
[ "$fail" -eq 0 ] && echo "serving dashboard metric names found in $fixture"
exit "$fail"

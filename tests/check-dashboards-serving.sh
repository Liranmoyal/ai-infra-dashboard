#!/usr/bin/env bash
# Every serving metric name used in the vLLM, llm-d, LiteLLM and MaaS panels, and every raw OpenShift AI / MaaS name read by
# rules/rhoai.rules.yaml, must appear in a fixture.
set -euo pipefail
cd "$(dirname "$0")/.."

# Captured live on the sandbox: vllm.prom (KServe vLLM), llm-d.prom (llm-d scheduler and vLLM engine).
# Synthetic: litellm.prom (from the LiteLLM docs), maas.prom and rhoai-ksm.prom (described in their headers).
fixtures=(fixtures/vllm.prom fixtures/llm-d.prom fixtures/litellm.prom fixtures/maas.prom fixtures/rhoai-ksm.prom)
fixture="${fixtures[*]}"

# A ${var:regex} value escapes '.' as '\.', which LogQL rejects inside a double-quoted string; use backticks.
# shellcheck disable=SC2016  # the $ in the pattern is literal on purpose
bad=$(for f in dashboards/*.json; do [ -f "$f" ] || continue
  jq -r --arg f "$f" '.. | objects | select(.datasource.type? == "loki" and has("expr")) | "\($f): \(.expr)"' "$f"
done | grep -E '"[^"`]*\$\{[A-Za-z0-9_]+:regex\}[^"`]*"' || true)
if [ -n "$bad" ]; then echo "FAIL :regex variable inside a double-quoted LogQL string:" >&2; echo "$bad" >&2; exit 1; fi

dashboards=()
[ -f dashboards/serving-platform.json ] && dashboards+=(dashboards/serving-platform.json)
if [ ${#dashboards[@]} -eq 0 ]; then echo "no serving dashboards yet"; exit 0; fi
for f in "${fixtures[@]}"; do [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }; done

# Names the fixtures know: sample names and the names in HELP/TYPE lines.
known=$(cat "${fixtures[@]}" | { grep -v '^#' | sed -E 's/[{ ].*//' | grep . ; } ; grep -hE '^# (HELP|TYPE) ' "${fixtures[@]}" | awk '{print $3}')
# shortcut: only the listed serving prefixes are checked; extend the pattern if another serving prefix is used.
pattern='(vllm:[A-Za-z0-9_:]+|llm_d_[A-Za-z0-9_]+|litellm_[A-Za-z0-9_]*_(total|metric)|authorized_(hits|calls)_total|limited_calls_total|istio_requests_total|ocpai_(dsc|isvc|llmisvc|raycluster)_[a-z_]+)'

fail=0
for f in "${dashboards[@]}"; do
  used=$(jq -r '.. | strings' "$f" | grep -oE "$pattern" | sort -u || true)
  if [ -z "$used" ]; then echo "FAIL $f: no vllm: or llm_d_ metric names found" >&2; fail=1; continue; fi
  while read -r name; do
    if ! grep -qxF "$name" <<<"$known"; then echo "FAIL $f: $name not in $fixture" >&2; fail=1; fi
  done <<<"$used"
done
used=$(grep -v '^ *#' rules/rhoai.rules.yaml | grep -oE "$pattern" | sort -u)
while read -r name; do
  if ! grep -qxF "$name" <<<"$known"; then echo "FAIL rules/rhoai.rules.yaml: $name not in $fixture" >&2; fail=1; fi
done <<<"$used"
[ "$fail" -eq 0 ] && echo "serving dashboard metric names found in $fixture"
exit "$fail"

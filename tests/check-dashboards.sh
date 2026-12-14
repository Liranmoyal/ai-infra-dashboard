#!/usr/bin/env bash
# Static checks for Grafana dashboards.
# Usage: tests/check-dashboards.sh [dir]
#   with a dir: check that dir only.
#   no args:    self-test (every case in tests/fixtures/bad-dashboards/ must fail,
#               an empty dir must pass), then check dashboards/.
set -u
cd "$(dirname "$0")/.." || exit 1
shopt -s nullglob

# NVIDIA model tokens; matched case-sensitive as whole words in every string of a
# dashboard. Hardware must come from metrics through label_values() variables.
MODELS='L4|L20|L40|L40S|A2|A10|A10G|A16|A30|A40|A100|A800|H20|H100|H200|H800|GH200|B100|B200|B300|GB200|GB300|T4|V100|P100|P40|K80|RTX|Tesla|Quadro'

check_dir() {
  local dir=${1%/} fail=0 f out
  for f in "$dir"/*.json; do
    if ! jq empty "$f" 2>/dev/null; then echo "FAIL $f: invalid JSON"; fail=1; continue; fi
    jq -e 'type == "object" and has("panels")' "$f" >/dev/null || continue # not a dashboard
    if ! jq -e '[.uid, .title] | all(type == "string" and length > 0)' "$f" >/dev/null; then
      echo "FAIL $f: missing uid or title"; fail=1
    fi
    out=$(jq -r '.. | strings' "$f" | grep -owE "$MODELS" | sort -u | tr '\n' ' ')
    if [ -n "$out" ]; then echo "FAIL $f: literal GPU model name: $out"; fail=1; fi
    # GPU panel = a query on raw DCGM; it must filter by a dashboard variable
    # ($model, ${node}...), not only Grafana built-ins ($__...) or regex groups ($1).
    out=$(jq -r '.. | objects | select(has("targets")) | .title as $t | .targets[]?
      | (.expr // "") | select(test("DCGM_") and (test("\\$\\{?[A-Za-z]") | not)) | "\($t): \(.)"' "$f")
    if [ -n "$out" ]; then echo "FAIL $f: GPU panel without a variable:"; echo "$out"; fail=1; fi
  done
  return "$fail"
}

if [ $# -gt 0 ]; then check_dir "$1"; exit; fi

fail=0
for case in tests/fixtures/bad-dashboards/*/; do
  if check_dir "$case" >/dev/null; then echo "FAIL self-test: $case was accepted"; fail=1; fi
done
empty=$(mktemp -d); trap 'rm -rf "$empty"' EXIT
check_dir "$empty" || { echo "FAIL self-test: empty dir rejected"; fail=1; }
[ "$fail" -eq 0 ] && echo "check-dashboards self-test ok"

if [ -d dashboards ]; then check_dir dashboards || fail=1; fi
[ "$fail" -eq 0 ] && echo "dashboards pass static checks"
exit "$fail"

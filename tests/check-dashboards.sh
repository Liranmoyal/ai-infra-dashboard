#!/usr/bin/env bash
# Static checks for Grafana dashboards.
# Usage: tests/check-dashboards.sh [dir]
#   with a dir: check that dir only.
#   no args:    self-test (every case in tests/fixtures/bad-dashboards/ must fail,
#               an empty dir must pass), then check dashboards/.
set -u
cd "$(dirname "$0")/.." || exit 1
shopt -s nullglob

# NVIDIA model tokens; matched case-insensitive in every string and object key of a
# dashboard, bounded by any non-alphanumeric character (so NVIDIA_H100_80GB matches). Hardware must come from metrics through label_values() variables.
MODELS='L4|L20|L40|L40S|A2|A10|A10G|A16|A30|A40|A100|A800|H20|H100|H200|H800|GH200|B100|B200|B300|GB200|GB300|T4|V100|P100|P40|K80|RTX|Tesla|Quadro'

# jq: metric names in a PromQL string. Drops strings, label matchers, ranges,
# variables, by/on(...) clauses, function calls, numbers/durations and keywords.
# shortcut: regex scan, not a PromQL parser; enough for our own queries, swap for a
# real parser if dashboards start using unusual syntax.
METRIC_NAMES='def metric_names:
  gsub("\"(\\\\.|[^\"\\\\])*\""; "") | gsub("\\{[^}]*\\}"; "") | gsub("\\[[^\\]]*\\]"; "")
  | gsub("\\$\\{[^}]*\\}|\\$[A-Za-z0-9_]+"; "")
  | gsub("\\b(by|without|on|ignoring|group_left|group_right)\\s*\\([^)]*\\)"; "")
  | gsub("[A-Za-z_]+\\s*\\("; "(") | gsub("(?<![A-Za-z0-9_:])[0-9][0-9A-Za-z.]*"; "")
  | [scan("[A-Za-z_:][A-Za-z0-9_:]*")]
  | map(select(IN("by","without","on","ignoring","group_left","group_right","offset",
                  "bool","and","or","unless","atan2","inf","nan","Inf","NaN") | not));'

check_dir() {
  local dir=${1%/} fail=0 f out
  for f in "$dir"/*.json; do
    if ! jq empty "$f" 2>/dev/null; then echo "FAIL $f: invalid JSON"; fail=1; continue; fi
    jq -e 'type == "object" and has("panels")' "$f" >/dev/null || continue # not a dashboard
    if ! jq -e '[.uid, .title] | all(type == "string" and length > 0)' "$f" >/dev/null; then
      echo "FAIL $f: missing uid or title"; fail=1
    fi
    out=$(jq -r --arg m "$MODELS" '[(.. | strings), (.. | objects | keys[])]
      | map(scan("(?i)(?<![A-Za-z0-9])(?:" + $m + ")(?![A-Za-z0-9])")) | unique | join(" ")' "$f")
    if [ -n "$out" ]; then echo "FAIL $f: literal GPU model name: $out"; fail=1; fi
    # GPU panel = a query on raw DCGM; it must use one of this dashboard's own
    # variables ($model, ${node}...), not built-ins ($__...), regex groups ($1) or typos.
    out=$(jq -r '[.templating.list[]?.name] as $vars
      | .. | objects | select(has("targets")) | .title as $t | .targets[]? | (.expr // "") as $e
      | select(($e | test("DCGM_")) and (any($vars[]; . as $v | $e | test("\\$\\{?" + $v + "\\b")) | not))
      | "\($t): \($e)"' "$f")
    if [ -n "$out" ]; then echo "FAIL $f: GPU panel without a variable:"; echo "$out"; fail=1; fi
    if [ "$(basename "$f")" = gpu-clients.json ]; then
      out=$(jq -r "$METRIC_NAMES"'
        .. | objects | select(has("targets")) | .title as $t | .targets[]? | (.expr // "")
        | metric_names[] | select(test("^(client|gpu|namespace):|_v1(:|$)") | not) | "\($t): \(.)"' "$f")
      if [ -n "$out" ]; then echo "FAIL $f: gpu-clients.json may only query client:, gpu:, namespace: or _v1 names:"; echo "$out"; fail=1; fi
    fi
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

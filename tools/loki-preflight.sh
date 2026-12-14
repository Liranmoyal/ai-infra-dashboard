#!/usr/bin/env bash
# Check that a LokiStack holds what the log dashboards need: expected labels,
# tenants, node journals and kernel messages. Exits non-zero if kernel messages are missing.
# Usage: loki-preflight.sh <url> <tenant>   (e.g. https://logging-loki-openshift-logging.apps.example.com infrastructure)
# Env: LOKI_TOKEN bearer token (optional); CURL_CA_BUNDLE for a private CA (read by curl itself).
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "usage: $0 <url> <tenant>" >&2
  exit 2
fi
url=${1%/} tenant=$2
api() { echo "$url/api/logs/v1/$1/loki/api/v1"; }
base=$(api "$tenant")
window=24h
# Node journal lines have no namespace (as in the dashboards); without that matcher any pod line saying
# "kernel" passed. Logging 6 journal lines carry "SYSLOG_IDENTIFIER":"kernel" for kernel messages.
kernel_query="sum(count_over_time({log_type=\"infrastructure\", kubernetes_namespace_name=\"\"} |= \"kernel\" [$window]))"

# GET with the bearer token passed via a header file, so it never shows in ps
get() {
  if [[ -n ${LOKI_TOKEN:-} ]]; then
    curl -sS -H @<(printf 'Authorization: Bearer %s\n' "$LOKI_TOKEN") "$@"
  else
    curl -sS "$@"
  fi
}

echo "loki: $url tenant: $tenant"

if ! labels=$(get -f "$base/labels") || ! jq -e '.data | type == "array"' >/dev/null <<<"$labels"; then
  echo "error: cannot read labels from $base/labels" >&2
  exit 1
fi
echo "labels:"
for l in kubernetes_namespace_name kubernetes_pod_name kubernetes_host log_type; do
  if jq -e --arg l "$l" '.data | index($l)' >/dev/null <<<"$labels"; then
    echo "  ok      $l"
  else
    echo "  missing $l"
  fi
done

echo "tenants:"
for t in application infrastructure audit; do
  echo "  $t: HTTP $(get -o /dev/null -w '%{http_code}' "$(api "$t")/labels" || true)"
done

values() { get -f "$base/label/$1/values" | jq -r '(.data // []) | join(" ")' || true; }
echo "log_type values: $(values log_type)"
echo "nodes with logs (kubernetes_host values): $(values kubernetes_host)"

count=$(get -f -G --data-urlencode "query=$kernel_query" "$base/query" \
  | jq -r '.data.result[0].value[1] // "0"') || count=0
echo "kernel lines in node journals in the last $window: $count"
if [[ $count == 0 ]]; then
  echo "no kernel messages: $kernel_query returned nothing in tenant $tenant" >&2
  exit 1
fi

#!/usr/bin/env bash
# Check the rendered kustomize base: both Prometheus configs pass promtool, every image is pinned.
# Usage: tests/check-manifests.sh [rendered.yaml]   (default: render manifests/base)
set -euo pipefail

if [ $# -gt 0 ]; then
  render=$(cat "$1")
else
  if [ ! -f manifests/base/kustomization.yaml ]; then
    echo "check-manifests: manifests/base/kustomization.yaml missing" >&2; exit 1
  fi
  # Every rule file and dashboard must be listed in the content component, or it is silently not deployed.
  content=manifests/base/content/kustomization.yaml
  grep -qxE ' *- content' manifests/base/kustomization.yaml || { echo "check-manifests: content component not enabled" >&2; exit 1; }
  for f in rules/*.rules.yaml rules/agg/*.rules.yaml dashboards/*.json; do
    [ -e "$f" ] || continue
    grep -qxF "      - ../../../$f" "$content" || { echo "check-manifests: $f not listed in $content" >&2; exit 1; }
  done
  render=$(kubectl kustomize --load-restrictor=LoadRestrictionsNone manifests/base)
fi

# Images: need a tag or a digest, and never the tag latest.
bad=0
for img in $(printf '%s\n' "$render" | sed -n 's/^[ -]*image: *//p' | tr -d "\"'" | sort -u); do
  last=${img##*/}
  if [[ $img != *@sha256:* && $last != *:* ]]; then
    echo "check-manifests: image without tag or digest: $img" >&2; bad=1
  fi
  if [[ ${last%%@*} == *:latest ]]; then
    echo "check-manifests: image uses latest: $img" >&2; bad=1
  fi
done
[ "$bad" = 0 ] || exit 1

# Print the prometheus.yml key of the ConfigMap whose name starts with $1- (kustomize puts data before metadata).
extract() {
  printf '%s\n' "$render" | awk -v want="  name: $1-" '
    function flush() { if (hit) printf "%s", body; body = ""; hit = 0; blk = 0 }
    /^---$/ { flush(); next }
    index($0, want) == 1 { hit = 1 }
    blk && /^    / { body = body substr($0, 5) "\n"; next }
    blk && /^$/ { body = body "\n"; next }
    { blk = 0 }
    $0 == "  prometheus.yml: |" { blk = 1 }
    END { flush() }'
}

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for name in prometheus-raw prometheus-agg; do
  extract "$name-config" >"$tmp/$name.yml"
  if [ ! -s "$tmp/$name.yml" ]; then
    echo "check-manifests: no prometheus.yml in ConfigMap $name-config" >&2; exit 1
  fi
  # --syntax-only: the service account token file exists only inside the pod.
  promtool check config --syntax-only "$tmp/$name.yml"
done
# Both Prometheus send alerts to the same Alertmanager: their alerting blocks (comments aside) must match.
alerting() { sed -n '/^alerting:/,/^[a-z]/p' "$1" | grep -v -e '^[a-z_]*:$' -e '^ *#' -e '^$'; }
if ! diff <(alerting "$tmp/prometheus-raw.yml") <(alerting "$tmp/prometheus-agg.yml") >/dev/null; then
  echo "check-manifests: alerting blocks of prometheus-raw.yml and prometheus-agg.yml differ" >&2; exit 1
fi
echo "manifests/base renders, Prometheus configs valid, images pinned"

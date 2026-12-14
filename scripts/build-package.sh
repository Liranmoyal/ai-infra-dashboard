#!/usr/bin/env bash
# Build ai-infra-dashboard-<version>.tar.gz for the closed network. Makes no network calls.
# images.txt = every image in the rendered base and overlays, pinned by digest; the build fails otherwise.
# The image blobs themselves are not bundled: mirror images.txt (see README.md).
set -euo pipefail
cd "$(dirname "$0")/.."

version=$(git describe --always --dirty)
name=ai-infra-dashboard-$version
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
mkdir "$stage/$name"

images=$(for d in manifests/base manifests/overlays/*/; do
  kubectl kustomize --load-restrictor=LoadRestrictionsNone "$d"
done | sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' | sort -u)
[ -n "$images" ] || { echo "no images found in rendered manifests" >&2; exit 1; }
unpinned=$(grep -v '@sha256:[0-9a-f]\{64\}$' <<<"$images" || true)
[ -z "$unpinned" ] || { echo "images not pinned by digest:" >&2; echo "$unpinned" >&2; exit 1; }
echo "$images" >"$stage/$name/images.txt"

cp -R manifests dashboards rules tools README.md "$stage/$name/"
mkdir "$stage/$name/docs" && cp docs/promql-guide.md "$stage/$name/docs/"
find "$stage" \( -name .DS_Store -o -name __pycache__ \) -exec rm -rf {} +

rm -f ai-infra-dashboard-*.tar.gz
COPYFILE_DISABLE=1 tar -czf "$name.tar.gz" -C "$stage" "$name"
echo "$name.tar.gz: $(wc -l <"$stage/$name/images.txt" | tr -d ' ') images, $(du -h "$name.tar.gz" | cut -f1)"

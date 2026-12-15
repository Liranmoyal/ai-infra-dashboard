#!/usr/bin/env bash
# Check charts/ai-infra-dashboard against the kustomize manifests it is generated from (tools/gen-chart.py):
#  1. helm lint for both platforms, with and without backup;
#  2. helm template with the default values = the kustomize render of the same overlays (minus the Namespace,
#     plus the chart's own Secrets loki-token and grafana-admin; ConfigMap hash suffixes ignored), so the chart cannot
#     drift from manifests/, rules/ or dashboards/;
#  3. global.imageRegistry rewrites every image, and images.txt / the oc-mirror example list exactly the images used;
#  4. non-default values (no Kueue job, an Alertmanager) still give valid Prometheus configs (tests/check-manifests.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
chart=charts/ai-infra-dashboard
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fail() { echo "check-chart: $*" >&2; echo "check-chart: regenerate with 'make chart' if manifests/, rules/ or dashboards/ changed" >&2; exit 1; }

# Canonical form of a render, independent of YAML style and of the kustomize version: helm's fromYaml | toJson turns
# each document into JSON; python drops the objects only one side has, ignores ConfigMap hash suffixes and sorts.
mkdir -p "$tmp/json/templates"
printf 'apiVersion: v2\nname: json\nversion: 0.1.0\n' >"$tmp/json/Chart.yaml"
cat >"$tmp/json/templates/out.yaml" <<'EOF'
{{- range regexSplit "(?m)^---[ \t]*$" (.Files.Get "in.yaml") -1 }}{{ if trim . }}
# {{ fromYaml . | toJson }}
{{- end }}{{ end }}
EOF
normalize() {  # file -> file.norm
  cp "$1" "$tmp/json/in.yaml"
  helm template j "$tmp/json" | sed -n 's/^# {/{/p' | python3 -I -c '
import json, re, sys
objs = []
for line in sys.stdin:
    o = json.loads(line)
    if list(o) == ["Error"]:
        sys.exit("check-chart: YAML error: " + o["Error"])
    kind, name = o.get("kind"), o.get("metadata", {}).get("name")
    if kind == "ConfigMap":  # chart-only annotation on hashed ConfigMaps (tools/gen-chart.py)
        o["metadata"].get("annotations", {}).pop("helm.sh/resource-policy", None)
        if not o["metadata"].get("annotations", 1): del o["metadata"]["annotations"]
    if not o or kind == "Namespace" or kind == "Secret" and name in ("loki-token", "grafana-admin"):
        continue  # Namespace: helm --create-namespace; the two Secrets: chart only (install.sh creates them)
    objs.append(json.dumps(o, indent=1, sort_keys=True))
if len(objs) < 30:
    sys.exit("check-chart: only %d objects parsed" % len(objs))
text = "\n---\n".join(objs)
for base in {o["metadata"]["name"][:-11] for o in map(json.loads, objs)
             if o["kind"] == "ConfigMap" and re.search(r"-[a-z0-9]{10}$", o["metadata"]["name"])}:
    text = re.sub(r"\b%s-[a-z0-9]{10}\b" % re.escape(base), base + "-HASH", text)
print("\n---\n".join(sorted(text.split("\n---\n"))))' >"$1.norm"
}

for p in openshift kubernetes; do
  for b in "" backup; do
    set=(--set "platform=$p")
    [ -z "$b" ] || set+=(--set backup.enabled=true --set backup.snapshotClass=x)
    helm lint --strict "$chart" "${set[@]}" >"$tmp/lint" 2>&1 || { cat "$tmp/lint" >&2; fail "helm lint $p $b failed"; }

    # Defaults, except the two values with no platform-neutral default: the base's storage class and snapshot class.
    set+=(--set storageClass=gp3-csi)
    [ -z "$b" ] || set+=(--set backup.snapshotClass=csi-aws-vsc)
    helm template aid "$chart" -n ai-infra-monitoring "${set[@]}" >"$tmp/helm-$p$b.yaml"
    python3 -I tools/gen-chart.py --render $p $b >"$tmp/kust-$p$b.yaml"
    normalize "$tmp/helm-$p$b.yaml"; normalize "$tmp/kust-$p$b.yaml"
    diff -u "$tmp/kust-$p$b.yaml.norm" "$tmp/helm-$p$b.yaml.norm" | head -40 >&2 ||
      fail "helm template ($p $b) differs from the kustomize render (above: - kustomize, + helm)"
  done
done
# Every ConfigMap is named by a hash and must survive an upgrade that renames it (old pods may still mount it).
[ "$(grep -c '^kind: ConfigMap$' "$tmp/helm-kubernetesbackup.yaml")" -eq "$(grep -c 'helm.sh/resource-policy: keep' "$tmp/helm-kubernetesbackup.yaml")" ] ||
  fail "a ConfigMap lacks helm.sh/resource-policy: keep"
echo "chart: helm lint ok; helm template = kustomize render (openshift, kubernetes, with and without backup)"

# Mirror: every image moves to the mirror, and no public registry name is left anywhere in the output.
images() { sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' "$@" | sort -u; }
all=(--set backup.enabled=true --set backup.snapshotClass=x --set ingress.host=grafana.test)
helm template aid "$chart" "${all[@]}" >"$tmp/all.yaml"
helm template aid "$chart" "${all[@]}" --set platform=kubernetes >>"$tmp/all.yaml"
images "$tmp/all.yaml" | diff -u "$chart/images.txt" - >&2 || fail "$chart/images.txt does not list the images the chart uses"
while read -r img; do
  repo=${img%@*}; [[ ${repo##*/} != *:* ]] || repo=${repo%:*}  # oc-mirror gets repo@digest
  grep -qxF "    - name: $repo@${img#*@}" examples/airgap/imageset-config.yaml || fail "examples/airgap/imageset-config.yaml misses $img"
done <"$chart/images.txt"
# Also the non-default paths (no Kueue job, an Alertmanager): valid Prometheus configs (tests/check-manifests.sh).
mirror=(--set global.imageRegistry=mirror.local:5000 --set kueue.enabled=false --set alertmanager=am:9093 "${all[@]}")
for p in openshift kubernetes; do
  helm template aid "$chart" "${mirror[@]}" --set platform=$p >"$tmp/mirror-$p.yaml"
  bash tests/check-manifests.sh "$tmp/mirror-$p.yaml" >/dev/null
  cat "$tmp/mirror-$p.yaml" >>"$tmp/mirror.yaml"
done
[ "$(images "$tmp/mirror.yaml" | wc -l)" -eq "$(wc -l <"$chart/images.txt")" ] || fail "mirror render lost images"
if images "$tmp/mirror.yaml" | grep -v '^mirror\.local:5000/'; then fail "images above are not on the mirror"; fi
if grep -nE 'docker\.io|quay\.io|registry\.k8s\.io|registry\.redhat\.io' "$tmp/mirror.yaml" | cut -c1-160 >&2; then
  fail "public registry names left in the mirror render (above)"
fi
echo "chart: global.imageRegistry moves all $(wc -l <"$chart/images.txt" | tr -d ' ') images; images.txt and the oc-mirror example match"

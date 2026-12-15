#!/usr/bin/env bash
# Install or re-install the whole stack on the OpenShift cluster `oc` is logged in to.
#
#   ./install.sh [--registry REG] [--storage-class SC] [--alertmanager HOST:PORT] [--with-profiling] [--with-backup] [--dry-run]
#
#   --registry REG          pull the images from REG (mirrored as REG/<path without the source registry>, see images.txt)
#   --storage-class SC      storage class of the Prometheus volumes (default: the cluster's default class)
#   --alertmanager H:P      Alertmanager that Prometheus A and B send alerts to (default: none, alerts go nowhere)
#   --with-profiling        also enable DCGM profiling fields: PATCHES the GPU Operator ClusterPolicy (DCGM exporter restarts)
#   --with-backup           also install the daily VolumeSnapshot CronJob of Prometheus B (manifests/overlays/agg-backup)
#   --dry-run               detect and render to stdout, apply nothing
#
# Detected: default storage class, Kueue namespace and API version, the LokiStack gateway, the VolumeSnapshotClass.
# Shipped files are never edited: each run regenerates manifests/overlays/site/ from these flags, so pass the
# same flags on every re-run (without --registry, the images point back at the public registries).
set -euo pipefail
cd "$(dirname "$0")"

NS=ai-infra-monitoring
SITE=manifests/overlays/site
REG="" SC="" AM="" PROFILING="" BACKUP="" DRY=""

log() { echo "install: $*" >&2; }
die() { echo "install: ERROR: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --registry) REG=${2:?--registry needs a value}; shift ;;
    --storage-class) SC=${2:?--storage-class needs a value}; shift ;;
    --alertmanager) AM=${2:?--alertmanager needs a value}; shift ;;
    --with-profiling) PROFILING=1 ;;
    --with-backup) BACKUP=1 ;;
    --dry-run) DRY=1 ;;
    -h | --help) sed -n '2,15s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) die "unknown argument '$1' (see --help)" ;;
  esac
  shift
done
# Values end up in YAML: allow only plain names.
[[ -z $REG || $REG =~ ^[A-Za-z0-9.:/_-]+$ ]] || die "--registry '$REG' is not a registry host[/path]"
[[ -z $SC || $SC =~ ^[a-z0-9.-]+$ ]] || die "--storage-class '$SC' is not a storage class name"
[[ -z $AM || $AM =~ ^[A-Za-z0-9.-]+:[0-9]+$ ]] || die "--alertmanager '$AM' is not HOST:PORT"
REG=${REG%/}

# --- Preflight -------------------------------------------------------------------------------------
command -v oc >/dev/null || die "oc not found on PATH"
command -v python3 >/dev/null || die "python3 not found on PATH (used by the health check)"
if command -v kubectl >/dev/null; then K=kubectl
elif grep -q -- --load-restrictor <<<"$(oc kustomize --help 2>&1)"; then K=oc
else die "need kubectl, or an oc whose 'oc kustomize' supports --load-restrictor (this oc is too old)"; fi
render() { "$K" kustomize --load-restrictor=LoadRestrictionsNone "$1"; }

oc whoami >/dev/null 2>&1 || die "oc is not logged in: run 'oc login <api-url>' first"
oc auth can-i create clusterrole >/dev/null 2>&1 || die "$(oc whoami) cannot create ClusterRoles: the install needs cluster-admin"

gpu_ns=$(oc get pods -A -l app=nvidia-dcgm-exporter --field-selector=status.phase=Running \
  -o jsonpath='{.items[*].metadata.namespace}' | awk '{print $1}')
[ -n "$gpu_ns" ] || log "WARNING: no running dcgm-exporter pod (label app=nvidia-dcgm-exporter): the GPU panels will be empty"

existing_sc=$(oc -n "$NS" get sts prometheus-raw --ignore-not-found \
  -o jsonpath='{.spec.volumeClaimTemplates[0].spec.storageClassName}')
if [ -z "$SC" ]; then
  SC=${existing_sc:-$(oc get sc -o jsonpath='{range .items[?(@.metadata.annotations.storageclass\.kubernetes\.io/is-default-class=="true")]}{.metadata.name}{"\n"}{end}' | head -n1)}
  [ -n "$SC" ] || die "no default storage class (annotation storageclass.kubernetes.io/is-default-class): pass --storage-class (oc get sc)"
fi
[ -z "$existing_sc" ] || [ "$SC" = "$existing_sc" ] ||
  die "Prometheus volumes already use storage class '$existing_sc'; volume claims are immutable, so --storage-class must stay '$existing_sc'"
provisioner=$(oc get sc "$SC" -o jsonpath='{.provisioner}' 2>/dev/null) || die "storage class '$SC' not found (oc get sc)"
log "storage class: $SC"

# --- Detect ----------------------------------------------------------------------------------------
kueue_ns=$(oc get deploy -A --field-selector metadata.name=kueue-controller-manager \
  -o jsonpath='{.items[*].metadata.namespace}' | awk '{print $1}')
kueue_api=$(oc api-versions | grep -xE 'kueue\.x-k8s\.io/v1beta[12]' | sort | tail -n1 | cut -d/ -f2 || true)
if [ -n "$kueue_ns" ] && [ -n "$kueue_api" ]; then log "Kueue: namespace $kueue_ns, API kueue.x-k8s.io/$kueue_api"
else kueue_ns="" kueue_api=""; log "Kueue not found: the quota panels stay empty"; fi

loki_svc=$(oc -n openshift-logging get svc -l app.kubernetes.io/component=lokistack-gateway \
  -o jsonpath='{.items[*].metadata.name}' 2>/dev/null | awk '{print $1}')
if [ -n "$loki_svc" ]; then log "LokiStack gateway: openshift-logging/$loki_svc"
else log "no LokiStack gateway in openshift-logging: the log panels stay empty"; fi

vsc=""
if [ -n "$BACKUP" ]; then
  vsc=$(oc get volumesnapshotclass -o jsonpath="{range .items[?(@.driver==\"$provisioner\")]}{.metadata.name}{\"\n\"}{end}" 2>/dev/null | head -n1 || true)
  [ -n "$vsc" ] || die "--with-backup: no VolumeSnapshotClass for provisioner $provisioner of storage class $SC (oc get volumesnapshotclass)"
  log "VolumeSnapshotClass: $vsc"
elif [ -n "$(oc -n "$NS" get cronjob prometheus-agg-backup --ignore-not-found -o name)" ]; then
  log "note: CronJob prometheus-agg-backup exists; without --with-backup it is left as is and not updated"
fi

policy=""
if [ -n "$PROFILING" ]; then
  [ -n "$gpu_ns" ] || die "--with-profiling: no running dcgm-exporter, so no GPU Operator to configure"
  policy=$(oc get clusterpolicy -o jsonpath='{.items[*].metadata.name}' 2>/dev/null | awk '{print $1}' || true)
  [ -n "$policy" ] || die "--with-profiling: no GPU Operator ClusterPolicy found (oc get clusterpolicy)"
fi

# --- Generate manifests/overlays/site --------------------------------------------------------------
parent=../../base; [ -z "$BACKUP" ] || parent=../agg-backup
rm -rf "$SITE"; mkdir -p "$SITE"
# PARAM lines of the shipped configs, rewritten into copies (an unchanged copy renders identically).
am_sed="" ns_sed="" api_sed=""
[ -z "$AM" ] || am_sed="s/- targets: \[\]/- targets: [$AM]/"
[ -z "$kueue_ns" ] || ns_sed="/# PARAM Kueue namespace/s/names: \[[^]]*\]/names: [$kueue_ns]/"
[ -z "$kueue_api" ] || api_sed="s/(group: kueue\.x-k8s\.io, version: )v1beta[0-9]+/\1$kueue_api/"
sed -E -e "$am_sed" -e "$ns_sed" manifests/base/config/prometheus-raw.yml >"$SITE/prometheus-raw.yml"
sed -E -e "$am_sed" manifests/base/config/prometheus-agg.yml >"$SITE/prometheus-agg.yml"
sed -E -e "$api_sed" manifests/base/config/ksm-crs.yaml >"$SITE/ksm-crs.yaml"

loki=https://$loki_svc.openshift-logging.svc:8080/api/logs/v1
{
  echo "# Generated by install.sh on $(date -u +%FT%TZ); re-run install.sh to change it, do not edit."
  echo "apiVersion: kustomize.config.k8s.io/v1beta1"
  echo "kind: Kustomization"
  echo "resources: [$parent${PROFILING:+, ../dcgm-profiling}]"
  echo "configMapGenerator:"
  echo "  - {name: params, namespace: $NS, behavior: merge, literals: [STORAGE_CLASS=$SC${loki_svc:+, LOKI_URL=$loki/infrastructure, LOKI_APP_URL=$loki/application}]}"
  echo "  - {name: prometheus-raw-config, namespace: $NS, behavior: replace, files: [prometheus.yml=prometheus-raw.yml]}"
  echo "  - {name: prometheus-agg-config, namespace: $NS, behavior: replace, files: [prometheus.yml=prometheus-agg.yml]}"
  echo "  - {name: ksm-crs, namespace: $NS, behavior: replace, files: [crs.yaml=ksm-crs.yaml]}"
  [ -z "$BACKUP" ] || echo "  - {name: agg-backup-params, namespace: $NS, behavior: merge, literals: [SNAPSHOT_CLASS=$vsc]}"
  echo "# The base applies STORAGE_CLASS before this overlay merges it: apply it again."
  echo "replacements:"
  echo "  - source: {kind: ConfigMap, name: params, fieldPath: data.STORAGE_CLASS}"
  echo "    targets: [{select: {kind: StatefulSet}, fieldPaths: [spec.volumeClaimTemplates.0.spec.storageClassName]}]"
  if [ -n "$PROFILING" ]; then
    echo "patches:"
    echo "  - target: {kind: ConfigMap, name: dcgm-profiling-metrics}"
    echo "    patch: '[{\"op\": \"replace\", \"path\": \"/metadata/namespace\", \"value\": \"$gpu_ns\"}]'"
  fi
} >"$SITE/kustomization.yaml"
if [ -n "$REG" ]; then  # same mapping as README "Mirror the images": REG/<path without the source registry>
  imgs=$(render "$SITE" | sed -nE 's/^[[:space:]]*(-[[:space:]]+)?image:[[:space:]]*"?([^"[:space:]]+)"?.*/\2/p' | sort -u)
  echo "images:" >>"$SITE/kustomization.yaml"
  while read -r img; do
    name=${img%@*}; [[ ${name##*/} != *:* ]] || name=${name%:*}  # tag and digest stay
    echo "  - {name: $name, newName: $REG/${name#*/}}" >>"$SITE/kustomization.yaml"
  done <<<"$imgs"
fi
log "generated $SITE"

if [ -n "$DRY" ]; then
  render "$SITE"
  [ -z "$PROFILING" ] || log "dry run: would patch ClusterPolicy $policy with $(tr -d '\n ' <manifests/overlays/dcgm-profiling/clusterpolicy-patch.yaml)"
  log "dry run: nothing applied"
  exit 0
fi

# --- Apply -----------------------------------------------------------------------------------------
min=$(date +%M)
if [ "$((10#$min))" -ge 55 ] || [ "$((10#$min))" -lt 5 ]; then
  log "note: it is close to hh:00; a re-apply that changes the rules restarts prometheus-raw-0 and can lose this hour's finalized numbers"
fi
render "$SITE" | oc apply --server-side --force-conflicts -f - >&2

if [ -n "$PROFILING" ]; then
  log "--with-profiling: patching GPU Operator ClusterPolicy $policy (spec.dcgmExporter.config.name=dcgm-profiling-metrics); the DCGM exporter restarts"
  log "revert: oc patch clusterpolicy $policy --type merge -p '{\"spec\":{\"dcgmExporter\":{\"config\":{\"name\":\"\"}}}}'"
  oc patch clusterpolicy "$policy" --type merge -p "$(cat manifests/overlays/dcgm-profiling/clusterpolicy-patch.yaml)" >&2
fi

if [ -n "$loki_svc" ] && [ -z "$(oc -n "$NS" get secret loki-token --ignore-not-found -o name)" ]; then
  log "creating Secret loki-token (loki-reader token, 1 year: renew it before it expires) and restarting Grafana"
  "$K" -n "$NS" create token loki-reader --duration=8760h |
    oc -n "$NS" create secret generic loki-token --from-file=token=/dev/stdin >&2
  oc -n "$NS" rollout restart deploy/grafana >&2
fi

for w in statefulset/prometheus-raw statefulset/prometheus-agg deployment/kube-state-metrics deployment/grafana; do
  oc -n "$NS" rollout status "$w" --timeout=5m >&2 || die "$w not ready after 5 minutes: oc -n $NS describe $w"
done

# --- Health check ----------------------------------------------------------------------------------
api() { oc -n "$NS" exec "$1" -c prometheus -- wget -qO- "http://localhost:9090/api/v1/$2"; }
targets_py='import json, sys
t = json.load(sys.stdin)["data"]["activeTargets"]
up = sum(x["health"] == "up" for x in t)
down = " ".join(sorted({x["labels"]["job"] for x in t if x["health"] == "down"}))
print(f"Prometheus A targets up: {up}/{len(t)}" + (f" (down jobs: {down})" if down else ""))
sys.exit(3 if any(x["health"] == "unknown" for x in t) else 0)'
for _ in $(seq 12); do  # a restarted Prometheus reports "unknown" until its first scrape
  rc=0; out=$(api prometheus-raw-0 'targets?state=active' | python3 -c "$targets_py") || rc=$?
  [ "$rc" = 3 ] || break; sleep 5
done
echo "$out"
rules_py='import json, sys
bad = [(r["name"], r.get("lastError", "")) for g in json.load(sys.stdin)["data"]["groups"] for r in g["rules"] if r["health"] == "err"]
print(f"{sys.argv[1]} rule evaluation errors: {len(bad)}")
for n, e in bad:
    print(f"  {n}: {e}")
sys.exit(1 if bad else 0)'
errors=0
for p in prometheus-raw-0 prometheus-agg-0; do api "$p" rules | python3 -c "$rules_py" "$p" || errors=1; done

echo "Grafana: https://$(oc -n "$NS" get route grafana -o jsonpath='{.spec.host}')"
echo "Next: label the namespaces of each client: oc label namespace <ns> client=<team>"
[ "$errors" = 0 ] || die "rule evaluation errors (above): check the rules and the scrape targets"

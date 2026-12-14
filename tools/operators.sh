#!/usr/bin/env bash
# operators.sh list | update --yes : OLM subscriptions vs PackageManifest default channel.
set -euo pipefail
here=$(dirname "$0")
oc() { "$here/sandbox.sh" "$@"; }

# NS NAME PKG CHANNEL CURRENT_CSV DEFAULT_CHANNEL HEAD_CSV (tab separated)
rows() {
  local pm subs
  pm=$(mktemp) subs=$(mktemp)
  oc get packagemanifest -n openshift-marketplace -o json >"$pm"
  oc get subscriptions.operators.coreos.com -A -o json >"$subs"
  jq -r --slurpfile pmf "$pm" '
    $pmf[0] as $pm | .items[] | . as $s
    | ($pm.items[] | select(.metadata.name == $s.spec.name and .status.catalogSource == $s.spec.source)) as $p
    | [$s.metadata.namespace, $s.metadata.name, $s.spec.name, $s.spec.channel,
       ($s.status.currentCSV // "-"), $p.status.defaultChannel,
       (($p.status.channels[] | select(.name == $p.status.defaultChannel) | .currentCSV) // "-")] | @tsv' "$subs"
  rm -f "$pm" "$subs"
}

case "${1:-}" in
list)
  { printf 'NAMESPACE\tSUBSCRIPTION\tCHANNEL\tCURRENT_CSV\tPHASE\tDEFAULT_CHANNEL\tHEAD_CSV\n'
    rows | while IFS=$'\t' read -r ns name _pkg ch cur def head; do
      phase=$(oc get csv "$cur" -n "$ns" -o jsonpath='{.status.phase}' 2>/dev/null || true)
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$ns" "$name" "$ch" "$cur" "${phase:--}" "$def" "$head"
    done; } | column -t -s $'\t'
  ;;
update)
  [ "${2:-}" = "--yes" ] || { echo "operators.sh: update changes channels and approves install plans; rerun with --yes" >&2; exit 1; }
  rows | while IFS=$'\t' read -r ns name _pkg ch _cur def _head; do
    if [ "$ch" != "$def" ]; then
      echo "patch $ns/$name: channel $ch -> $def"
      oc patch subscription.operators.coreos.com "$name" -n "$ns" --type merge -p "{\"spec\":{\"channel\":\"$def\"}}"
    fi
  done
  # approve only unapproved plans (never delete anything)
  oc get installplan -A -o json |
    jq -r '.items[] | select(.spec.approved == false) | "\(.metadata.namespace) \(.metadata.name)"' |
    while read -r ns ip; do
      echo "approve $ns/$ip"
      oc patch installplan "$ip" -n "$ns" --type merge -p '{"spec":{"approved":true}}'
    done
  ;;
*) echo "usage: operators.sh list | update --yes" >&2; exit 1 ;;
esac

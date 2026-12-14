#!/usr/bin/env bash
# operators.sh list | update --yes : OLM subscriptions vs PackageManifest default channel.
set -euo pipefail
here=$(dirname "$0")
oc() { "$here/sandbox.sh" "$@"; }

# One tab-separated row per Subscription: NS NAME CHANNEL CURRENT_CSV DEFAULT_CHANNEL HEAD_CSV.
# A Subscription with no matching PackageManifest gets DEFAULT_CHANNEL=UNRESOLVED.
rows() {
  local pm subs
  pm=$(mktemp) subs=$(mktemp)
  oc get packagemanifest -n openshift-marketplace -o json >"$pm" || return 1
  oc get subscriptions.operators.coreos.com -A -o json >"$subs" || return 1
  jq -r --slurpfile pmf "$pm" '
    $pmf[0] as $pm | .items[] | . as $s
    | ([$pm.items[] | select(.metadata.name == $s.spec.name and .status.catalogSource == $s.spec.source)][0]) as $p
    | [$s.metadata.namespace, $s.metadata.name, $s.spec.channel, ($s.status.currentCSV // "-"),
       ($p.status.defaultChannel // "UNRESOLVED"),
       (if $p then (($p.status.channels[] | select(.name == $p.status.defaultChannel) | .currentCSV) // "-")
        else "no PackageManifest for \($s.spec.name) in \($s.spec.source)" end)] | @tsv' "$subs"
  rm -f "$pm" "$subs"
}

case "${1:-}" in
list)
  data=$(rows) || exit 1
  { printf 'NAMESPACE\tSUBSCRIPTION\tCHANNEL\tCURRENT_CSV\tPHASE\tDEFAULT_CHANNEL\tHEAD_CSV\n'
    while IFS=$'\t' read -r ns name ch cur def head; do
      [ -n "$ns" ] || continue
      phase=$(oc get csv "$cur" -n "$ns" -o jsonpath='{.status.phase}' 2>/dev/null || true)
      [ "$def" != UNRESOLVED ] || echo "WARNING: $ns/$name unresolved: $head" >&2
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$ns" "$name" "$ch" "$cur" "${phase:--}" "$def" "$head"
    done <<<"$data"; } | column -t -s $'\t'
  ;;
update)
  [ "${2:-}" = "--yes" ] || { echo "operators.sh: update changes channels and approves install plans; rerun with --yes" >&2; exit 1; }
  data=$(rows) || exit 1
  unresolved=0 handled=""
  while IFS=$'\t' read -r ns name ch _cur def head; do
    [ -n "$ns" ] || continue
    if [ "$def" = UNRESOLVED ]; then
      echo "WARNING: $ns/$name unresolved, skipped: $head" >&2
      unresolved=1
      continue
    fi
    handled="$handled $ns/$name"
    if [ "$ch" != "$def" ]; then
      echo "patch $ns/$name: channel $ch -> $def"
      oc patch subscription.operators.coreos.com "$name" -n "$ns" --type merge -p "{\"spec\":{\"channel\":\"$def\"}}"
    fi
  done <<<"$data"
  # approve only unapproved plans owned by the Subscriptions handled above (never delete anything)
  plans=$(oc get installplan -A -o json | jq -r --arg subs "$handled" '
    ($subs | split(" ")) as $h
    | .items[] | select(.spec.approved == false)
    | . as $ip
    | select(any($ip.metadata.ownerReferences[]?;
        .kind == "Subscription" and (($ip.metadata.namespace + "/" + .name) as $k | any($h[]; . == $k))))
    | [.metadata.namespace, .metadata.name, (.spec.clusterServiceVersionNames | join(","))] | @tsv')  || exit 1
  while IFS=$'\t' read -r ns ip csvs; do
    [ -n "$ns" ] || continue
    echo "approve $ns/$ip (CSVs: $csvs)"
    oc patch installplan "$ip" -n "$ns" --type merge -p '{"spec":{"approved":true}}'
  done <<<"$plans"
  exit "$unresolved"
  ;;
*) echo "usage: operators.sh list | update --yes" >&2; exit 1 ;;
esac

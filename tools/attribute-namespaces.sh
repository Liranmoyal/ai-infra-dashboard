#!/usr/bin/env bash
# List namespaces by attribution source (client label, requester annotation, none).
# Dry run by default. --apply writes the client label from openshift.io/requester
# where that value is a valid label value; it never overwrites or deletes anything.
set -euo pipefail

usage() { echo "usage: $0 [--apply] [--include-system]" >&2; exit 2; }
apply=0 include_system=0
for arg in "$@"; do
  case "$arg" in
    --apply) apply=1 ;;
    --include-system) include_system=1 ;;
    -h|--help) usage ;;
    *) echo "unknown argument: $arg" >&2; usage ;;
  esac
done

valid_label_value() {
  [[ ${#1} -le 63 && $1 =~ ^[A-Za-z0-9]([-A-Za-z0-9_.]*[A-Za-z0-9])?$ ]]
}

# one line per namespace: name, client label, requester annotation, split by \x1f
# (not tab: a whitespace IFS collapses empty fields)
rows=$(oc get namespaces -o json | jq -r --argjson sys "$include_system" '
  .items[].metadata
  | select($sys == 1 or (.name | test("^(openshift-|kube-)|^(default|openshift)$") | not))
  | [.name, (.labels.client // ""), (.annotations["openshift.io/requester"] // "")]
  | join("\u001f")')

labelled=() requester=() none=() to_label=() manual=()
while IFS=$'\x1f' read -r ns client req; do
  [[ -z $ns ]] && continue
  if [[ -n $client ]]; then
    labelled+=("$ns  client=$client")
  elif [[ -n $req ]]; then
    if valid_label_value "$req"; then
      requester+=("$ns  requester=$req")
      to_label+=("$ns"$'\t'"$req")
    else
      requester+=("$ns  requester=$req  (not a valid label value: set the client label by hand)")
      manual+=("$ns  requester=$req")
    fi
  else
    none+=("$ns")
  fi
done <<<"$rows"

group() { local title=$1; shift; echo "== $title ($#) =="; if (($#)); then printf '  %s\n' "$@"; fi; }
group "label: client label set" ${labelled[@]+"${labelled[@]}"}
group "requester: openshift.io/requester annotation only" ${requester[@]+"${requester[@]}"}
group "none: unattributed" ${none[@]+"${none[@]}"}

if ((apply == 0)); then
  echo "dry run: nothing changed. Re-run with --apply to label ${#to_label[@]} namespace(s) from the requester."
  exit 0
fi

for entry in ${to_label[@]+"${to_label[@]}"}; do
  ns=${entry%%$'\t'*} req=${entry#*$'\t'}
  # no --overwrite: oc refuses if a client label appeared since the listing
  oc label namespace "$ns" "client=$req"
  echo "labelled: $ns client=$req"
done
for m in ${manual[@]+"${manual[@]}"}; do echo "manual: $m"; done

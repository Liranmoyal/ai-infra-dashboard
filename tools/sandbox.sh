#!/usr/bin/env bash
# Run `oc <args>` against the sandbox cluster, refusing if the local oc points elsewhere.
set -euo pipefail
want="${SANDBOX_SERVER:-https://api.ocp.22w5c.sandbox5154.opentlc.com:6443}"
have=$(oc whoami --show-server 2>/dev/null || true)
if [ "$have" != "$want" ]; then
  echo "sandbox.sh: oc server is '${have:-none}', expected '$want' (token expired or wrong cluster, run oc login)" >&2
  exit 2
fi
exec oc "$@"

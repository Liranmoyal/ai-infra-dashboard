#!/usr/bin/env bash
# Offline checks for tools/sandbox.sh and tools/operators.sh guards.
set -u
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if "$@"; then echo "ok: $*"; else echo "FAIL: $*"; fail=1; fi; }

# wrong cluster: must exit non-zero and say how to fix it
out=$(SANDBOX_SERVER=https://wrong.example:6443 tools/sandbox.sh get nodes 2>&1); rc=$?
check test "$rc" -ne 0
check grep -q "oc login" <<<"$out"

# update without --yes must refuse (before touching the cluster)
out=$(SANDBOX_SERVER=https://wrong.example:6443 tools/operators.sh update 2>&1); rc=$?
check test "$rc" -ne 0
check grep -q -- "--yes" <<<"$out"

exit "$fail"

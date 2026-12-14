#!/usr/bin/env bash
# Stub-oc tests for tools/operators.sh: unresolved subscriptions and the InstallPlan approval filter.
set -u
cd "$(dirname "$0")/.." || exit 1
root=$PWD
fail=0
check() { if "$@"; then echo "ok: $*"; else echo "FAIL: $*"; fail=1; fi; }

PATCH_LOG=$(mktemp)
export PATCH_LOG
run() { PATH="$root/tests/fixtures/operators/bin:$PATH" SANDBOX_SERVER=https://stub:6443 "$root/tools/operators.sh" "$@"; }

out=$(run list 2>&1); rc=$?
check test "$rc" -eq 0
check grep -q "WARNING: ns2/orphan unresolved" <<<"$out"
check grep -q "UNRESOLVED" <<<"$out"

out=$(run update --yes 2>&1); rc=$?
check test "$rc" -ne 0
check grep -q "approve ns1/mine (CSVs: good.v2)" <<<"$out"
check grep -q "patch ns1/good-extra: channel old -> stable" <<<"$out"
check test "$(grep -c 'patch installplan mine' "$PATCH_LOG")" -eq 1
check test "$(grep -c 'installplan' "$PATCH_LOG")" -eq 1 # foreign, unowned and substring-named (ns1/good vs ns1/good-extra) plans untouched

exit "$fail"

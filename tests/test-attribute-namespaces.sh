#!/usr/bin/env bash
# shellcheck disable=SC2016 # bash -c scripts use their own positional $1 on purpose
# Offline test for tools/attribute-namespaces.sh against a stub `oc` on PATH.
set -u
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if "$@"; then echo "ok: $*"; else echo "FAIL: $*"; fail=1; fi; }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
calls="$tmp/oc-label-calls"
cat >"$tmp/namespaces.json" <<'JSON'
{"items": [
  {"metadata": {"name": "team-a", "labels": {"client": "acme"}, "annotations": {"openshift.io/requester": "bob"}}},
  {"metadata": {"name": "proj-b", "annotations": {"openshift.io/requester": "alice"}}},
  {"metadata": {"name": "proj-c", "annotations": {"openshift.io/requester": "a@b.com"}}},
  {"metadata": {"name": "proj-d"}},
  {"metadata": {"name": "openshift-monitoring", "annotations": {"openshift.io/requester": "system"}}}
]}
JSON
cat >"$tmp/oc" <<EOF2
#!/usr/bin/env bash
case "\$1" in
  get) cat "$tmp/namespaces.json" ;;
  label) echo "\$*" >>"$calls" ;;
  *) echo "stub oc: unexpected \$*" >&2; exit 1 ;;
esac
EOF2
chmod +x "$tmp/oc"
export PATH="$tmp:$PATH"

# dry run: three groups, nothing labelled
out=$(tools/attribute-namespaces.sh 2>&1); rc=$?
echo "$out"
check test "$rc" -eq 0
check test ! -e "$calls"
check grep -q "== label" <<<"$out"
check grep -q "== requester" <<<"$out"
check grep -q "== none" <<<"$out"
check grep -q "team-a" <<<"$out"
check grep -q "proj-b" <<<"$out"
check grep -q "proj-c.*a@b.com" <<<"$out"
check grep -q "proj-d" <<<"$out"
check bash -c '! grep -q openshift-monitoring <<<"$1"' _ "$out"

# --include-system lists system namespaces
out=$(tools/attribute-namespaces.sh --include-system 2>&1)
check grep -q "openshift-monitoring" <<<"$out"
check test ! -e "$calls"

# --apply: labels only proj-b, never --overwrite, lists proj-c for manual handling
out=$(tools/attribute-namespaces.sh --apply 2>&1); rc=$?
echo "$out"
check test "$rc" -eq 0
check test "$(wc -l <"$calls" | tr -d ' ')" -eq 1
check grep -q "^label namespace proj-b client=alice$" "$calls"
check bash -c '! grep -q -- "--overwrite" "$1"' _ "$calls"
check grep -q "manual.*proj-c" <<<"$out"

# unknown argument is refused
tools/attribute-namespaces.sh --bogus >/dev/null 2>&1; rc=$?
check test "$rc" -ne 0

exit "$fail"

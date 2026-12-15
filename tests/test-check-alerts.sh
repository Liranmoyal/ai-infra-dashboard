#!/usr/bin/env bash
# Self-test of tools/check-alerts.py: an ungated _v1 rule and a name B drops must be caught, and so must a bad runbook_url.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cat >"$tmp/bad.rules.yaml" <<'EOF'
groups:
  - name: g
    rules:
      - record: client:ungated_v1:1h
        expr: sum_over_time(a[1h])
      # minute() == 0 in a comment does not count
      - record: client:dropped_v1:1d
        expr: b and on () (minute() == 0)
      - record: client:good_v1:1h
        expr: |2
            c
          and on ()
            (minute() == 0)
EOF
out=$(python3 -I -c '
import importlib.util, re, sys
spec = importlib.util.spec_from_file_location("ca", "tools/check-alerts.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
print("\n".join(m.v1_problems(sys.argv[1], re.compile("client:.*_v1:1h"))))' "$tmp/bad.rules.yaml")
grep -q 'ungated_v1:1h lacks the minute() == 0 gate' <<<"$out" || { echo "test-check-alerts: ungated rule not caught" >&2; exit 1; }
grep -q 'dropped_v1:1d does not match' <<<"$out" || { echo "test-check-alerts: dropped name not caught" >&2; exit 1; }
! grep -q good_v1 <<<"$out" || { echo "test-check-alerts: good rule flagged" >&2; exit 1; }

# runbook_url: missing, wrong prefix and unknown anchor are caught; anchors follow GitHub's rule.
cat >"$tmp/runbooks.md" <<'EOF'
## Hardware, layer 1
### GpuGood
EOF
out=$(python3 -I -c '
import importlib.util, sys
spec = importlib.util.spec_from_file_location("ca", "tools/check-alerts.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
known = m.anchors(sys.argv[1])
assert known == {"hardware-layer-1", "gpugood"}, known
for name, url in [("GpuGood", m.RUNBOOK + "gpugood"), ("NoUrl", None),
                  ("WrongPrefix", "https://example.com/runbooks.md#gpugood"), ("NoHeading", m.RUNBOOK + "noheading")]:
    print(m.runbook_problem(name, {"runbook_url": url} if url else {}, known) or "")' "$tmp/runbooks.md")
grep -q 'NoUrl lacks runbook_url' <<<"$out" || { echo "test-check-alerts: missing runbook_url not caught" >&2; exit 1; }
grep -q 'WrongPrefix runbook_url does not start with' <<<"$out" || { echo "test-check-alerts: wrong prefix not caught" >&2; exit 1; }
grep -q 'NoHeading runbook_url anchor #noheading has no heading' <<<"$out" || { echo "test-check-alerts: unknown anchor not caught" >&2; exit 1; }
! grep -q GpuGood <<<"$out" || { echo "test-check-alerts: good runbook_url flagged" >&2; exit 1; }
echo "test-check-alerts: pass"

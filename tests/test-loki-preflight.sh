#!/usr/bin/env bash
# shellcheck disable=SC2016 # bash -c scripts use their own positional $1 on purpose
# Offline test for tools/loki-preflight.sh against a stub Loki (tiny python handler).
set -u
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if "$@"; then echo "ok: $*"; else echo "FAIL: $*"; fail=1; fi; }

tmp=$(mktemp -d)
pid=""
trap '[ -n "$pid" ] && kill "$pid" 2>/dev/null; rm -rf "$tmp"' EXIT
cat >"$tmp/server.py" <<'PY'
import http.server, json, os, re, sys, urllib.parse
root = sys.argv[1]
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        with open(os.path.join(root, "requests.log"), "a") as f:
            f.write("%s auth=%s\n" % (self.path, self.headers.get("Authorization", "")))
        m = re.match(r"^/api/logs/v1/[^/]+/loki/api/v1/(.*)$", urllib.parse.urlparse(self.path).path)
        if not m:
            self.send_response(404); self.end_headers(); return
        rest = m.group(1)
        v = re.match(r"^label/([^/]+)/values$", rest)
        name = {"labels": "labels.json", "query": "query.json"}.get(rest) or (v and "values-%s.json" % v.group(1))
        path = os.path.join(root, "data", name or "missing")
        body = open(path).read() if os.path.exists(path) else '{"status":"success","data":[]}'
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(body.encode())
    def log_message(self, *a): pass
s = http.server.HTTPServer(("127.0.0.1", 0), H)
open(os.path.join(root, "port"), "w").write(str(s.server_port))
s.serve_forever()
PY
mkdir "$tmp/data"
python3 -I "$tmp/server.py" "$tmp" & pid=$!
for _ in $(seq 50); do [ -s "$tmp/port" ] && break; sleep 0.1; done
url="http://127.0.0.1:$(cat "$tmp/port")"

# case 1: empty label list, no kernel lines -> non-zero, "no kernel messages"
echo '{"status":"success","data":[]}' >"$tmp/data/labels.json"
echo '{"status":"success","data":{"resultType":"vector","result":[]}}' >"$tmp/data/query.json"
out=$(tools/loki-preflight.sh "$url" infrastructure 2>&1); rc=$?
echo "$out"
check test "$rc" -ne 0
check grep -q "no kernel messages" <<<"$out"
check grep -q "missing.*log_type" <<<"$out"

# case 2: expected labels and a kernel line present -> exit 0, token sent
echo '{"status":"success","data":["kubernetes_namespace_name","kubernetes_pod_name","kubernetes_host","log_type"]}' >"$tmp/data/labels.json"
echo '{"status":"success","data":["application","infrastructure"]}' >"$tmp/data/values-log_type.json"
echo '{"status":"success","data":["gpu-node-1"]}' >"$tmp/data/values-kubernetes_host.json"
echo '{"status":"success","data":{"resultType":"vector","result":[{"metric":{},"value":[1765700000,"3"]}]}}' >"$tmp/data/query.json"
: >"$tmp/requests.log"
out=$(LOKI_TOKEN=test-token tools/loki-preflight.sh "$url" infrastructure 2>&1); rc=$?
echo "$out"
check test "$rc" -eq 0
check grep -q "ok.*kubernetes_host" <<<"$out"
check grep -q "gpu-node-1" <<<"$out"
check bash -c '! grep -q "no kernel messages" <<<"$1"' _ "$out"
check grep -q "/api/logs/v1/infrastructure/loki/api/v1/labels auth=Bearer test-token" "$tmp/requests.log"

# missing arguments are refused
tools/loki-preflight.sh >/dev/null 2>&1; rc=$?
check test "$rc" -ne 0

exit "$fail"

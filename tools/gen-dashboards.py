#!/usr/bin/env python3
"""Generates the three GPU usage dashboards: dashboards/{gpu-fleet,gpu-clients,serving-platform}.json.

Raw metric and label names live once, in the constants below. Expressions that several panels
need, or long joins, are recording rules in rules/dashboard.rules.yaml (group gpu-dashboard).
After a change:
    python3 tools/gen-dashboards.py dashboards && make test-dashboards
Usage: gen-dashboards.py OUTDIR [gpu-fleet|gpu-clients|serving-platform ...]
"""
import functools
import json
import os
import re
import subprocess
import sys

# ---------- names (dcgm-exporter 4.9.0, sandbox capture 2026-12-14) ----------
M_UTIL = "DCGM_FI_DEV_GPU_UTIL_RATIO"  # 0..1; every GPU has it, so it also fills the variables
M_FB_CAP = "DCGM_FI_DEV_FB_CAPACITY_BYTES"
M_POWER = "DCGM_FI_DEV_BOARD_POWER_WATTS"
M_POWER_LIMIT = "DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS"  # not in the default counters
M_TEMP = "DCGM_FI_DEV_GPU_TEMP_CELSIUS"
M_SLOWDOWN = "DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS"  # not in the default counters
M_XID = "DCGM_FI_DEV_XID_ERROR"  # last XID code; no series until a first XID
HOST = "hostname"  # DCGM node label (lowercase in 4.x)
COMPLETE = "client:gpu_hour_complete_v1:1h"
COVERAGE = "client:gpu_hour_coverage_v1:1h"  # 0..1 share of the hour Prometheus A was up
HEARTBEAT = "client:gpu_hour_heartbeat_v1:1h"  # same share, cluster-wide, written every hour even with no GPU allocated
TOKENS = "client:vllm_tokens_v1:1h"  # vLLM tokens in the hour per client, namespace, model_name, type
CLIENT_SEL = '{client=~"$client"}'

RAW = {"type": "prometheus", "uid": "prometheus-raw"}
AGG = {"type": "prometheus", "uid": "prometheus-agg"}
LOKI_INFRA = {"type": "loki", "uid": "${loki_infra}"}
LOKI_APP = {"type": "loki", "uid": "${loki_app}"}
MIXED = {"type": "datasource", "uid": "-- Mixed --"}
TAGS = ["gpu-usage"]
LINKS = [{"type": "dashboards", "tags": TAGS, "asDropdown": False, "title": "GPU dashboards",
          "includeVars": False, "keepTime": True}]
TILE_H = 4  # every stat tile is this high; a row of n tiles splits the 24 columns evenly


class Layout:
    def __init__(self):
        self.x = self.y = self.rowh = 0
        self.id = 0
        self.panels = []
        self.target = self.panels  # a collapsed row keeps its panels inside the row

    def full(self):
        """No ragged lines: every line of panels fills the 24 columns, at one height."""
        line = [q for q in self.target if q["gridPos"]["y"] == self.y and q["type"] != "row"]
        assert self.x in (0, 24), f"ragged line ending with {self.target[-1].get('title')}: {self.x}/24 columns"
        assert len({q["gridPos"]["h"] for q in line}) <= 1, f"mixed heights in line: {[q['title'] for q in line]}"

    def add(self, p, w, h):
        if self.x + w > 24:
            self.full()
            self.x, self.y, self.rowh = 0, self.y + self.rowh, 0
        self.id += 1
        p["id"] = self.id
        p["gridPos"] = {"h": h, "w": w, "x": self.x, "y": self.y}
        self.x += w
        self.rowh = max(self.rowh, h)
        self.target.append(p)

    def tiles(self, *ps):
        """One full-width line of equal stat tiles."""
        assert 24 % len(ps) == 0, f"{len(ps)} tiles do not split 24 columns evenly"
        for p in ps:
            self.add(p, 24 // len(ps), TILE_H)

    def row(self, title, collapsed=False):
        if self.panels:
            self.full()
        self.x, self.y, self.rowh = 0, self.y + self.rowh, 0
        p = {"type": "row", "title": title, "collapsed": collapsed, "panels": []}
        self.target = self.panels
        self.add(p, 24, 1)
        self.x, self.y, self.rowh = 0, self.y + 1, 0
        if collapsed:
            self.target = p["panels"]


# Grafana variables that are not valid PromQL outside a string; swapped for unused durations while formatting.
GRAFANA_DURATIONS = {"$__rate_interval": "997ms", "$__range": "991ms", "$__interval": "983ms", "$tz": "977ms"}
_STR = r'"(?:[^"\\]|\\.)*"'
_STR_ARGS = re.compile(rf"^\s*{_STR}(?:,\s*{_STR})*,?$")


@functools.lru_cache(maxsize=None)
def promql(expr):
    """The query laid out by promtool's PromQL formatter (one operation per line once it is long), with
    consecutive string arguments (label_replace) kept on one line. promtool also rejects an invalid query."""
    q = expr
    for var, dur in GRAFANA_DURATIONS.items():
        assert dur not in expr, f"placeholder {dur} already in {expr}"
        q = q.replace(var, dur)
    r = subprocess.run(["promtool", "--experimental", "promql", "format", q], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"invalid PromQL: {expr}\n{r.stderr}")
    q = r.stdout.rstrip("\n")
    for var, dur in GRAFANA_DURATIONS.items():
        q = q.replace(dur, var)
    out = []
    for line in q.split("\n"):
        if _STR_ARGS.match(line) and out and _STR_ARGS.match(out[-1]) and out[-1].endswith(","):
            out[-1] += " " + line.strip()
        else:
            out.append(line)
    return "\n".join(out)


def t(expr, legend="", ref="A", ds=RAW, instant=False, fmt=None, interval=None):
    d = {"refId": ref, "datasource": ds, "expr": promql(expr), "legendFormat": legend or "__auto",
         "range": not instant, "instant": instant}
    if fmt:
        d["format"] = fmt
    if interval:
        d["interval"] = interval
    return d


def lt(expr, ref="A", ds=LOKI_INFRA, legend="", qtype="range"):
    return {"refId": ref, "datasource": ds, "expr": expr, "legendFormat": legend, "queryType": qtype}


# ---------- panel help: the first part of every (i) tooltip ----------
# Plain words: what the number means and what good or bad looks like. Every panel title must be here;
# the panel's own desc (technical details) follows, then unit and data source.
PANEL_HELP = {
    # GPU fleet
    "GPUs": "How many GPUs send metrics right now. Should match the GPUs you own; fewer means a GPU or its exporter is missing.",
    "GPUs allocated": "How many GPUs are held by running pods right now. Close to 'GPUs' means the fleet is fully handed out.",
    "Busy (fleet average)": "On average, how much of the time the GPUs are actually working. High is good use; low means GPUs sit idle.",
    "Idle allocated GPUs": "GPUs that are handed out but not working, added up. For example 1.5 = one and a half GPUs wasted right now. Lower is better.",
    "Power draw": "Total electrical power the selected GPUs draw right now.",
    "GPUs with an XID": "GPUs that reported a driver error (XID). 'none reported' is the normal, healthy state. Any number here needs a look at the kernel log.",
    "Who uses each GPU": "One row per GPU: who uses it, which pod and which model, and how busy it is now. Empty user = the GPU is free.",
    "Allocated share of GPUs by model, 30-day projection": "How full each GPU model is (allocated GPUs out of all its "
        "GPUs), and, dashed, where the trend of the selected range puts it 30 days later. Amber and red are the 80% "
        "and 90% capacity levels.",
    "Capacity forecast by model": "One row per GPU model: its GPUs, how many are allocated, the allocated share now "
        "and in 30 days if the trend of the selected range goes on. Amber at 80%, red at 90%: time to plan more GPUs.",
    "GPU models": "One row per GPU model: how many GPUs, how many handed out, how busy, and the limits the GPUs report. 'Degraded GPUs' above 0 means busy is measured roughly for those GPUs.",
    "Busy by GPU model": "How busy each GPU model is over time, on average. Low lines on a model nobody can get means it is held but not used.",
    "Allocated GPUs by model": "How many GPUs of each model are held by pods over time.",
    "Busy per GPU": "How busy each GPU is over time. A dashed orange line means the number is a rough fallback (no profiling data).",
    "Efficiency per GPU (SM active)": "How much of each GPU's compute cores are active. For depth only: low here is not waste by itself.",
    "Memory used per GPU": "How full each GPU's memory is. Near 100% risks out-of-memory errors; vLLM reserves most memory on purpose, so high is normal for model servers.",
    "Power per GPU (% of limit)": "Power draw compared with each GPU's power limit. Near or above 100% means the GPU is power-capped and slows down.",
    "Temperature (% of slowdown)": "How close each GPU is to the temperature where it slows itself down to cool off. Amber and red are the GpuTemperature alert levels; hot under load is normal while it stays green.",
    "Temperature per GPU": "Temperature of each GPU over time. Compare with 'Temperature (% of slowdown)'; a steady climb means cooling trouble.",
    "NVLink TX per GPU": "How fast each GPU sends data to the other GPUs over NVLink. Only GPUs with NVLink (HGX boards) show lines.",
    "NVLink RX per GPU": "How fast each GPU receives data from the other GPUs over NVLink. Only GPUs with NVLink (HGX boards) show lines.",
    "NVLink errors per GPU": "NVLink link errors per second on each GPU. Flat at 0 is healthy; a steady line or any failed recovery points at a bad link.",
    "GPU nodes (count)": "How many nodes the cluster labels as having GPUs, whatever the filters above.",
    "GPUs (node capacity)": "How many GPUs the nodes announce to Kubernetes. Should match 'GPUs' at the top; a gap means GPUs without metrics.",
    "GPU nodes without DCGM data": "GPU nodes that send no GPU metrics. 0 is good; anything else means usage on that node is not counted.",
    "GPU nodes": "Every GPU node with its model, instance type, CPU, memory and GPU counts. 'NO DCGM DATA' in red means that node's GPU usage is not counted.",
    "GPU limits": "Every GPU with its memory size, power limit and slowdown temperature, as the GPU itself reports them.",
    # GPU clients
    "Idle GPU-hours": "GPU-hours that were handed out but not used, all clients, in the selected range. Lower is better.",
    "Allocated GPU-hours": "GPU-hours handed out to all clients in the selected range.",
    "Busy share of allocated": "Of the GPU-hours handed out, the share that was actually used. Higher is better; low means GPUs are held idle.",
    "Hours without complete data": "Hours in the range whose numbers are missing or incomplete, so they are left out of every total. 0 is good.",
    "Collection coverage (avg)": "How much of each hour the data collection worked, on average. 100% is good; below about 98% some hours are left out.",
    "Age of newest finalized hour": "How long ago the newest hourly number was written. Under 1 hour is normal; over 2 hours means the hourly numbers stopped.",
    "Top 10 idle clients": "The clients that wasted the most GPU-hours (handed out, not used) in the range.",
    "Busy and idle GPU-hours per hour": "Used and wasted GPU-hours for each hour, all clients. Gaps are hours with incomplete data.",
    "Per client and GPU model totals": "The same totals split by GPU model, so hours on different models are never "
                                       "added up. Use it to charge each model at its own price.",
    "Per client totals": "For each client in the range: GPU-hours held, used and idle, the used share, efficiency, data coverage and hours left out.",
    "Unattributed share": "Share of GPU-hours that belong to no known client. Near 0% is good; a high share means namespaces need an owner.",
    "Unattributed GPU-hours": "GPU-hours allocated (held) in namespaces without an owner. 0 is good.",
    "GPUs held by these clients": "One row per GPU held by the selected clients: namespace, pod, model, how busy and how much memory right now.",
    "Allocated GPUs now per client": "How many GPUs each client holds over time.",
    "Busy GPUs now per client": "How many GPUs' worth of work each client actually does over time. Far below 'Allocated GPUs now' means GPUs are held idle.",
    "Namespaces by attribution source": "How namespaces get their owner: a 'client' label, the user who created the project, or none. 'none' should be small.",
    "Allocated GPUs by workload type": "GPUs held right now by model servers (inference), notebooks (workbench) and everything else.",
    "Unattributed GPUs allocated now": "GPUs held right now by namespaces without an owner. 0 is good.",
    "Quota and use per client": "The GPU funnel per client: promised by Kueue (quota), set aside for admitted jobs (reserved), counted as used by admitted jobs (admitted; their pods may not be running yet), held by any pod (allocated), and actually working (busy). Steps need not shrink in order: reserved can exceed quota when Kueue borrows from a cohort, and allocated can exceed admitted when pods run outside Kueue. A big gap between reserved and busy shows GPUs held but idle.",
    "Quota held but not busy": "GPUs a client has reserved in Kueue but its Kueue jobs do not keep busy right now (GPUs outside Kueue do not count). 0 is good; a high number means quota is held idle while others may wait.",
    "Quota, reserved and busy GPUs": "Kueue quota and reserved GPUs per client and flavor, and busy GPUs per client, over time. Busy far below reserved means reserved GPUs sit idle.",
    "Pending Kueue workloads": "Jobs waiting for Kueue quota, per client. 0 is good; workloads pending for long mean the quota is too small or used up.",
    "Quota vs allocated GPU-hours per hour": "For each finished UTC hour: GPU-hours promised by Kueue (per flavor) and GPU-hours actually held. Quota well above allocated means unused promise.",
    "Tokens per second by client": "How many tokens each client's models read (prompt) and write (generation) per second right now.",
    "Tokens per hour": "Tokens per client and model for each finished UTC hour. Gaps are hours with incomplete data or not yet finished.",
    "Tokens in range per client and model": "Total tokens per client and model over the selected range, from finished hours only.",
    "Allocated vs busy GPU-hours per day": "For each day: GPU-hours held and GPU-hours used, per client. A big gap between the two bars is waste.",
    "Idle GPU-hours per day": "Wasted GPU-hours (held, not used) per client for each day. Lower is better.",
    "Busy share of allocated per day": "For each day, the share of held GPU-hours that was used, per client. Higher is better.",
    "Allocated and busy GPU-hours per hour": "GPU-hours held and used per client, for each UTC hour.",
    "Hour completeness": "Green = the hour's numbers are complete. Red = incomplete, left out of totals. Empty = no number written for that hour.",
    "Collection coverage per hour": "How much of each hour the data collection worked. 100% is good.",
    "Efficiency per hour (SM active)": "Average compute-core activity of each client's GPUs per hour. For depth only, not a waste measure.",
    # Serving and platform
    "Requests per second": "Finished requests per second over all selected vLLM models. A drop to 0 while users send traffic means serving is down.",
    "Time to first token (p95)": "How long the slowest 5% of users wait for the first word of an answer. Lower is better.",
    "Waiting requests": "Requests waiting in line in the selected vLLM pods. Above 0 for long means the model servers are saturated.",
    "KV cache usage (fullest pod)": "How full the working memory of the fullest vLLM pod is. High alone can be normal; it is a problem when requests also wait. Amber and red are the alert levels.",
    "Component pods not ready": "Platform component pods (GPU Operator, NFD, OpenShift AI, llm-d) that are not ready. 0 is good.",
    "Requests by finished reason": "Finished requests per second, split by why they ended. Mostly 'stop' is healthy. 'repetition' or 'length' (orange) hint at loops or runaway answers; 'abort' and 'error' (red) are failures.",
    "Running vs waiting requests": "Requests being processed and requests waiting in line. Waiting above 0 for long means the model server is saturated.",
    "Time to first token": "How long users wait for the first word of an answer (median, p95, p99). Lower is better.",
    "Time between tokens": "Time between words while an answer streams. Lower is smoother; a rise means the server is overloaded.",
    "End-to-end request latency": "Total time per request, from arrival to the last token (median, p95, p99).",
    "Tokens per second": "Tokens read (prompt) and written (generation) per second per model. A drop while traffic stays the same means slowdown.",
    "Queue length per pod": "Requests waiting in each model pod. Above 0 for long means that pod needs more capacity.",
    "KV cache usage per pod": "How full the model's working memory for running requests is. High alone can be normal (vLLM fills it under load); it is a problem when requests also wait or get preempted (VllmSaturated). Amber and red are the alert levels.",
    "Queue time": "How long requests wait before the model starts on them (median, p95, p99). Rising queue time is an early sign of overload.",
    "Preemptions per second": "Requests pushed out of memory and recomputed. 0 is good; above 0 means memory pressure and slow tail answers.",
    "Prefix cache hit rate": "Share of prompt text the server could reuse from earlier requests. Higher is faster and cheaper; a sudden drop means prompts or routing changed.",
    "Router request rate and errors": "Requests per second through the llm-d router, and router errors. Errors should be 0.",
    "Router request latency": "Time per request through the llm-d router (median, p95, p99).",
    "Ready endpoints": "Model server endpoints the llm-d router can send traffic to. 0 means no traffic can be served.",
    "GPU Operator": "Ready pods out of all pods for this component. Both numbers equal is healthy.",
    "NVIDIA driver": "Ready pods out of all pods for this component. Both numbers equal is healthy.",
    "Device plugin": "Ready pods out of all pods for this component. Both numbers equal is healthy.",
    "DCGM exporter": "Ready pods out of all pods for this component. Both numbers equal is healthy; a gap means GPU metrics may be missing.",
    "Operator validator": "Ready pods out of all pods for this component. Both numbers equal is healthy.",
    "Node Feature Discovery": "Ready pods out of all pods for this component. Both numbers equal is healthy.",
    "OpenShift AI operator": "Ready pods out of all pods for this component. Both numbers equal is healthy.",
    "KServe controller": "Ready pods out of all pods for this component. Both numbers equal is healthy.",
    "llm-d scheduler": "Ready pods out of all pods for the llm-d scheduler. 'no pods found' is normal when llm-d is not installed.",
    "Prometheus disk used": "How full the disk of each Prometheus is. Amber and red are the PrometheusStorage alert levels. prometheus-agg holds the finalized billing data: if its disk fills, billing history is lost.",
    "Scrape targets down (raw)": "Metric sources Prometheus A cannot reach. 0 is good.",
    "Scrape targets down (agg)": "Metric sources Prometheus B cannot reach. 0 is good.",
    "Hours without complete data (last 24h)": "Hours of the last day whose hourly numbers are missing or incomplete. 0 is good.",
    "Targets down and pods not ready": "Metric sources that are down and component pods that are not ready. Empty is good.",
    "Container restarts": "Component pods that restarted in the selected range, with the count. Empty is good.",
    "Node log lines": "How many node log lines arrived. 'NO LOGS FOUND' means logs are not forwarded, not that the node is healthy.",
    "Kernel and node error lines": "Node log lines that look like GPU, memory, PCIe, thermal or disk errors. 0 with logs arriving is good.",
    "Log lines per node": "Node log lines per node. A node missing here sends no logs.",
    "Error lines by type": "Error-looking node log lines over time, by kind of error.",
    "Error lines by node": "Error-looking node log lines over time, per node.",
    "Latest kernel errors": "The newest error-looking node log lines, with the XID code and the GPU address when the line has them.",
    "GPU PCI address map": "Maps a GPU address in a log line to the GPU and node.",
    "Xid codes seen": "How often each XID (driver error) code appeared in node logs. Empty is good.",
    "Xid lookup": "Short meaning of common XID codes.",
    "Operator log lines, application tenant": "Log lines from the operator and serving namespaces in this tenant. 'NO LOGS FOUND' means none arrive.",
    "Operator log lines, infrastructure tenant": "Log lines from the operator and serving namespaces in this tenant. 'NO LOGS FOUND' means none arrive.",
    "Operator lines matching severity": "Operator log lines with the chosen severity words, per namespace and pod. Spikes point at the failing component.",
    "Operator logs": "The operator and serving log lines with the chosen severity words, newest first.",
}
_HELP_USED = set()


UNIT_WORDS = {"percentunit": "percent", "watt": "watts", "celsius": "degrees Celsius", "bytes": "bytes",
              "s": "seconds", "reqps": "requests per second", "Bps": "bytes per second", "short": "count", "none": "count",
              "suffix: GPU-h": "GPU-hours"}
DS_WORDS = {"prometheus-raw": "Prometheus A (raw metrics, 30 days)",
            "prometheus-agg": "Prometheus B (finalized hourly numbers, 180 days)",
            "${loki_infra}": "Loki, infrastructure tenant", "${loki_app}": "Loki, application tenant",
            "-- Mixed --": "Loki, application and infrastructure tenants"}


def describe(title, desc, unit, ds):
    """Panel tooltip: plain help, technical details (desc), unit and data source."""
    _HELP_USED.add(title)
    parts = [PANEL_HELP[title], desc]
    if unit:
        parts.append(f"Unit: {UNIT_WORDS[unit]}.")
    if ds:
        parts.append(f"Data source: {DS_WORDS[ds['uid']]}.")
    return " ".join(x for x in parts if x)


# decimals per unit, so the same kind of number shows the same precision on every panel
DECIMALS = {"percentunit": 1, "watt": 0, "celsius": 0, "bytes": 1, "Bps": 1, "s": 1, "reqps": 2, "short": 0, "none": 1,
            "suffix: GPU-h": 1}
BY_NAME = {"mode": "palette-classic-by-name"}  # a series keeps its colour (e.g. one client) in every panel


def panel(kind, title, targets, desc="", unit=None, ds=RAW, defaults=None, overrides=None,
          options=None, transformations=None, noValue=None, decimals=None, **extra):
    """noValue = the text shown when the query returns nothing; say why (e.g. 'No vLLM pods')."""
    fd = {"unit": unit} if unit else {}
    if decimals is not None or unit in DECIMALS:
        fd["decimals"] = DECIMALS[unit] if decimals is None else decimals
    if noValue is not None:
        fd["noValue"] = noValue
    fd.update(defaults or {})
    p = {"type": kind, "title": title, "description": describe(title, desc, unit, ds), "datasource": ds, "targets": targets,
         "fieldConfig": {"defaults": fd, "overrides": overrides or []}, "options": options or {}}
    if transformations:
        p["transformations"] = transformations
    p.update(extra)
    return p


def legend(show=True, calcs=("lastNotNull", "mean", "max"), sort_by="Mean"):
    """Table legend under the graph, busiest series first; tooltip lists all series, highest first."""
    return {"legend": {"showLegend": show, "displayMode": "table", "placement": "bottom", "calcs": list(calcs),
                       "sortBy": sort_by, "sortDesc": True},
            "tooltip": {"mode": "multi", "sort": "desc"}}


def ts(title, targets, desc="", unit=None, ds=RAW, minmax=None, overrides=None, bars=False, steps=None,
       noValue=None, decimals=None, show_legend=True, **extra):
    custom = {"spanNulls": False, "showPoints": "never", "lineWidth": 1, "fillOpacity": 10, "gradientMode": "opacity"}
    if bars:
        custom.update({"drawStyle": "bars", "fillOpacity": 60, "stacking": {"mode": "none"}})
    d = {"custom": custom, "color": BY_NAME}
    if steps:
        d["thresholds"] = {"mode": "absolute", "steps": steps}
        custom["thresholdsStyle"] = {"mode": "line+area"}
    if minmax:
        d["min"], d["max"] = minmax
    return panel("timeseries", title, targets, desc, unit, ds, d, overrides, legend(show_legend),
                 noValue=noValue, decimals=decimals, **extra)


def stat_options(text_mode="value", spark=False):
    """Every tile looks the same: coloured value (colour only from thresholds), centred, optional sparkline."""
    return {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}, "colorMode": "value",
            "graphMode": "area" if spark else "none", "textMode": text_mode, "justifyMode": "center",
            "wideLayout": True, "showPercentChange": False}


def stat(title, expr, desc="", unit=None, ds=RAW, steps=None, noValue=None, mappings=None, targets=None,
         text_mode="value", spark=False, decimals=None):
    """spark=True runs the query over the time range (not instant) to draw a sparkline under the current value."""
    d = {"thresholds": {"mode": "absolute", "steps": steps or TXT}, "color": {"mode": "thresholds"}}
    if mappings:
        d["mappings"] = mappings
    return panel("stat", title, targets or [t(expr, instant=not spark, ds=ds)], desc, unit, ds, d,
                 options=stat_options(text_mode, spark), noValue=noValue, decimals=decimals)


def table(title, targets, rename, desc="", ds=RAW, overrides=None, noValue=None, cell_noValue=None, widths=None,
          merge=True):
    """targets are instant table queries merged into one row per series key. Only the `rename` columns show, in
    that order, so internal labels (__name__, job, instance, info values) stay hidden. noValue = text for an
    empty table, cell_noValue = text for an empty cell, widths = {column: pixels}."""
    tr = [{"id": "merge", "options": {}}] if merge else []
    tr.append({"id": "filterFieldsByName", "options": {"include": {"names": list(rename)}}})
    tr.append({"id": "organize", "options": {"excludeByName": {}, "renameByName": rename,
                                             "indexByName": {k: i for i, k in enumerate(rename)}}})
    ovr = [] if cell_noValue is None else [
        {"matcher": {"id": "byRegexp", "options": ".*"}, "properties": [{"id": "noValue", "value": cell_noValue}]}]
    ovr += overrides or []
    ovr += [{"matcher": {"id": "byName", "options": rename[k]}, "properties": [{"id": "custom.width", "value": w}]}
            for k, w in (widths or {}).items()]
    return panel("table", title, targets, desc, None, ds, {"custom": {"align": "auto", "minWidth": 80}}, ovr,
                 {"showHeader": True, "cellHeight": "sm"}, tr, noValue=noValue)


def unit_override(name, unit):
    """Table column unit, with the same decimals as panels of that unit."""
    props = [{"id": "unit", "value": unit}] + ([{"id": "decimals", "value": DECIMALS[unit]}] if unit in DECIMALS else [])
    return {"matcher": {"id": "byName", "options": name}, "properties": props}


def qvar(name, label, query, ds=RAW, all_value=None):
    v = {"type": "query", "name": name, "label": label, "datasource": ds, "definition": query,
         "query": {"qryType": 1, "query": query, "refId": "PrometheusVariableQueryEditor-VariableQuery"},
         "refresh": 2, "sort": 1, "multi": True, "includeAll": True,
         "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
         "options": [], "regex": "", "hide": 0}
    if all_value:
        v["allValue"] = all_value
    return v


def textvar(name, label, value, desc=""):
    return {"type": "textbox", "name": name, "label": label, "query": value, "description": desc, "hide": 0,
            "current": {"text": value, "value": value}, "options": [{"selected": True, "text": value, "value": value}]}


def dashboard(uid, title, desc, lay, variables, time_from="now-24h", timezone="browser", refresh="1m"):
    lay.full()
    return {"uid": uid, "title": title, "description": desc, "tags": TAGS, "editable": True,
            "schemaVersion": 39, "version": 1, "graphTooltip": 1, "timezone": timezone,
            "time": {"from": time_from, "to": "now"}, "refresh": refresh,
            "annotations": {"list": []}, "links": LINKS,
            "timepicker": {"refresh_intervals": ["1m", "5m", "15m", "1h"]},
            "templating": {"list": variables}, "panels": lay.panels}


def or_zero(expr, base):
    """0 instead of no data only when `base` has data, so missing data never shows as zero."""
    return f"({expr}) or 0 * {base}"


GREEN_RED = [{"color": "green", "value": None}, {"color": "red", "value": 1}]
GREEN_ORANGE = [{"color": "green", "value": None}, {"color": "orange", "value": 1}]


def capacity_level(name):
    """The alert threshold recorded in rules/capacity.rules.yaml, so panels and alerts share one number."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rules", "capacity.rules.yaml")
    m = re.search(rf"record: {re.escape(name)}\n\s+expr: \|\n\s+vector\(([0-9.]+)\)", open(path).read())
    assert m, f"{name} not found in rules/capacity.rules.yaml"
    return float(m.group(1))


# one palette for meaning: green = fine, orange (amber) = warning, red = act; everything else is neutral text
CAP_STEPS = [{"color": "green", "value": None}, {"color": "orange", "value": capacity_level("capacity:warning:ratio")},
             {"color": "red", "value": capacity_level("capacity:critical:ratio")}]


def cap_override(name):
    """Table column as a percentage, coloured green / amber / red at the alert levels."""
    return {"matcher": {"id": "byName", "options": name}, "properties": [
        {"id": "unit", "value": "percentunit"},
        {"id": "thresholds", "value": {"mode": "absolute", "steps": CAP_STEPS}},
        {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}


TXT = [{"color": "text", "value": None}]

# ---------- shared GPU variables (filled from the data, never a model list) ----------
GPU_VARS = [
    qvar("model", "GPU model", f"label_values({M_UTIL}, modelName)"),
    qvar("node", "Node", f'label_values({M_UTIL}{{modelName=~"$model"}}, {HOST})'),
    qvar("gpu", "GPU (UUID)", f'label_values({M_UTIL}{{modelName=~"$model", {HOST}=~"$node"}}, UUID)'),
]
F = f'modelName=~"$model", {HOST}=~"$node", UUID=~"$gpu"'
GPU_KEY = f"{HOST}, modelName, UUID, pci_bus_id, gpu"
LEG = f"{{{{{HOST}}}}} GPU {{{{gpu}}}} ({{{{modelName}}}})"
DEGRADED_OVR = {"matcher": {"id": "byRegexp", "options": ".*degraded=true.*"},
                "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
                               {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]}
BUSY_DESC = ("Busy = DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO (formerly GR_ENGINE_ACTIVE), the fraction of time the "
             "graphics engine was active. GPUs without profiling fields fall back to DCGM_FI_DEV_GPU_UTIL_RATIO "
             "and are marked degraded=true (dashed orange line).")
EFF_DESC = ("Efficiency = DCGM_FI_PROF_SM_UTIL_RATIO (formerly SM_ACTIVE), exported only with the dcgm-profiling "
            "overlay. Shown for depth only: a low value on a busy GPU (for example memory-bound LLM decoding) is not waste.")
FORECAST_DESC = ("Allocated share = model:gpu_allocated:ratio (allocated GPUs / GPUs reporting DCGM, per model). "
                 "Projection = predict_linear over the selected range, 30 days ahead: a straight line through the "
                 "range, so choose a range whose trend you trust (Prometheus A keeps 30 days). Shown between 0% and "
                 "200%, and only for models that report now. Filtered by GPU "
                 "model only. A view, not an alert: nothing fires on the projection.")
OFF_BY_DEFAULT = "n/a = the counter is not exported (it is commented out in the default dcgm-exporter counters)."
LIMIT_OVR = [unit_override("Memory total", "bytes"), unit_override("Power limit", "watt"),
             unit_override("Slowdown temp", "celsius")]
LIMIT_NAMES = {"Value #L1": "Memory total", "Value #L2": "Power limit", "Value #L3": "Slowdown temp"}


def limit_targets(by):
    return [t(f"max by ({by}) ({M_FB_CAP}{{{F}}})", ref="L1", instant=True, fmt="table"),
            t(f"max by ({by}) ({M_POWER_LIMIT}{{{F}}})", ref="L2", instant=True, fmt="table"),
            t(f"max by ({by}) ({M_SLOWDOWN}{{{F}}})", ref="L3", instant=True, fmt="table")]


def assignment_table(title, sel, desc, noValue):
    """One row per GPU (or per pod on a shared GPU) from gpu:assignment_info, plus live busy and FB used."""
    rename = {HOST: "Node", "modelName": "GPU model", "gpu": "GPU", "UUID": "UUID", "client": "User",
              "attribution_source": "Attribution", "namespace": "Namespace", "pod": "Pod",
              "workload_type": "Workload", "model": "Model", "served_model": "Served model (vLLM)",
              "model_source": "Model source",
              "Value #B": "Busy", "Value #C": "FB used"}
    return table(title, [
        t(f"gpu:assignment_info{{{sel}}}", ref="A", instant=True, fmt="table"),
        t(f"max by (UUID) (gpu:busy:ratio{{{sel}}})", ref="B", instant=True, fmt="table"),
        t(f"max by (UUID) (gpu:fb_used:bytes{{{sel}}})", ref="C", instant=True, fmt="table"),
    ], rename, desc=desc, noValue=noValue, cell_noValue="-", widths={"UUID": 330, "pod": 280, "model_source": 260},
        overrides=[unit_override("Busy", "percentunit"), unit_override("FB used", "bytes")])


ASSIGN_DESC = ("Who holds each GPU now. User = namespace label 'client', else the openshift.io/requester annotation, "
               "else unattributed (Attribution column: label, requester, none). Model = InferenceService name, else "
               "notebook name, else '-'. Served model = vLLM model_name of the pod, '-' without vLLM metrics. Model "
               "source = KServe storageUri (pod annotation serving.kserve.io/storage-initializer-sourceuri: s3://, pvc://, "
               "oci://); empty when the model has no storageUri, e.g. a runtime that downloads the model at start-up. "
               "A GPU with no pod shows '-' for user, namespace and pod. " + BUSY_DESC)


# ---------- 1. GPU fleet ----------
NO_DCGM = "No DCGM data for this selection"


def fleet():
    L = Layout()
    gpus = f"count(group by (UUID) (gpu:busy:ratio{{{F}}}))"
    L.row("Overview")
    L.tiles(
        stat("GPUs", gpus, "GPUs reporting DCGM data (selected model, node, GPU).", "short", noValue=NO_DCGM),
        stat("GPUs allocated", or_zero(f"sum(gpu:allocated:share{{{F}}})", gpus),
             "GPU requests of running pods, joined to the GPU by UUID (a shared GPU counts once).", "none",
             noValue=NO_DCGM, spark=True),
        stat("Busy (fleet average)", f"avg(max by (UUID) (gpu:busy:ratio{{{F}}}))", BUSY_DESC, "percentunit",
             noValue=NO_DCGM, spark=True),
        stat("Idle allocated GPUs",
             or_zero(f"sum((1 - gpu:busy:ratio{{{F}}}) * ignoring (degraded, client, workload_type) "
                     f"gpu:allocated:share{{{F}}})", gpus),
             "Allocated GPUs times (1 - busy): the allocated capacity that is not busy now.", "none",
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.5}], noValue=NO_DCGM, spark=True),
        stat("Power draw", f"sum({M_POWER}{{{F}}})", "Sum of DCGM_FI_DEV_BOARD_POWER_WATTS.", "watt",
             noValue=NO_DCGM, spark=True),
        stat("GPUs with an XID", f"count({M_XID}{{{F}}} > 0)",
             "GPUs whose last reported XID code is non-zero. The DCGM XID series exists only after a first XID "
             "since driver load, so 'none reported' is the normal state. Kernel log XIDs: Serving and platform "
             "dashboard, Kernel and operator logs row.", "short", steps=GREEN_RED, noValue="none reported"))

    L.row("Trends")
    L.add(ts("Busy by GPU model", [t(f"avg by (modelName) (gpu:busy:ratio{{{F}}})", "{{modelName}}")],
             BUSY_DESC, "percentunit", minmax=(0, 1), noValue=NO_DCGM), 12, 8)
    L.add(ts("Allocated GPUs by model", [t(f"sum by (modelName) (gpu:allocated:share{{{F}}})", "{{modelName}}")],
             "GPU requests of running pods.", "none", minmax=(0, None), noValue="No GPU held by a pod"), 12, 8)

    L.row("Capacity forecast")
    share = 'model:gpu_allocated:ratio{modelName=~"$model"}'
    # A falling line goes below 0, and a removed model keeps a projection from old samples: clamp, keep current models.
    forecast = f"clamp(predict_linear({share}[$__range], 30 * 86400), 0, 2) and on (modelName) {share}"
    L.add(ts("Allocated share of GPUs by model, 30-day projection", [
        t(share, "{{modelName}}", "A"), t(forecast, "{{modelName}} in 30 days", "B")],
        FORECAST_DESC, "percentunit", minmax=(0, None), steps=CAP_STEPS, noValue=NO_DCGM,
        overrides=[{"matcher": {"id": "byRegexp", "options": ".* in 30 days"},
                    "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}}]}]), 16, 8)
    L.add(table("Capacity forecast by model", [
        t('count by (modelName) (group by (UUID, modelName) (gpu:busy:ratio{modelName=~"$model"}))', ref="A",
          instant=True, fmt="table"),
        t('sum by (modelName) (gpu:allocated:share{modelName=~"$model"})', ref="B", instant=True, fmt="table"),
        t(share, ref="C", instant=True, fmt="table"),
        t(forecast, ref="D", instant=True, fmt="table"),
    ], {"modelName": "Model", "Value #A": "GPUs", "Value #B": "Allocated", "Value #C": "Allocated now",
        "Value #D": "In 30 days"},
        desc=FORECAST_DESC, noValue=NO_DCGM,
        overrides=[unit_override("GPUs", "short"), unit_override("Allocated", "none"),
                   cap_override("Allocated now"), cap_override("In 30 days")]), 8, 8)

    L.row("Details")
    L.add(assignment_table("Who uses each GPU", F, ASSIGN_DESC, NO_DCGM), 24, 8)
    L.add(table("GPU models", [
        t(f"count by (modelName) (group by (UUID, modelName) (gpu:busy:ratio{{{F}}}))", ref="A", instant=True, fmt="table"),
        t(f"sum by (modelName) (gpu:allocated:share{{{F}}})", ref="B", instant=True, fmt="table"),
        t(f"avg by (modelName) (gpu:busy:ratio{{{F}}})", ref="C", instant=True, fmt="table"),
        t(f"avg by (modelName) (gpu:efficiency:ratio{{{F}}})", ref="D", instant=True, fmt="table"),
        t(f'count by (modelName) (gpu:busy:ratio{{{F}, degraded="true"}})', ref="E", instant=True, fmt="table"),
        t('model:gpu_allocated:ratio{modelName=~"$model"}', ref="G", instant=True, fmt="table"),
    ] + limit_targets("modelName"),
        dict({"modelName": "Model", "Value #A": "GPUs", "Value #B": "Allocated", "Value #G": "Allocated (% of GPUs)",
              "Value #C": "Busy (avg)",
              "Value #D": "Efficiency (avg)", "Value #E": "Degraded GPUs"}, **LIMIT_NAMES),
        desc="One row per GPU model found in the data. Degraded = busy falls back to GPU_UTIL. Limits = highest "
             "value reported by any GPU of the model. " + OFF_BY_DEFAULT, noValue=NO_DCGM, cell_noValue="n/a",
        overrides=LIMIT_OVR + [unit_override(n, "percentunit") for n in ("Busy (avg)", "Efficiency (avg)")]
        + [unit_override(n, "short") for n in ("GPUs", "Degraded GPUs")] + [unit_override("Allocated", "none")]
        + [cap_override("Allocated (% of GPUs)")]), 24, 6)

    L.row("Per GPU", collapsed=True)
    L.add(ts("Busy per GPU", [t(f"max by ({HOST}, UUID, gpu, degraded) (gpu:busy:ratio{{{F}}})",
                                f"{{{{{HOST}}}}} GPU {{{{gpu}}}} degraded={{{{degraded}}}}")],
             BUSY_DESC, "percentunit", minmax=(0, 1), overrides=[DEGRADED_OVR], noValue=NO_DCGM), 12, 8)
    L.add(ts("Efficiency per GPU (SM active)", [t(f"gpu:efficiency:ratio{{{F}}}", LEG)],
             EFF_DESC, "percentunit", minmax=(0, 1), noValue="No profiling data (dcgm-profiling overlay off)"), 12, 8)
    L.add(ts("Memory used per GPU", [t(f"gpu:fb_used:bytes{{{F}}} / {M_FB_CAP}{{{F}}}", LEG)],
             unit="percentunit", minmax=(0, 1), steps=CAP_STEPS, noValue=NO_DCGM), 12, 8)
    L.add(ts("Power per GPU (% of limit)", [t(f"{M_POWER}{{{F}}} / {M_POWER_LIMIT}{{{F}}}", LEG)],
             "Needs DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS. " + OFF_BY_DEFAULT,
             unit="percentunit", minmax=(0, None), noValue="Power limit counter not exported"), 12, 8)
    L.add(ts("Temperature (% of slowdown)", [t(f"gpu:temperature_to_slowdown:ratio{{{F}}}", LEG)],
             "Current temperature divided by the slowdown temperature the GPU reports (recorded series "
             "gpu:temperature_to_slowdown:ratio). Needs DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS; a GPU that leaves it "
             "blank uses current + DCGM_FI_DEV_GPU_TEMP_MARGIN_CELSIUS (thermal margin). " + OFF_BY_DEFAULT,
             unit="percentunit", minmax=(0, 1), steps=CAP_STEPS, noValue="Slowdown temperature not exported"), 12, 8)
    L.add(ts("Temperature per GPU", [t(f"{M_TEMP}{{{F}}}", LEG)], unit="celsius", noValue=NO_DCGM), 12, 8)

    # NVLink5 counters of the dcgm-profiling overlay; UUID!="" drops the per-link copies (gpu_uuid, nvlink labels).
    L.row("NVLink", collapsed=True)
    nvl = f'{F}, UUID!=""'
    no_nvl = "No NVLink on these GPUs (PCIe cards), or the overlay's NVLink fields are off"
    nvl_desc = ("Per-GPU sum over all NVLink links (DCGM_FI_DEV_NVLINK_{}_BYTES_TOTAL, NVLink5 only, from the "
                "dcgm-profiling overlay). PCIe GPUs have no NVLink and show no series. Not checked on hardware.")
    for title, field in (("NVLink TX per GPU", "TX"), ("NVLink RX per GPU", "RX")):
        L.add(ts(title, [t(f"rate(DCGM_FI_DEV_NVLINK_{field}_BYTES_TOTAL{{{nvl}}}[$__rate_interval])", LEG)],
                 nvl_desc.format(field), "Bps", minmax=(0, None), noValue=no_nvl), 8, 8)
    errs = (("CRC_ERROR", "CRC errors"), ("REPLAY", "replays"), ("RECOVERY", "recovery errors"),
            ("RECOVERY_SUCCESSFUL", "successful recoveries"), ("RECOVERY_FAILED", "failed recoveries"))
    L.add(ts("NVLink errors per GPU",
             [t(f"rate(DCGM_FI_DEV_NVLINK_{f}_TOTAL{{{nvl}}}[$__rate_interval])", f"{LEG} {name}", chr(65 + i))
              for i, (f, name) in enumerate(errs)],
             "Errors per second per GPU: data-link CRC errors, replays and recoveries (Hopper fields) and NVLink5 "
             "successful and failed recoveries (Blackwell). 0 is healthy. Alerts: GpuNvlinkErrors (steady rate), "
             "GpuNvlinkRecoveryFailed (a link did not come back). Not checked on hardware.",
             "short", minmax=(0, None), noValue=no_nvl, decimals=2), 8, 8)

    L.row("Inventory", collapsed=True)
    gpu_nodes = 'kube_node_labels{label_nvidia_com_gpu_count!=""}'
    dcgm_nodes = f'label_replace(group by (UUID, {HOST}) (gpu:busy:ratio), "node", "$1", "{HOST}", "(.*)")'
    missing = f"{gpu_nodes} unless on (node) {dcgm_nodes}"
    no_gpu_nodes = "No GPU nodes labelled (kube-state-metrics)"
    L.tiles(
        stat("GPU nodes (count)", f"count({gpu_nodes})", "Nodes labelled with GPUs by GPU feature discovery (all nodes, "
             "not filtered by the variables).", "short", noValue=no_gpu_nodes),
        stat("GPUs (node capacity)", 'sum(kube_node_status_capacity{resource="nvidia_com_gpu"})', unit="short",
             noValue=no_gpu_nodes),
        stat("GPU nodes without DCGM data", or_zero(f"count({missing})", f"count({gpu_nodes})"),
             "Nodes labelled with GPUs that have no DCGM series.", "short", steps=GREEN_RED, noValue=no_gpu_nodes))
    L.add(table("GPU nodes", [
        t(f"max by (node, label_nvidia_com_gpu_product, label_nvidia_com_gpu_count, label_nvidia_com_gpu_memory, "
          f"label_node_kubernetes_io_instance_type) ({gpu_nodes})", ref="A", instant=True, fmt="table"),
        t(f"count by (node) ({dcgm_nodes})", ref="B", instant=True, fmt="table"),
        t('sum by (node) (kube_node_status_allocatable{resource="nvidia_com_gpu"})', ref="C", instant=True, fmt="table"),
        t('max by (node) (kube_node_status_capacity{resource="cpu"})', ref="D", instant=True, fmt="table"),
        t('max by (node) (kube_node_status_capacity{resource="memory"})', ref="E", instant=True, fmt="table"),
    ], {"node": "Node", "label_node_kubernetes_io_instance_type": "Instance type",
        "label_nvidia_com_gpu_product": "GPU model (node label)", "label_nvidia_com_gpu_count": "GPU count",
        "label_nvidia_com_gpu_memory": "GPU memory (MiB)", "Value #B": "GPUs reporting DCGM",
        "Value #C": "GPUs allocatable", "Value #D": "CPU cores", "Value #E": "Memory"},
        desc="Every node labelled by GPU feature discovery. 'NO DCGM DATA' = GPUs present but no DCGM series.",
        noValue=no_gpu_nodes,
        overrides=[unit_override("Memory", "bytes"), unit_override("GPUs allocatable", "short"),
                   unit_override("CPU cores", "short"),
                   {"matcher": {"id": "byName", "options": "GPUs reporting DCGM"},
                    # red only on the empty cell; a count shows in the normal text colour
                    "properties": [{"id": "noValue", "value": "NO DCGM DATA"},
                                   {"id": "mappings", "value": [{"type": "special", "options": {
                                       "match": "null", "result": {"text": "NO DCGM DATA", "color": "red"}}}]},
                                   {"id": "thresholds", "value": {"mode": "absolute", "steps": TXT}},
                                   {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}]), 24, 8)
    L.add(table("GPU limits", limit_targets(GPU_KEY),
                dict({HOST: "Node", "modelName": "Model", "gpu": "GPU", "UUID": "UUID", "pci_bus_id": "PCI bus"},
                     **LIMIT_NAMES),
                desc="Limits come from each GPU's own DCGM fields. " + OFF_BY_DEFAULT, noValue=NO_DCGM,
                cell_noValue="n/a", overrides=LIMIT_OVR, widths={"UUID": 330}), 24, 8)
    return dashboard("gpu-fleet", "GPU fleet",
                     "Fleet, per-model and per-GPU state, who holds each GPU, and the node inventory. Models, nodes "
                     "and GPUs come from the data.", L, GPU_VARS)


# ---------- 2. GPU clients: finalized (_v1, prometheus-agg) and live attribution ----------
# Track A writes one sample per hour at HH:00:SS (SS < 60s) holding the hour that just
# ended. At an hour-aligned time T, last_over_time(x[1h] offset -59m) reads (T-1m, T+59m],
# i.e. exactly the sample stamped T:00:SS = the hour [T-1h, T). A plain lookup at T would
# miss it (the sample is newer than T and the previous one is ~1h old, past the 5m lookback).
def hour(sel):
    return f"last_over_time({sel}[1h] offset -59m)"


COMPLETE_H = f"min({hour(COMPLETE)})"
COMPLETE_CLIENT = COMPLETE + '{client=~"$client"}'
COVERAGE_H = f"min({hour(COVERAGE)})"
HEARTBEAT_H = f"max({hour(HEARTBEAT)})"
COVERAGE_CLIENT = COVERAGE + '{client=~"$client"}'
COVERAGE_DESC = ("Share of each hour in which Prometheus A collected GPU data. A client's hour is complete at 59/60 or more "
                 "and only if all its requested GPUs were counted in at least 59 minutes (one node's exporter down "
                 "makes the hour incomplete for the clients on that node).")


def fin(m, sel='client=~"$client"', v=1):
    """value of the hour ending at T, complete hours only (incomplete hours become gaps).
    v=2: the per GPU model series, each kept only where its own client and model hour is complete."""
    name = m if m in ("efficiency", "busy_hours_degraded") else m + "_hours"
    on = "client" if v == 1 else "client, modelName"
    return f"({hour(f'client:gpu_{name}_v{v}:1h{{{sel}}}')} and on({on}) ({hour(f'client:gpu_hour_complete_v{v}:1h')} == 1))"


def total(m, sel='client=~"$client"', by="client", v=1):
    agg = f"sum by ({by})" if by else "sum"
    return f"{agg} (sum_over_time({fin(m, sel, v)}[$__range:1h]))"


def daily(m):
    return f"sum by (client) (sum_over_time({fin(m)}[1d:1h] offset $tz))"


def missing_hours(rng):
    """hours in the range, counted from the first heartbeat Prometheus B holds (so hours before the install are not
    missing), minus hours whose heartbeat shows complete collection (same 59/60 rule as client:gpu_hour_complete_v1:1h):
    an hour with no heartbeat at all counts as missing, an idle hour does not. With no heartbeat in B at all, every
    hour of the range counts; the `or vector(0)` makes "no complete hour" count every hour as missing."""
    wall = f"count_over_time(vector(1)[{rng}:1h])"
    # 180d = Prometheus B retention: nothing older can exist.
    since_first = f"(floor((time() - min_over_time(timestamp({HEARTBEAT_H})[180d:1h])) / 3600) + 1)"
    return (f"(({since_first} < {wall}) or {wall}) - "
            f"(count_over_time(({HEARTBEAT_H} >= 59 / 60)[{rng}:1h]) or vector(0))")


GPUH = "suffix: GPU-h"
UNATT = 'client="unattributed"'
NO_FIN = "No finalized hours in this range yet"
MISSING_DESC = ("Hours in the range (from the first recorded hour on) in which collection was incomplete: Prometheus A was unavailable for more "
                "than a minute of the hour, or the hourly heartbeat was not written at all. An hour with no GPU "
                "allocated is not missing. Missing hours are excluded from every total and shown as gaps, never as zero.")
HOURLY_DESC = "Finalized hourly values, each plotted at the end of its UTC hour. Gaps = missing or incomplete hours."
DAILY_DESC = ("One bar per day, summed from complete UTC hours. The day boundary follows the 'Day boundary' "
              "variable; the bar's date (dashboard shown in UTC) is the local date in that zone. Fixed offsets, no DST.")
DEGRADED_LIVE_OVR = {"matcher": {"id": "byRegexp", "options": ".*DEGRADED.*"},
                     "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
                                    {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]}
HOURLY = {"interval": "1h", "maxDataPoints": 5000}
TZ = [("UTC-8", -8), ("UTC-7", -7), ("UTC-6", -6), ("UTC-5", -5), ("UTC-4", -4), ("UTC-3", -3), ("UTC", 0),
      ("UTC+1", 1), ("UTC+2", 2), ("UTC+3", 3), ("UTC+4", 4), ("UTC+5", 5), ("UTC+7", 7), ("UTC+8", 8),
      ("UTC+9", 9), ("UTC+10", 10)]


def tz_var():
    # bar at UTC midnight of date D must cover local day D: the 1d window must end at the
    # local midnight after D, i.e. offset = -(24 - tz) hours.
    opts = [(name, f"-{24 - h}h") for name, h in TZ]
    return {"type": "custom", "name": "tz", "label": "Day boundary (time zone)",
            "description": "Shifts daily totals so a day runs from local midnight to local midnight.",
            "query": ", ".join(f"{n} : {v}" for n, v in opts), "multi": False, "includeAll": False, "hide": 0,
            "current": {"selected": True, "text": "UTC", "value": "-24h"},
            "options": [{"selected": n == "UTC", "text": n, "value": v} for n, v in opts]}


def fixed(name, color, regex=False):
    return {"matcher": {"id": "byRegexp" if regex else "byName", "options": name},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}]}


def clients():
    L = Layout()
    unatt = total("allocated", UNATT, by=None)
    all_alloc = total("allocated", "", by=None)
    unatt_or_zero = or_zero(unatt, all_alloc)
    no_alloc = "No GPU held by these clients right now"
    no_kueue = "Kueue not installed, or no quota for these clients"

    L.row("Overview")
    L.tiles(
        stat("Allocated GPU-hours", all_alloc, "", GPUH, AGG, noValue=NO_FIN),
        stat("Busy share of allocated", f'{total("busy", "", by=None)} / {all_alloc}', BUSY_DESC,
             "percentunit", AGG, noValue=NO_FIN),
        stat("Idle GPU-hours", total("idle", "", by=None), "Allocated minus busy.", GPUH, AGG, noValue=NO_FIN),
        stat("Unattributed share", f"{unatt_or_zero} / {all_alloc}",
             "Share of all allocated GPU-hours in the range (all clients) that has no client.", "percentunit", AGG,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.05}], noValue=NO_FIN),
        stat("Hours without complete data", missing_hours("$__range"), MISSING_DESC, "short", AGG, steps=GREEN_RED,
             noValue="No data from Prometheus B"),
        # one finalized sample per hour: look back a day so a stopped series turns orange, then red.
        stat("Age of newest finalized hour", f"time() - max(max_over_time(timestamp({HEARTBEAT})[1d:1m]))",
             "Normally under 1h. Grows past 2 hours when recording or remote write stops.", "s", AGG,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 7200}, {"color": "red", "value": 10800}],
             noValue="No hour finalized in 24h", decimals=0))

    L.row("Trends")
    L.add(ts("Busy and idle GPU-hours per hour", [
        t(f"sum({fin('busy', '')})", "busy", "A", AGG, interval="1h"),
        t(f"sum({fin('idle', '')})", "idle", "B", AGG, interval="1h")], HOURLY_DESC, GPUH, AGG,
        overrides=[fixed("busy", "green"), fixed("idle", "orange")], noValue=NO_FIN, **HOURLY), 12, 8)
    L.add(panel("bargauge", "Top 10 idle clients",
                [t(f'topk(10, {total("idle", "")})', "{{client}}", ds=AGG, instant=True)],
                "Includes client 'unattributed'.", GPUH, AGG, {"color": BY_NAME},
                # a ranking, not a share of a limit: no unfilled track
                options={"orientation": "horizontal", "displayMode": "basic", "showUnfilled": False,
                         "valueMode": "text", "namePlacement": "left",
                         "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
                noValue=NO_FIN), 12, 8)

    L.row("Details")
    L.add(table("Per client totals", [
        t(total("allocated"), ref="A", ds=AGG, instant=True, fmt="table"),
        t(total("busy"), ref="B", ds=AGG, instant=True, fmt="table"),
        t(total("busy_hours_degraded"), ref="G", ds=AGG, instant=True, fmt="table"),
        t(total("idle"), ref="C", ds=AGG, instant=True, fmt="table"),
        t(f'{total("busy")} / {total("allocated")}', ref="D", ds=AGG, instant=True, fmt="table"),
        t(f'{total("efficiency_weighted")} / {total("efficiency_allocated")}', ref="E", ds=AGG, instant=True, fmt="table"),
        t(f"sum by (client) (count_over_time(({hour(COMPLETE_CLIENT)} == 0)[$__range:1h]))",
          ref="F", ds=AGG, instant=True, fmt="table"),
        t(f"avg by (client) (avg_over_time({hour(COVERAGE_CLIENT)}[$__range:1h]))", ref="H", ds=AGG, instant=True, fmt="table"),
    ], {"client": "Client", "Value #A": "Allocated", "Value #B": "Busy", "Value #G": "Busy, DEGRADED part (GPU_UTIL)",
        "Value #C": "Idle", "Value #D": "Busy share", "Value #E": "Efficiency (SM active)",
        "Value #F": "Hours marked incomplete (excluded)", "Value #H": "Coverage (avg)"},
        desc="Busy = GR_ENGINE_UTIL_RATIO; idle = allocated minus busy. " + EFF_DESC +
             " Client 'unattributed' = no label and no requester.",
        ds=AGG, noValue=NO_FIN, cell_noValue="0", widths={"Value #G": 240, "Value #F": 260},
        overrides=[unit_override(n, GPUH) for n in ("Allocated", "Busy", "Idle", "Busy, DEGRADED part (GPU_UTIL)")] +
                  [unit_override(n, "percentunit") for n in ("Busy share", "Efficiency (SM active)", "Coverage (avg)")] +
                  [unit_override("Hours marked incomplete (excluded)", "short")] +
                  [{"matcher": {"id": "byName", "options": "Busy, DEGRADED part (GPU_UTIL)"},
                    "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                   {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]}]), 24, 8)
    by_model = "client, modelName"
    L.add(table("Per client and GPU model totals", [
        t(total("allocated", by=by_model, v=2), ref="A", ds=AGG, instant=True, fmt="table"),
        t(total("busy", by=by_model, v=2), ref="B", ds=AGG, instant=True, fmt="table"),
        t(total("idle", by=by_model, v=2), ref="C", ds=AGG, instant=True, fmt="table"),
        t(f'{total("busy", by=by_model, v=2)} / {total("allocated", by=by_model, v=2)}', ref="D", ds=AGG, instant=True,
          fmt="table"),
        t(f"sum by ({by_model}) (count_over_time(({hour('client:gpu_hour_complete_v2:1h' + CLIENT_SEL)} == 0)[$__range:1h]))",
          ref="F", ds=AGG, instant=True, fmt="table"),
    ], {"client": "Client", "modelName": "GPU model", "Value #A": "Allocated", "Value #B": "Busy", "Value #C": "Idle",
        "Value #D": "Busy share", "Value #F": "Hours marked incomplete (excluded)"},
        desc="Read from the client:*_v2:1h series, which carry the GPU model (modelName). They start on the day _v2 "
             "was deployed: hours before that exist only in Per client totals (_v1), so a range that starts earlier "
             "shows less here. A client and model hour is complete on its own (59/60 rule per model).",
        ds=AGG, noValue="No per-model hours in this range (the _v2 series start on their deploy date)", cell_noValue="0",
        widths={"Value #F": 260},
        overrides=[unit_override(n, GPUH) for n in ("Allocated", "Busy", "Idle")] +
                  [unit_override("Busy share", "percentunit"), unit_override("Hours marked incomplete (excluded)", "short")]),
        24, 8)

    L.row("Live allocation", collapsed=True)
    L.add(ts("Allocated GPUs now per client", [t('sum by (client) (client:gpu_allocated:count{client=~"$client"})', "{{client}}")],
             "GPU requests of running pods (a shared GPU counts once, split between its pods).", "none",
             noValue=no_alloc), 12, 8)
    L.add(ts("Busy GPUs now per client", [
        t('sum by (client) (client:gpu_busy:sum{client=~"$client"})', "{{client}}", "A"),
        t('sum by (client) (client:gpu_busy_degraded:sum{client=~"$client"})', "{{client}} DEGRADED (from GPU_UTIL)", "B")],
        "Busy ratio summed over each client's allocated GPUs (busy-GPU equivalents). " + BUSY_DESC +
        " The DEGRADED series is the part of the total that comes from the fallback.", "none",
        overrides=[DEGRADED_LIVE_OVR], noValue=no_alloc), 12, 8)
    L.add(assignment_table("GPUs held by these clients", 'client=~"$client"',
                           ASSIGN_DESC + " Only GPUs held by the selected clients.", no_alloc), 24, 8)

    L.row("Attribution", collapsed=True)
    L.tiles(
        stat("Unattributed GPUs allocated now",
             or_zero(f"sum(client:gpu_allocated:count{{{UNATT}}})", "count(gpu:busy:ratio)"),
             "Always shown, whatever the client filter. 0 only while GPU metrics arrive.", "none",
             steps=GREEN_ORANGE, noValue="No GPU metrics (DCGM)"),
        stat("Unattributed GPU-hours", unatt_or_zero,
             "Allocated GPU-hours of namespaces with no client label and no requester.", GPUH, AGG,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.01}], noValue=NO_FIN))
    pie = {"pieType": "donut", "legend": {"displayMode": "table", "placement": "right", "values": ["value", "percent"]},
           "tooltip": {"mode": "multi", "sort": "desc"},
           "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}
    L.add(panel("piechart", "Namespaces by attribution source",
                [t("count by (attribution_source) (namespace:client:info)", "{{attribution_source}}", instant=True)],
                "label = namespace label 'client'; requester = openshift.io/requester annotation; none = unattributed.",
                "short", defaults={"color": BY_NAME}, overrides=[fixed("none", "orange")], options=pie,
                noValue="No namespaces found"), 12, 8)
    L.add(panel("piechart", "Allocated GPUs by workload type",
                [t('sum by (workload_type) (client:gpu_allocated:count{client=~"$client"})', "{{workload_type}}", instant=True)],
                unit="none", defaults={"color": BY_NAME}, options=pie, noValue=no_alloc), 12, 8)

    L.row("Quota vs use (Kueue)", collapsed=True)
    csel = '{client=~"$client"}'
    L.add(stat("Quota held but not busy", f"sum(client:kueue_gpu_reserved_not_busy:sum{csel})",
               "Reserved GPUs minus busy GPU equivalents of Kueue-managed pods, summed over the selected clients.", "none",
               steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.5}], noValue=no_kueue), 6, 8)
    L.add(ts("Quota, reserved and busy GPUs", [
        t(f"sum by (client, flavor) (client:kueue_gpu_quota:sum{csel})", "{{client}} {{flavor}} quota", "A"),
        t(f"sum by (client, flavor) (client:kueue_gpu_reserved:sum{csel})", "{{client}} {{flavor}} reserved", "B"),
        t(f"sum by (client) (client:gpu_busy:sum{csel})", "{{client}} busy", "C")], unit="none",
        noValue=no_kueue), 18, 8)
    L.add(ts("Pending Kueue workloads", [
        t(f"sum by (client, status) (client:kueue_pending_workloads:sum{csel})", "{{client}} {{status}}")],
        "active = waiting their turn; inadmissible = cannot be admitted as things stand (for example quota "
        "used up or no matching flavor).", "short", noValue="Nothing pending (or Kueue not installed)"), 12, 8)
    quota_h = f"({hour('client:gpu_quota_hours_v1:1h' + CLIENT_SEL)} and on () ({HEARTBEAT_H} >= 59 / 60))"
    L.add(ts("Quota vs allocated GPU-hours per hour", [
        t(f"sum by (client, flavor) {quota_h}", "{{client}} {{flavor}} quota", "A", AGG, interval="1h"),
        t(f"sum by (client) {fin('allocated')}", "{{client}} allocated", "B", AGG, interval="1h")],
        HOURLY_DESC, GPUH, AGG, noValue=no_kueue, **HOURLY), 12, 8)
    L.add(table("Quota and use per client", [
        t(f"sum by (client) (client:kueue_gpu_quota:sum{csel})", ref="A", instant=True, fmt="table"),
        t(f"sum by (client) (client:kueue_gpu_reserved:sum{csel})", ref="B", instant=True, fmt="table"),
        t(f"sum by (client) (client:kueue_gpu_admitted:sum{csel})", ref="C", instant=True, fmt="table"),
        t(f"sum by (client) (client:gpu_allocated:count{csel})", ref="D", instant=True, fmt="table"),
        t(f"sum by (client) (client:gpu_busy:sum{csel})", ref="E", instant=True, fmt="table"),
        t(f"sum by (client) (client:kueue_pending_workloads:sum{csel})", ref="F", instant=True, fmt="table"),
        t(f"sum by (client) (client:kueue_gpu_reserved:sum{csel}) / sum by (client) (client:kueue_gpu_quota:sum{csel} > 0)",
          ref="G", instant=True, fmt="table"),
    ], {"client": "Client", "Value #A": "Quota", "Value #B": "Reserved", "Value #G": "Reserved (% of quota)",
        "Value #C": "Admitted (Kueue)",
        "Value #D": "Allocated (all pods)", "Value #E": "Busy", "Value #F": "Pending workloads"},
        desc="Kueue numbers come from the client's ClusterQueue (mapped through its LocalQueue namespaces; "
             "'shared' = a ClusterQueue used by several clients). Allocated and busy count every GPU pod, also "
             "pods outside Kueue. Quota, reserved and admitted are summed over flavors here, to compare with "
             "allocated (which has no flavor); see the panel above for each flavor.",
        noValue="No quota and no GPU pods for these clients", cell_noValue="-",
        overrides=[unit_override(n, "none") for n in ("Quota", "Reserved", "Admitted (Kueue)", "Allocated (all pods)", "Busy")]
        + [unit_override("Pending workloads", "short"), cap_override("Reserved (% of quota)")]), 24, 6)

    L.row("Tokens", collapsed=True)
    no_tokens = "No vLLM token traffic for these clients"
    tok_h = f"({hour(TOKENS + CLIENT_SEL)} and on () ({HEARTBEAT_H} >= 59 / 60))"
    L.add(ts("Tokens per second by client", [
        t('sum by (client, model_name, type) (client:vllm_tokens:rate5m{client=~"$client"})',
          "{{client}} {{model_name}} {{type}}")],
        "vLLM prompt and generation tokens per second, attributed by the namespace of the vLLM pod (live, prometheus-raw).",
        "short", decimals=1, noValue=no_tokens), 12, 8)
    L.add(ts("Tokens per hour", [t(f"sum by (client, model_name, type) {tok_h}",
                                    "{{client}} {{model_name}} {{type}}", ds=AGG, interval="1h")],
             "Tokens in each UTC hour from client:vllm_tokens_v1:1h, only hours with complete collection "
             "(heartbeat 59/60). " + HOURLY_DESC, "short", AGG, bars=True, decimals=1, noValue=no_tokens, **HOURLY), 12, 8)
    L.add(table("Tokens in range per client and model", [
        t(f"sum by (client, model_name, type) (sum_over_time({tok_h}[$__range:1h]))", ref="A", ds=AGG, instant=True,
          fmt="table")], {"client": "Client", "model_name": "Model", "type": "Type", "Value": "Tokens"},
        desc="Complete UTC hours only.", ds=AGG, merge=False, overrides=[unit_override("Tokens", "short")],
        noValue=no_tokens), 24, 6)

    L.row("Daily totals (day boundary = $tz)", collapsed=True)
    daily_kw = {"interval": "1d", "maxDataPoints": 400}
    L.add(ts("Allocated vs busy GPU-hours per day", [
        t(daily("allocated"), "{{client}} allocated", "A", AGG, interval="1d"),
        t(daily("busy"), "{{client}} busy", "B", AGG, interval="1d"),
        t(daily("busy_hours_degraded"), "{{client}} busy DEGRADED (GPU_UTIL)", "C", AGG, interval="1d")],
        DAILY_DESC + " DEGRADED = the part of busy hours that rests on the GPU_UTIL fallback.", GPUH, AGG, bars=True,
        overrides=[DEGRADED_LIVE_OVR], noValue=NO_FIN, **daily_kw), 24, 8)
    L.add(ts("Idle GPU-hours per day", [t(daily("idle"), "{{client}}", ds=AGG, interval="1d")],
             "Idle = allocated minus busy. " + DAILY_DESC, GPUH, AGG, bars=True, noValue=NO_FIN, **daily_kw), 12, 8)
    L.add(ts("Busy share of allocated per day", [t(f'{daily("busy")} / {daily("allocated")}', "{{client}}", ds=AGG, interval="1d")],
             DAILY_DESC, "percentunit", AGG, minmax=(0, 1), noValue=NO_FIN, **daily_kw), 12, 8)

    L.row("Hourly (UTC)", collapsed=True)
    L.add(ts("Allocated and busy GPU-hours per hour", [
        t(f"sum by (client) {fin('allocated')}", "{{client}} allocated", "A", AGG, interval="1h"),
        t(f"sum by (client) {fin('busy')}", "{{client}} busy", "B", AGG, interval="1h"),
        t(f"sum by (client) {fin('busy_hours_degraded')}", "{{client}} busy DEGRADED (GPU_UTIL)", "C", AGG, interval="1h")],
        HOURLY_DESC, GPUH, AGG, overrides=[DEGRADED_LIVE_OVR], noValue=NO_FIN, **HOURLY), 12, 8)
    L.add(ts("Efficiency per hour (SM active)",
             [t(f"sum by (client) {fin('efficiency_weighted')} / sum by (client) {fin('efficiency_allocated')}",
                "{{client}}", ds=AGG, interval="1h")],
             EFF_DESC + " " + HOURLY_DESC, "percentunit", AGG, minmax=(0, 1),
             noValue="No profiling data (dcgm-profiling overlay off)", **HOURLY), 12, 8)

    L.row("Data quality", collapsed=True)
    L.add(stat("Collection coverage (avg)", f"avg_over_time({COVERAGE_H}[$__range:1h])",
               COVERAGE_DESC + " Hours with no sample are not in this average; see 'Hours without complete data'.",
               "percentunit", AGG,
               steps=[{"color": "red", "value": None}, {"color": "orange", "value": 0.95}, {"color": "green", "value": 59 / 60}],
               noValue=NO_FIN), 6, 8)
    L.add(ts("Collection coverage per hour", [t(COVERAGE_H, "coverage", ds=AGG, interval="1h")],
             COVERAGE_DESC + " " + HOURLY_DESC, "percentunit", AGG, minmax=(0, 1), show_legend=False,
             noValue=NO_FIN, **HOURLY), 18, 8)
    L.add(panel("state-timeline", "Hour completeness", [t(COMPLETE_H, "finalized hour", ds=AGG, interval="1h")],
                MISSING_DESC + " Empty = no finalized value written for that hour.", None, AGG,
                {"mappings": [{"type": "value", "options": {"0": {"text": "INCOMPLETE", "color": "red"},
                                                            "1": {"text": "complete", "color": "green"}}}],
                 "color": {"mode": "thresholds"},
                 "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}]}},
                options={"showValue": "never", "mergeValues": True, "legend": {"showLegend": False},
                         "tooltip": {"mode": "multi", "sort": "desc"}},
                noValue=NO_FIN, decimals=0, **HOURLY), 24, 4)

    variables = [qvar("client", "Client", "label_values(client:gpu_allocated_hours_v1:1h, client)", ds=AGG, all_value=".*"), tz_var()]
    return dashboard("gpu-clients", "GPU clients",
                     "Per client busy vs allocated GPU-hours, idle hours, trend and attribution. History from finalized "
                     "_v1 series (prometheus-agg, 180 days); live from prometheus-raw.",
                     L, variables, time_from="now-30d", timezone="utc", refresh="5m")


# ---------- 3. Serving and platform ----------
# vLLM names checked on a live vLLM v0.35.0 pod (aid-demo, 2026-12-14) and in fixtures/vllm.prom.
VSEL = 'namespace=~"$serving_ns", model_name=~"$vllm_model", pod=~"$vllm_pod"'
# llm-d scheduler (EPP) names checked on OpenShift AI 3.5.6 (llm-d-router v0.10.0, aid-llmd, 2026-12-14) and in
# fixtures/llm-d.prom. The llm-d vLLM engine is in the vLLM panels above (same vllm: names, llm-d scrape job).
LSEL = 'namespace=~"$llmd_ns"'
OPS_NS = "$gpu_operator_ns|$nfd_ns|$rhoai_operator_ns|$rhoai_apps_ns|${llmd_ns:pipe}"
COMPONENTS = [("GPU Operator", "$gpu_operator_ns", "gpu-operator-.*"),
              ("NVIDIA driver", "$gpu_operator_ns", "nvidia-driver-daemonset-.*"),
              ("Device plugin", "$gpu_operator_ns", "nvidia-device-plugin-daemonset-.*"),
              ("DCGM exporter", "$gpu_operator_ns", "nvidia-dcgm-exporter-.*"),
              ("Operator validator", "$gpu_operator_ns", "nvidia-operator-validator-.*"),
              ("Node Feature Discovery", "$nfd_ns", ".*"),
              ("OpenShift AI operator", "$rhoai_operator_ns", ".*"),
              ("KServe controller", "$rhoai_apps_ns", "kserve-controller-manager-.*"),
              ("llm-d scheduler", "${llmd_ns:pipe}", "$llmd_pod_regex")]
# Loki: label names and tenants are variables; node journal lines have an empty namespace label.
NODE_LOGS = '{${log_type_label}="${infra_log_type}", ${ns_label}="", ${host_label}=~`${node:regex}`}'
# Namespace names only, no wildcards: the LokiStack gateway answers 400 to a wildcard namespace matcher in the
# application tenant for a non-admin token.
OPS_SEL = ('${ns_label}!="", '
           '${ns_label}=~`${gpu_operator_ns}|${nfd_ns}|${rhoai_operator_ns}|${rhoai_apps_ns}|${serving_ns:pipe}|${llmd_ns:pipe}`')
OPS_LOGS = {"app": '{${log_type_label}="${app_log_type}", ' + OPS_SEL + "}",
            "infra": '{${log_type_label}="${infra_log_type}", ' + OPS_SEL + "}"}
SEVERITY = " |~ `(?i)(${severity:pipe})`"
# \bXid\b: case-insensitive "Xid" alone matched "sandboxID" in every CRI-O journal line on the sandbox.
KERNEL_TYPES = [("NVRM", "NVRM"), ("Xid", r"\bXid\b"), ("fallen off the bus", "fallen off the bus"),
                ("ECC / uncorrectable", r"\bECC\b|uncorrectable"),
                ("PCIe / AER", "AER:|PCIe Bus Error|pcieport.*error"),
                ("thermal / power throttling", "clock throttled|temperature above threshold|thermal event|power limit notification"),
                ("out of memory", "out of memory|oom-kill|invoked oom-killer"),
                ("disk / filesystem", r"I/O error|EXT4-fs error|XFS \(.*\):.*(error|corrupt)|blk_update_request")]
KERNEL_RE = "|".join(p for _, p in KERNEL_TYPES)
XID = {13: "Graphics engine exception", 31: "GPU memory page fault", 32: "Invalid or corrupted push buffer stream",
       43: "GPU stopped processing (often an application fault)", 45: "Preemptive cleanup after earlier errors",
       48: "Double-bit ECC error", 61: "Internal micro-controller breakpoint or warning",
       62: "Internal micro-controller halt", 63: "ECC page retirement or row remapping event",
       64: "ECC page retirement or row remapping failure", 74: "NVLink error", 79: "GPU has fallen off the bus",
       92: "High single-bit ECC error rate", 94: "Contained ECC error", 95: "Uncontained ECC error",
       108: "Ignored by NVIDIA (not fatal)", 109: "Context switch timeout (read with 154)",
       119: "GSP RPC timeout", 120: "GSP error", 137: "NVLink privilege error (illegal peer access)",
       **{c: "NVLink5 error (Blackwell, replaces 74)" for c in range(144, 151)},
       147: "Ignored by NVIDIA (not fatal)", 154: "GPU recovery action changed", 155: "Hardware or driver error (Blackwell)"}
XID_APP = {13, 31, 43, 45, 94, 109, 137}  # same split as GpuXidApplication / GpuXidHardware in rules/alerts.rules.yaml
XID_IGNORE = {108, 147}  # NVIDIA IGNORE: no alert
XID_OVR = {"matcher": {"id": "byName", "options": "xid"},
           "properties": [{"id": "mappings", "value": [{"type": "value", "options": {
               str(k): {"text": f"{k}: {v}"} for k, v in XID.items()}}]}]}
NO_LOGS = {"noValue": "NO LOGS FOUND", "mappings": [{"type": "value", "options": {"0": {"text": "NO LOGS FOUND", "color": "red"}}}]}
BARS = {"custom": {"drawStyle": "bars", "fillOpacity": 60}, "color": BY_NAME}


def quantiles(metric, by, sel, qs=(0.5, 0.95, 0.99)):
    return [t(f"histogram_quantile({q}, sum by (le, {by}) (rate({metric}_bucket{{{sel}}}[$__rate_interval])))",
              f"p{int(q * 100)} {{{{{by}}}}}", chr(65 + i)) for i, q in enumerate(qs)]


def count_lines(sel, rng, by=None, filt=""):
    agg = f"sum by ({by})" if by else "sum"
    return f"{agg} (count_over_time({sel}{filt} [{rng}]))"


def serving_platform():
    L = Layout()
    no_vllm = "No vLLM pods in the selected namespaces"
    no_llmd = "llm-d not installed (no scheduler metrics)"
    ops_ready = f'pod:status_ready:bool{{namespace=~"{OPS_NS}"}}'
    L.row("Overview")
    L.tiles(
        stat("Requests per second", f"sum(rate(vllm:request_success_total{{{VSEL}}}[$__rate_interval]))",
             "Finished vLLM requests per second, all reasons, selected namespaces, models and pods.", "reqps",
             noValue=no_vllm, spark=True),
        stat("Time to first token (p95)", "histogram_quantile(0.95, sum by (le) "
             f"(rate(vllm:time_to_first_token_seconds_bucket{{{VSEL}}}[$__rate_interval])))",
             "95th percentile over all selected vLLM pods.", "s", noValue=no_vllm, spark=True),
        stat("Waiting requests", f"sum(vllm:num_requests_waiting{{{VSEL}}})",
             "Requests queued in the selected vLLM pods.", "short", noValue=no_vllm, spark=True),
        stat("KV cache usage (fullest pod)", f"max(vllm:kv_cache_usage_perc{{{VSEL}}})",
             "Highest vllm:kv_cache_usage_perc of the selected pods.", "percentunit", steps=CAP_STEPS,
             noValue=no_vllm, spark=True),
        stat("Component pods not ready", or_zero(f"count({ops_ready} == 0)", f"count({ops_ready})"),
             "Pods of the GPU Operator, NFD, OpenShift AI and llm-d namespaces that are not ready (completed pods "
             "left out). Details: Platform health row.", "short", steps=GREEN_RED, noValue="No component pods found"),
        stat("Scrape targets down (raw)", or_zero("count(up == 0)", "count(up)"), unit="short", steps=GREEN_RED,
             noValue="Prometheus A not answering"))

    L.row("Trends")
    L.add(ts("Requests by finished reason", [
        t(f"sum by (model_name, finished_reason) (rate(vllm:request_success_total{{{VSEL}}}[$__rate_interval]))",
          "{{model_name}} {{finished_reason}}")],
        "stop = normal end. repetition = the model looped (agent loop signal); length = hit max tokens "
        "(truncation or runaway output); abort and error = failed requests.", "reqps",
        overrides=[fixed(".*(repetition|length)", "orange", regex=True), fixed(".*(abort|error)", "red", regex=True)],
        noValue=no_vllm), 12, 8)
    L.add(ts("Running vs waiting requests", [
        t(f"sum by (model_name) (vllm:num_requests_running{{{VSEL}}})", "{{model_name}} running", "A"),
        t(f"sum by (model_name) (vllm:num_requests_waiting{{{VSEL}}})", "{{model_name}} waiting", "B")],
        unit="short", noValue=no_vllm), 12, 8)
    L.add(ts("Time to first token", quantiles("vllm:time_to_first_token_seconds", "model_name", VSEL), unit="s",
             noValue=no_vllm), 8, 8)
    L.add(ts("Time between tokens", quantiles("vllm:inter_token_latency_seconds", "model_name", VSEL), unit="s",
             noValue=no_vllm), 8, 8)
    L.add(ts("End-to-end request latency", quantiles("vllm:e2e_request_latency_seconds", "model_name", VSEL), unit="s",
             noValue=no_vllm), 8, 8)
    L.add(ts("Tokens per second", [
        t(f"sum by (model_name) (rate(vllm:prompt_tokens_total{{{VSEL}}}[$__rate_interval]))", "{{model_name}} prompt", "A"),
        t(f"sum by (model_name) (rate(vllm:generation_tokens_total{{{VSEL}}}[$__rate_interval]))",
          "{{model_name}} generation", "B")], unit="short", decimals=1, noValue=no_vllm), 8, 8)
    L.add(ts("Queue length per pod", [t(f"sum by (pod) (vllm:num_requests_waiting{{{VSEL}}})", "{{pod}}")],
             unit="short", noValue=no_vllm), 8, 8)
    L.add(ts("KV cache usage per pod", [t(f"max by (pod) (vllm:kv_cache_usage_perc{{{VSEL}}})", "{{pod}}")],
             unit="percentunit", minmax=(0, 1), steps=CAP_STEPS, noValue=no_vllm), 8, 8)

    L.row("vLLM diagnostics", collapsed=True)
    L.add(ts("Queue time", quantiles("vllm:request_queue_time_seconds", "model_name", VSEL),
             "Time a request waits in the vLLM queue before scheduling. Rises before time to first token does: a "
             "saturation signal.", "s", noValue=no_vllm), 8, 8)
    L.add(ts("Preemptions per second", [
        t(f"sum by (pod) (rate(vllm:num_preemptions_total{{{VSEL}}}[$__rate_interval]))", "{{pod}}")],
        "KV cache evictions that force recompute; non-zero means KV cache pressure and tail-latency spikes.",
        "short", decimals=2, noValue=no_vllm), 8, 8)
    L.add(ts("Prefix cache hit rate", [
        t(f"sum by (model_name) (rate(vllm:prefix_cache_hits_total{{{VSEL}}}[$__rate_interval])) / "
          f"sum by (model_name) (rate(vllm:prefix_cache_queries_total{{{VSEL}}}[$__rate_interval]))", "{{model_name}}")],
        "Share of prompt tokens served from the prefix cache. No line = no prompt traffic in the interval.",
        "percentunit", minmax=(0, 1), noValue="No prompt traffic (or no vLLM pods)"), 8, 8)

    L.row("llm-d router", collapsed=True)
    epp = "From the llm-d scheduler (EPP) pods, scrape job llm-d-epp. "
    L.add(stat("Ready endpoints", f"sum(llm_d_epp_ready_endpoints{{{LSEL}}})", epp, "short", noValue=no_llmd), 6, 8)
    L.add(ts("Router request rate and errors", [
        t(f"sum by (target_model_name) (rate(llm_d_epp_request_total{{{LSEL}}}[$__rate_interval]))", "{{target_model_name}}", "A"),
        t(f"sum by (error_code) (rate(llm_d_epp_request_error_total{{{LSEL}}}[$__rate_interval]))", "error {{error_code}}", "B")],
        epp + "Errors are requests the router itself rejects (for example BadRequest); a model server error passes "
        "through and is counted by vLLM.", "reqps", overrides=[fixed("error.*", "red", regex=True)], noValue=no_llmd), 9, 8)
    L.add(ts("Router request latency",
             quantiles("llm_d_epp_request_duration_seconds", "target_model_name", LSEL), epp + "End to end.", "s",
             noValue=no_llmd), 9, 8)

    L.row("Platform health", collapsed=True)
    def ready(title, ns, pod):
        sel = f'pod:status_ready:bool{{namespace=~"{ns}", pod=~"{pod}"}}'
        return stat(title, "", "Ready pods / pods (completed pods left out).", "short", noValue="No pods found",
                    targets=[t(f"sum({sel})", "ready", "A", instant=True), t(f"count({sel})", "pods", "B", instant=True)],
                    text_mode="value_and_name")
    L.tiles(*[ready(*c) for c in COMPONENTS[:6]])
    L.tiles(*[ready(*c) for c in COMPONENTS[6:]],
            stat("Scrape targets down (agg)", or_zero("count(up == 0)", "count(up)"), unit="short", ds=AGG,
                 steps=GREEN_RED, noValue="Prometheus B not answering"),
            stat("Prometheus disk used", "", "Blocks + WAL + head chunks of each Prometheus over its PVC size "
                 "(recorded series prometheus:storage_used:ratio; prometheus-raw scrapes prometheus-agg for its numbers).",
                 "percentunit", steps=CAP_STEPS, noValue="No storage metrics",
                 targets=[t("prometheus:storage_used:ratio", "{{job}}", instant=True)], text_mode="value_and_name"),
            stat("Hours without complete data (last 24h)", missing_hours("1d"), MISSING_DESC, "short", AGG,
                 steps=GREEN_RED, noValue="No data from Prometheus B"))
    L.add(table("Targets down and pods not ready", [
        t("up == 0", ref="A", instant=True, fmt="table"),
        t(f"{ops_ready} == 0", ref="B", instant=True, fmt="table")],
        {"job": "Job", "instance": "Instance", "namespace": "Namespace", "pod": "Pod"},
        desc="Empty = all scrape targets up and all component pods ready.", merge=False,
        noValue="All targets up, all component pods ready"), 24, 7)
    L.add(table("Container restarts", [
        t(f'sum by (namespace, pod) (increase(kube_pod_container_status_restarts_total{{namespace=~"{OPS_NS}"}}[$__range])) > 0',
          ref="A", instant=True, fmt="table")], {"namespace": "Namespace", "pod": "Pod", "Value": "Restarts"},
        desc="Component pods that restarted in the time range. Empty = no restarts.", merge=False,
        overrides=[unit_override("Restarts", "short")], noValue="No restarts in this time range"), 24, 7)

    L.row("Kernel and operator logs (Loki)", collapsed=True)
    log_stat = {"thresholds": {"mode": "absolute", "steps": TXT}, "color": {"mode": "thresholds"}}
    L.tiles(
        panel("stat", "Node log lines", [lt(count_lines(NODE_LOGS, "$__range"), qtype="instant")],
              "All node log lines (journal, kernel) from the selected nodes in the time range. NO LOGS FOUND means log "
              "forwarding is missing or the label names or tenant are wrong, not that the node is healthy.", "short",
              LOKI_INFRA, dict(log_stat, **NO_LOGS), options=stat_options()),
        panel("stat", "Kernel and node error lines", [lt(
            f"{count_lines(NODE_LOGS, '$__range', filt=f' |~ `(?i)({KERNEL_RE})`')} or "
            f"({count_lines(NODE_LOGS, '$__range')} * 0)", qtype="instant")],
            "Lines matching any error pattern. 0 = logs arrive and none match. NO LOGS FOUND = nothing arrives.",
            "short", LOKI_INFRA, {"noValue": "NO LOGS FOUND", "color": {"mode": "thresholds"},
                                  "thresholds": {"mode": "absolute", "steps": GREEN_ORANGE}}, options=stat_options()),
        *[panel("stat", f"Operator log lines, {name} tenant", [lt(count_lines(OPS_LOGS[key], "$__range"), ds=ds, qtype="instant")],
                "All log lines from the operator and serving namespaces in this tenant. NO LOGS FOUND means none arrive.",
                "short", ds, dict(log_stat, **NO_LOGS), options=stat_options())
          for name, key, ds in [("application", "app", LOKI_APP), ("infrastructure", "infra", LOKI_INFRA)]])
    log_legend = legend(calcs=("sum", "max"), sort_by="Total")
    L.add(panel("timeseries", "Error lines by type",
                [lt(count_lines(NODE_LOGS, "$__interval", filt=f" |~ `(?i)({p})`"), chr(65 + i), legend=name)
                 for i, (name, p) in enumerate(KERNEL_TYPES)],
                "Case-insensitive line filters on node logs (journal, kernel). Patterns are a starting set.",
                "short", LOKI_INFRA, BARS, options=log_legend, noValue="No error lines (or no node logs)"), 12, 8)
    L.add(panel("timeseries", "Error lines by node",
                [lt(count_lines(NODE_LOGS, "$__interval", by="${host_label}", filt=f" |~ `(?i)({KERNEL_RE})`"))],
                "All error patterns together, per node.", "short", LOKI_INFRA, BARS, options=log_legend,
                noValue="No error lines (or no node logs)"), 12, 8)
    L.add(panel("timeseries", "Operator lines matching severity", [
        lt(count_lines(OPS_LOGS["app"], "$__interval", "${ns_label}, ${pod_label}", SEVERITY), "A", LOKI_APP),
        lt(count_lines(OPS_LOGS["infra"], "$__interval", "${ns_label}, ${pod_label}", SEVERITY), "B", LOKI_INFRA)],
        "Lines containing the selected severity words (severity variable), by namespace and pod.", "short", MIXED,
        BARS, options=log_legend, noValue="No matching operator lines (or no logs)"), 24, 8)
    L.add(panel("table", "Latest kernel errors", [lt(
        f"{NODE_LOGS} |~ `(?i)({KERNEL_RE})` | regexp `Xid \\(PCI:[^)]+\\): (?P<xid>\\d+)` "
        "| regexp `(?P<pci_dom>[0-9a-fA-F]{4}):(?P<pci_bus>[0-9a-fA-F]{2}):(?P<pci_dev>[0-9a-fA-F]{2})` "
        '| label_format pci_bus_id="{{if .pci_bus}}0000{{.pci_dom}}:{{upper .pci_bus}}:{{upper .pci_dev}}.0{{end}}"')],
        "Newest first: node, Xid and GPU PCI address. pci_bus_id is rebuilt from the PCI address in the line into the "
        "DCGM format (to be verified); click it to filter the GPU table to that GPU. The Xid column shows a short "
        "meaning (to be verified, not complete).",
        None, LOKI_INFRA, {}, [XID_OVR, {"matcher": {"id": "byName", "options": "pci_bus_id"}, "properties": [
            {"id": "links", "value": [{"title": "Show this GPU (to be verified)",
                                       "url": "/d/serving-platform?${__url_time_range}&${node:queryparam}&var-pci_bus_id=${__value.raw}"}]}]}],
        options={"showHeader": True, "cellHeight": "sm"}, noValue="No kernel error lines in this time range",
        transformations=[{"id": "extractFields", "options": {"source": "labels", "replace": False}},
                         {"id": "organize", "options": {"excludeByName": {
                             "labels": True, "id": True, "tsNs": True, "labelTypes": True,
                             "pci_dom": True, "pci_bus": True, "pci_dev": True}}},
                         {"id": "sortBy", "options": {"sort": [{"field": "Time", "desc": True}]}}]), 24, 8)
    L.add(panel("logs", "Operator logs", [
        lt(OPS_LOGS["app"] + SEVERITY, "A", LOKI_APP), lt(OPS_LOGS["infra"] + SEVERITY, "B", LOKI_INFRA)],
        "GPU Operator, NFD, OpenShift AI operator, KServe and serving namespaces (vLLM, llm-d scheduler), both "
        "tenants, filtered by the severity variable.", None, MIXED,
        options={"showTime": True, "sortOrder": "Descending", "wrapLogMessage": True, "enableLogDetails": True},
        noValue="No operator lines with these severity words"), 24, 10)
    L.add(panel("table", "Log lines per node", [lt(count_lines(NODE_LOGS, "$__range", by="${host_label}"), qtype="instant")],
                "A selected node that is missing here sends no node (journal) logs.", "short", LOKI_INFRA,
                transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True},
                                                                "renameByName": {"Value": "lines"}}}],
                options={"showHeader": True, "cellHeight": "sm"}, noValue="NO LOGS FOUND"), 24, 6)
    L.add(table("GPU PCI address map", [
        t(f'max by ({HOST}, gpu, UUID, modelName, pci_bus_id) ({M_UTIL}{{{HOST}=~"$node", pci_bus_id=~"(?i)$pci_bus_id"}})',
          instant=True, fmt="table")], {HOST: "Node", "gpu": "GPU", "UUID": "UUID", "modelName": "Model", "pci_bus_id": "pci_bus_id"},
        desc="GPUs on the selected nodes, from DCGM. Links a kernel error to a GPU through pci_bus_id (to be verified).",
        merge=False, noValue="No DCGM data for these nodes", widths={"UUID": 330}), 24, 7)
    L.add(panel("table", "Xid codes seen", [lt(
        f"sum by (xid) (count_over_time({NODE_LOGS} |= \"Xid\" | regexp `Xid \\(PCI:[^)]+\\): (?P<xid>\\d+)` [$__range]))",
        qtype="instant")],
        "Count per Xid code in the time range, with a short meaning (to be verified, not complete). GPU health alerts "
        "come from DCGM metrics, not from this panel.", "short", LOKI_INFRA, {}, [XID_OVR],
        options={"showHeader": True, "cellHeight": "sm"}, noValue="No Xid in node logs in this time range",
        transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True},
                                                        "renameByName": {"Value": "lines"}}}]), 24, 6)
    xid_md = ("Short meanings from the NVIDIA Xid catalog (docs.nvidia.com/deploy/xid-errors). **To be verified, not "
              "complete.** Cause as in the XID alerts: any code not listed as application or ignored counts as hardware or driver."
              "\n\n| Xid | Meaning | Cause |\n|---|---|---|\n" +
              "".join(f"| {k} | {v} | {'application' if k in XID_APP else 'ignored, no alert' if k in XID_IGNORE else 'hardware or driver'} |\n" for k, v in XID.items()))
    L.add({"type": "text", "title": "Xid lookup",
           "description": describe("Xid lookup", "", None, None),
           "options": {"mode": "markdown", "content": xid_md}}, 24, 10)

    loki_var = {"type": "datasource", "query": "loki", "regex": "", "current": {"text": "loki", "value": "loki"},
                "description": "Loki data source for this tenant. With LokiStack each tenant is its own data source path."}
    sev = ["error", "fatal", "panic", "warn"]
    variables = [
        qvar("serving_ns", "Serving namespace", "label_values(vllm:num_requests_running, namespace)"),
        qvar("vllm_model", "vLLM model", 'label_values(vllm:num_requests_running{namespace=~"$serving_ns"}, model_name)'),
        qvar("vllm_pod", "vLLM pod",
             'label_values(vllm:num_requests_running{namespace=~"$serving_ns", model_name=~"$vllm_model"}, pod)'),
        qvar("llmd_ns", "llm-d namespace", "label_values(llm_d_epp_ready_endpoints, namespace)"),
        textvar("llmd_pod_regex", "llm-d scheduler pod regex", ".*-(epp|router-scheduler).*",
                "Pod name pattern of the llm-d endpoint picker. OpenShift AI 3.5.6 names it "
                "<LLMInferenceService>-kserve-router-scheduler-<hash>."),
        textvar("gpu_operator_ns", "GPU Operator namespace", "nvidia-gpu-operator"),
        textvar("nfd_ns", "NFD namespace", "openshift-nfd"),
        textvar("rhoai_operator_ns", "OpenShift AI operator namespace", "redhat-ods-operator"),
        textvar("rhoai_apps_ns", "OpenShift AI applications namespace", "redhat-ods-applications"),
        qvar("node", "Node", f"label_values({M_UTIL}, {HOST})", all_value=".+"),
        dict(loki_var, name="loki_infra", label="Loki tenant: infrastructure"),
        dict(loki_var, name="loki_app", label="Loki tenant: application",
             current={"text": "loki-application", "value": "loki-application"}),
        textvar("log_type_label", "LogQL label: log type", "log_type"),
        textvar("infra_log_type", "log type value: infrastructure", "infrastructure"),
        textvar("app_log_type", "log type value: application", "application"),
        textvar("host_label", "LogQL label: node", "kubernetes_host"),
        textvar("ns_label", "LogQL label: namespace", "kubernetes_namespace_name"),
        textvar("pod_label", "LogQL label: pod", "kubernetes_pod_name"),
        {"type": "custom", "name": "severity", "label": "severity words", "query": ",".join(sev), "multi": True,
         "includeAll": False, "current": {"text": sev[:3], "value": sev[:3]},
         "options": [{"text": s, "value": s, "selected": s != "warn"} for s in sev]},
        textvar("pci_bus_id", "GPU PCI address (regex)", ".*"),
    ]
    # Install-time settings, not filters: hidden from the bar (still set by URL var-<name>= or Dashboard settings > Variables).
    for v in variables:
        if v["type"] in ("textbox", "datasource") and v["name"] != "pci_bus_id":
            v["hide"] = 2
    return dashboard("serving-platform", "Serving and platform",
                     "vLLM and llm-d serving, platform component health, and kernel and operator errors from Loki.",
                     # 6h, not 24h: the kernel-error LogQL queries time out on the LokiStack gateway over 24h
                     L, variables, time_from="now-6h")


BUILDERS = {"gpu-fleet": fleet, "gpu-clients": clients, "serving-platform": serving_platform}

if __name__ == "__main__":
    out = sys.argv[1]
    names = sys.argv[2:] or list(BUILDERS)
    built = {name: BUILDERS[name]() for name in names}  # build all first: a failure writes nothing
    if names == list(BUILDERS):
        unused = set(PANEL_HELP) - _HELP_USED
        assert not unused, f"PANEL_HELP entries for no panel: {sorted(unused)}"
    for name, dash in built.items():
        with open(os.path.join(out, name + ".json"), "w") as fh:
            json.dump(dash, fh, indent=2)
            fh.write("\n")

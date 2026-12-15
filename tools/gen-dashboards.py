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


# Grafana variables that are not valid PromQL outside a string; swapped for unused durations (or, for the price,
# an unused number) while formatting.
GRAFANA_DURATIONS = {"$__rate_interval": "997ms", "$__range": "991ms", "$__interval": "983ms", "$tz": "977ms",
                     "$gpu_hour_price": "987654.321"}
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
# One short line per panel title; the panel's own desc (one short note, if needed) follows.
READY_HELP = "Ready pods / pods (completed pods excluded). Equal is healthy."
PANEL_HELP = {
    # GPU fleet
    "GPUs": "GPUs sending DCGM metrics now. Fewer than you own means a GPU or its exporter is missing.",
    "GPUs allocated": "GPUs held by running pods now. A shared GPU counts once.",
    "Busy (fleet average)": "Average share of time the GPUs are working.",
    "Idle allocated GPUs": "Allocated GPUs not working now, in GPU equivalents (allocated x (1 - busy)). Lower is better.",
    "Power draw": "Total power draw of the selected GPUs.",
    "GPUs with an XID": "GPUs whose last DCGM XID code is non-zero.",
    "Who uses each GPU": "One row per GPU: user, pod, model and live busy; a free GPU shows '-'.",
    "Allocated share of GPUs by model, 30-day projection": "Allocated share of each GPU model; dashed = 30-day "
        "projection. Amber and red = capacity alert levels.",
    "Capacity forecast by model": "Per GPU model: GPUs, allocated, allocated share now and in 30 days.",
    "GPU models": "Per GPU model: GPUs, allocated, busy, efficiency and reported limits.",
    "Busy by GPU model": "Average busy per GPU model over time.",
    "Allocated GPUs by model": "GPUs held by pods per model over time.",
    "Busy per GPU": "Busy per GPU over time; dashed orange = degraded.",
    "Efficiency per GPU (SM active)": "Share of each GPU's compute cores (SMs) active.",
    "Memory used per GPU": "GPU memory used. vLLM reserves most memory on purpose, so high is normal for model servers.",
    "Power per GPU (% of limit)": "Power draw as a share of each GPU's power limit. Near 100% = power-capped.",
    "Temperature (% of slowdown)": "Temperature as a share of the GPU's slowdown temperature. Amber and red = "
        "GpuTemperature alert levels.",
    "Temperature per GPU": "Temperature per GPU. A steady climb points at cooling trouble.",
    "NVLink TX per GPU": "Bytes per second each GPU sends over NVLink. PCIe GPUs show no line.",
    "NVLink RX per GPU": "Bytes per second each GPU receives over NVLink. PCIe GPUs show no line.",
    "NVLink errors per GPU": "NVLink errors and recoveries per second per GPU. 0 is healthy.",
    "GPU nodes (count)": "Nodes labelled as having GPUs.",
    "GPUs (node capacity)": "GPUs the nodes announce to Kubernetes. A gap to 'GPUs' = GPUs without metrics.",
    "GPU nodes without DCGM data": "GPU nodes sending no DCGM metrics, so their usage is not counted. 0 is good.",
    "GPU nodes": "Every GPU node with model, instance type, CPU, memory and GPU counts. Red 'NO DCGM DATA' = usage "
        "not counted.",
    "GPU limits": "Memory size, power limit and slowdown temperature as each GPU reports them.",
    # GPU clients
    "Idle GPU-hours": "Allocated minus busy GPU-hours, all clients, in the range. Lower is better.",
    "Allocated GPU-hours": "GPU-hours held by all clients in the range, complete hours only.",
    "Busy share of allocated": "Busy / allocated GPU-hours, all clients. Low = GPUs held idle.",
    "Hours without complete data": "Hours in the range with missing or incomplete data. 0 is good.",
    "Collection coverage (avg)": "Average share of each hour in which Prometheus A collected GPU data.",
    "Age of newest finalized hour": "Time since the newest hourly number was written. Over 2h = hourly recording or "
        "remote write stopped.",
    "Top 10 idle clients": "Clients with the most idle GPU-hours in the range, including 'unattributed'.",
    "Busy and idle GPU-hours per hour": "Busy and idle GPU-hours per hour, all clients.",
    "Per client and GPU model totals": "Per client totals split by GPU model, to charge each model at its own price.",
    "Per client totals": "Per client: allocated, busy and idle GPU-hours, busy share, efficiency, coverage and "
        "excluded hours.",
    "Unattributed share": "Share of allocated GPU-hours with no client. High = namespaces need an owner.",
    "Unattributed GPU-hours": "Allocated GPU-hours in namespaces with no owner. 0 is good.",
    "GPUs held by these clients": "One row per GPU held by the selected clients, with live busy and memory.",
    "Allocated GPUs now per client": "GPUs each client holds over time. A shared GPU counts once, split between its pods.",
    "Busy GPUs now per client": "Busy-GPU equivalents per client over time. Far below allocated = GPUs held idle.",
    "Namespaces by attribution source": "How namespaces get an owner: label = 'client' label, requester = project "
        "creator, none = unattributed.",
    "Allocated GPUs by workload type": "GPUs held now by model servers (inference), notebooks (workbench) and others.",
    "Unattributed GPUs allocated now": "GPUs held now by namespaces with no owner. 0 is good.",
    "Quota and use per client": "Per client: Kueue quota, reserved and admitted GPUs, then allocated and busy GPUs "
        "of all pods.",
    "Quota held but not busy": "Kueue-reserved GPUs that Kueue pods do not keep busy now. 0 is good.",
    "Quota, reserved and busy GPUs": "Kueue quota and reserved GPUs per flavor, and busy GPUs, per client over time.",
    "Pending Kueue workloads": "Kueue workloads waiting per client. Long waits = quota too small or used up.",
    "Quota vs allocated GPU-hours per hour": "Kueue quota vs allocated GPU-hours per client.",
    "Tokens per second by client": "vLLM prompt and generation tokens per second per client and model (live).",
    "Tokens per hour": "vLLM tokens per client and model per hour.",
    "Tokens in range per client and model": "Total vLLM tokens per client and model in the range, complete hours only.",
    "Cost per client": "Allocated and idle GPU-hours x the price per GPU-hour, complete hours only.",
    "Cost per 1M generated tokens": "Allocated cost / vLLM generation tokens x 1M, for clients with tokens.",
    "Idle cost in range": "Idle GPU-hours x the price per GPU-hour for the selected clients.",
    "Allocated vs busy GPU-hours per day": "Allocated and busy GPU-hours per client per day. DEGRADED = busy from "
        "the GPU_UTIL fallback.",
    "Idle GPU-hours per day": "Idle (allocated minus busy) GPU-hours per client per day.",
    "Busy share of allocated per day": "Busy share of allocated GPU-hours per client per day.",
    "Allocated and busy GPU-hours per hour": "Allocated and busy GPU-hours per client per hour.",
    "Hour completeness": "Green = complete hour, red = incomplete (left out of totals), empty = nothing written.",
    "Collection coverage per hour": "Share of each hour in which Prometheus A collected GPU data.",
    "Efficiency per hour (SM active)": "Compute-core (SM) activity of each client's GPUs per hour.",
    # Serving and platform
    "Requests per second": "Finished vLLM requests per second. 0 while users send traffic = serving is down.",
    "Time to first token (p95)": "Wait for the first token, 95th percentile over the selected vLLM pods.",
    "Waiting requests": "Requests queued in the selected vLLM pods. Above 0 for long = saturated.",
    "KV cache usage (fullest pod)": "KV cache use of the fullest vLLM pod. High alone is normal; a problem only when "
        "requests also wait.",
    "Component pods not ready": "Not-ready pods of GPU Operator, NFD, OpenShift AI and llm-d. 0 is good.",
    "Requests by finished reason": "Finished requests per second by reason. stop = normal; repetition or length "
        "(orange) = loops or truncation; abort or error (red) = failures.",
    "Running vs waiting requests": "Requests running and waiting per model. Waiting above 0 for long = saturated.",
    "Time to first token": "Time to first token per model (p50, p95, p99).",
    "Time between tokens": "Time between tokens while streaming (p50, p95, p99). A rise = overload.",
    "End-to-end request latency": "Total request time, arrival to last token (p50, p95, p99).",
    "Tokens per second": "Prompt and generation tokens per second per model.",
    "Queue length per pod": "Requests waiting in each vLLM pod. Above 0 for long = that pod needs capacity.",
    "KV cache usage per pod": "KV cache use per vLLM pod. High alone is normal; a problem when requests also wait or "
        "get preempted.",
    "Queue time": "Time requests wait before vLLM schedules them (p50, p95, p99).",
    "Preemptions per second": "Requests evicted from the KV cache and recomputed. Above 0 = memory pressure.",
    "Prefix cache hit rate": "Share of prompt tokens served from the prefix cache. A sudden drop = prompts or "
        "routing changed.",
    "Router request rate and errors": "Requests per second through the llm-d router, and router errors.",
    "Router request latency": "End-to-end request time through the llm-d router (p50, p95, p99).",
    "Ready endpoints": "Model server endpoints the llm-d router can use. 0 = nothing can be served.",
    "GPU Operator": READY_HELP,
    "NVIDIA driver": READY_HELP,
    "Device plugin": READY_HELP,
    "DCGM exporter": READY_HELP + " A gap = missing GPU metrics.",
    "Operator validator": READY_HELP,
    "Node Feature Discovery": READY_HELP,
    "OpenShift AI operator": READY_HELP,
    "KServe controller": READY_HELP,
    "llm-d scheduler": READY_HELP + " 'No pods found' is normal without llm-d.",
    "Prometheus disk used": "Disk use of each Prometheus over its PVC. Amber and red = PrometheusStorage alert levels. "
        "If prometheus-agg fills, billing history is lost.",
    "Scrape targets down (raw)": "Scrape targets Prometheus A cannot reach. 0 is good.",
    "Scrape targets down (agg)": "Scrape targets Prometheus B cannot reach. 0 is good.",
    "Hours without complete data (last 24h)": "Hours of the last day with missing or incomplete data. 0 is good.",
    "Targets down and pods not ready": "Scrape targets down and component pods not ready. Empty is good.",
    "Container restarts": "Component pods that restarted in the range, with counts. Empty is good.",
    "Node log lines": "Node log lines in the range. NO LOGS FOUND = logs not forwarded (or wrong labels or tenant), "
        "not a healthy node.",
    "Kernel and node error lines": "Node log lines matching GPU, memory, PCIe, thermal or disk error patterns. 0 = "
        "logs arrive, none match.",
    "Log lines per node": "Node log lines per node. A selected node missing here sends no logs.",
    "Error lines by type": "Error-like node log lines over time, by type. The patterns are a starting set.",
    "Error lines by node": "Error-like node log lines over time, per node.",
    "Latest kernel errors": "Newest error-like node log lines, with Xid and GPU PCI address when present.",
    "GPU PCI address map": "Maps a GPU PCI address from a log line to its GPU and node (from DCGM).",
    "Xid codes seen": "Count per Xid code in node logs. Empty is good.",
    "Xid lookup": "Short meanings of common Xid codes.",
    "Operator log lines, application tenant": "Operator and serving namespace log lines in this tenant. NO LOGS "
        "FOUND = none arrive.",
    "Operator log lines, infrastructure tenant": "Operator and serving namespace log lines in this tenant. NO LOGS "
        "FOUND = none arrive.",
    "Operator lines matching severity": "Operator lines with the selected severity words, per namespace and pod.",
    "Operator logs": "Operator and serving log lines with the selected severity words, both tenants, newest first.",
}
_HELP_USED = set()
GUIDE = "[PromQL guide](https://github.com/liranmoyal/ai-infra-dashboard/blob/main/docs/promql-guide.md)"


def describe(title, desc=""):
    """Panel tooltip: short plain help, then the panel's own short note (desc)."""
    _HELP_USED.add(title)
    return " ".join(x for x in (PANEL_HELP[title], desc) if x)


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
    p = {"type": kind, "title": title, "description": describe(title, desc), "datasource": ds, "targets": targets,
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


def money(name):
    """Table cost column: plain number with cents (the currency is whatever the price was typed in)."""
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "unit", "value": "short"}, {"id": "decimals", "value": 2}]}


def qvar(name, label, query, ds=RAW, all_value=None):
    v = {"type": "query", "name": name, "label": label, "datasource": ds, "definition": query,
         "query": {"qryType": 1, "query": query, "refId": "PrometheusVariableQueryEditor-VariableQuery"},
         "refresh": 2, "sort": 1, "multi": True, "includeAll": True,
         "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
         "options": [], "regex": "", "hide": 0}
    if all_value:
        v["allValue"] = all_value
    return v


def nsvar(name, label, pod_regex, fallback):
    """Hidden namespace setting: where pods named pod_regex run (kube-state-metrics), else fallback (OpenShift name)."""
    q = (f'query_result(count by (namespace) (kube_pod_info{{pod=~"{pod_regex}"}})'
         f' or on() label_replace(vector(1), "namespace", "{fallback}", "", ""))')
    v = qvar(name, label, q)
    v["query"]["qryType"] = 3
    v.update(multi=False, includeAll=False, regex='/namespace="([^"]+)"/', hide=2,
             current={"selected": True, "text": fallback, "value": fallback},
             description=f"Detected from the pods {pod_regex}; {fallback} when none run.")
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
BUSY_DESC = "Source: GR_ENGINE_UTIL; GPUs without profiling fall back to GPU_UTIL (degraded, rough)."
EFF_DESC = "Needs the dcgm-profiling overlay. Low on a busy GPU is not waste."
FORECAST_DESC = "Projection = straight-line trend of the selected range. A view only: no alert fires on it."
OFF_BY_DEFAULT = "n/a = counter not exported by default."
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


ASSIGN_DESC = "User = namespace label 'client', else the project requester. Details: " + GUIDE


# ---------- 1. GPU fleet ----------
NO_DCGM = "No DCGM data for this selection"


def fleet():
    L = Layout()
    gpus = f"count(group by (UUID) (gpu:busy:ratio{{{F}}}))"
    L.row("Overview")
    L.tiles(
        stat("GPUs", gpus, "", "short", noValue=NO_DCGM),
        stat("GPUs allocated", or_zero(f"sum(gpu:allocated:share{{{F}}})", gpus),
             "", "none",
             noValue=NO_DCGM, spark=True),
        stat("Busy (fleet average)", f"avg(max by (UUID) (gpu:busy:ratio{{{F}}}))", BUSY_DESC, "percentunit",
             noValue=NO_DCGM, spark=True),
        stat("Idle allocated GPUs",
             or_zero(f"sum((1 - gpu:busy:ratio{{{F}}}) * ignoring (degraded, client, workload_type) "
                     f"gpu:allocated:share{{{F}}})", gpus),
             "", "none",
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.5}], noValue=NO_DCGM, spark=True),
        stat("Power draw", f"sum({M_POWER}{{{F}}})", "", "watt",
             noValue=NO_DCGM, spark=True),
        stat("GPUs with an XID", f"count({M_XID}{{{F}}} > 0)",
             "'none reported' is normal: the series appears only after a first XID.", "short", steps=GREEN_RED, noValue="none reported"))

    L.row("Trends")
    L.add(ts("Busy by GPU model", [t(f"avg by (modelName) (gpu:busy:ratio{{{F}}})", "{{modelName}}")],
             BUSY_DESC, "percentunit", minmax=(0, 1), noValue=NO_DCGM), 12, 8)
    L.add(ts("Allocated GPUs by model", [t(f"sum by (modelName) (gpu:allocated:share{{{F}}})", "{{modelName}}")],
             "", "none", minmax=(0, None), noValue="No GPU held by a pod"), 12, 8)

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
        desc="Degraded GPUs = busy is a rough GPU_UTIL fallback. " + OFF_BY_DEFAULT, noValue=NO_DCGM, cell_noValue="n/a",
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
             unit="percentunit", minmax=(0, None), noValue="Power limit counter not exported"), 12, 8)
    L.add(ts("Temperature (% of slowdown)", [t(f"gpu:temperature_to_slowdown:ratio{{{F}}}", LEG)],
             unit="percentunit", minmax=(0, 1), steps=CAP_STEPS, noValue="Slowdown temperature not exported"), 12, 8)
    L.add(ts("Temperature per GPU", [t(f"{M_TEMP}{{{F}}}", LEG)], unit="celsius", noValue=NO_DCGM), 12, 8)

    # NVLink5 counters of the dcgm-profiling overlay; UUID!="" drops the per-link copies (gpu_uuid, nvlink labels).
    L.row("NVLink", collapsed=True)
    nvl = f'{F}, UUID!=""'
    no_nvl = "No NVLink data (PCIe GPUs, or overlay fields off)"
    nvl_desc = "NVLink5 fields of the profiling overlay; not yet checked on hardware."
    for title, field in (("NVLink TX per GPU", "TX"), ("NVLink RX per GPU", "RX")):
        L.add(ts(title, [t(f"rate(DCGM_FI_DEV_NVLINK_{field}_BYTES_TOTAL{{{nvl}}}[$__rate_interval])", LEG)],
                 nvl_desc, "Bps", minmax=(0, None), noValue=no_nvl), 8, 8)
    errs = (("CRC_ERROR", "CRC errors"), ("REPLAY", "replays"), ("RECOVERY", "recovery errors"),
            ("RECOVERY_SUCCESSFUL", "successful recoveries"), ("RECOVERY_FAILED", "failed recoveries"))
    L.add(ts("NVLink errors per GPU",
             [t(f"rate(DCGM_FI_DEV_NVLINK_{f}_TOTAL{{{nvl}}}[$__rate_interval])", f"{LEG} {name}", chr(65 + i))
              for i, (f, name) in enumerate(errs)],
             "Alerts: GpuNvlinkErrors, GpuNvlinkRecoveryFailed. Not yet checked on hardware.",
             "short", minmax=(0, None), noValue=no_nvl, decimals=2), 8, 8)

    L.row("Inventory", collapsed=True)
    gpu_nodes = 'kube_node_labels{label_nvidia_com_gpu_count!=""}'
    dcgm_nodes = f'label_replace(group by (UUID, {HOST}) (gpu:busy:ratio), "node", "$1", "{HOST}", "(.*)")'
    missing = f"{gpu_nodes} unless on (node) {dcgm_nodes}"
    no_gpu_nodes = "No GPU nodes labelled (kube-state-metrics)"
    L.tiles(
        stat("GPU nodes (count)", f"count({gpu_nodes})", "Not filtered by the variables.", "short", noValue=no_gpu_nodes),
        stat("GPUs (node capacity)", 'sum(kube_node_status_capacity{resource="nvidia_com_gpu"})', unit="short",
             noValue=no_gpu_nodes),
        stat("GPU nodes without DCGM data", or_zero(f"count({missing})", f"count({gpu_nodes})"),
             "", "short", steps=GREEN_RED, noValue=no_gpu_nodes))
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
                desc=OFF_BY_DEFAULT, noValue=NO_DCGM,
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
COVERAGE_DESC = "An hour is complete at 59/60 or more."


def fin(m, sel='client=~"$client"', v=1):
    """value of the hour ending at T, complete hours only (incomplete hours become gaps).
    v=2: the per GPU model series, each kept only where its own client and model hour is complete."""
    name = m if m in ("efficiency", "busy_hours_degraded") else m + "_hours"
    on = "client" if v == 1 else "client, modelName"
    return f"({hour(f'client:gpu_{name}_v{v}:1h{{{sel}}}')} and on({on}) ({hour(f'client:gpu_hour_complete_v{v}:1h')} == 1))"


def cost(expr):
    """expr x the price per GPU-hour; nothing (not 0) while the price is 0, so the panels say to set it."""
    return f"({expr}) * $gpu_hour_price and on () (vector($gpu_hour_price) > 0)"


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
MISSING_DESC = "They are left out of totals (gaps, never zero). An hour with no GPU allocated is not missing."
HOURLY_DESC = "One point per finished UTC hour; gaps = incomplete hours."
DAILY_DESC = "Complete hours only; days follow the 'Day boundary' variable (no DST)."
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
        stat("Idle GPU-hours", total("idle", "", by=None), "", GPUH, AGG, noValue=NO_FIN),
        stat("Unattributed share", f"{unatt_or_zero} / {all_alloc}",
             "", "percentunit", AGG,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.05}], noValue=NO_FIN),
        stat("Hours without complete data", missing_hours("$__range"), MISSING_DESC, "short", AGG, steps=GREEN_RED,
             noValue="No data from Prometheus B"),
        # one finalized sample per hour: look back a day so a stopped series turns orange, then red.
        stat("Age of newest finalized hour", f"time() - max(max_over_time(timestamp({HEARTBEAT})[1d:1m]))",
             "", "s", AGG,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 7200}, {"color": "red", "value": 10800}],
             noValue="No hour finalized in 24h", decimals=0))

    L.row("Trends")
    L.add(ts("Busy and idle GPU-hours per hour", [
        t(f"sum({fin('busy', '')})", "busy", "A", AGG, interval="1h"),
        t(f"sum({fin('idle', '')})", "idle", "B", AGG, interval="1h")], HOURLY_DESC, GPUH, AGG,
        overrides=[fixed("busy", "green"), fixed("idle", "orange")], noValue=NO_FIN, **HOURLY), 12, 8)
    L.add(panel("bargauge", "Top 10 idle clients",
                [t(f'topk(10, {total("idle", "")})', "{{client}}", ds=AGG, instant=True)],
                "", GPUH, AGG, {"color": BY_NAME},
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
        desc="'unattributed' = namespace with no client label and no requester.",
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
        desc="The _v2 series start on their deploy date; earlier hours are only in 'Per client totals'.",
        ds=AGG, noValue="No per-model hours in this range", cell_noValue="0",
        widths={"Value #F": 260},
        overrides=[unit_override(n, GPUH) for n in ("Allocated", "Busy", "Idle")] +
                  [unit_override("Busy share", "percentunit"), unit_override("Hours marked incomplete (excluded)", "short")]),
        24, 8)

    L.row("Cost", collapsed=True)
    no_price = "Set the price per GPU-hour above"
    one_price = "One price for all GPU models (per-model prices not supported yet)."
    gen_sel = '{client=~"$client", type="generation"}'
    gen_tokens = (f"sum by (client) (sum_over_time(({hour(TOKENS + gen_sel)} and on (client) "
                  f"({hour(COMPLETE)} == 1))[$__range:1h])) > 0")
    L.add(stat("Idle cost in range", cost(total("idle", by=None)), one_price, "short", AGG, noValue=no_price,
               decimals=2), 6, 8)
    L.add(table("Cost per client", [
        t(cost(total("allocated")), ref="A", ds=AGG, instant=True, fmt="table"),
        t(cost(total("idle")), ref="B", ds=AGG, instant=True, fmt="table"),
        t(f'({cost(total("idle"))}) / ({cost(total("allocated"))})', ref="C", ds=AGG, instant=True, fmt="table"),
    ], {"client": "Client", "Value #A": "Allocated cost", "Value #B": "Idle cost", "Value #C": "Idle share"},
        desc=one_price, ds=AGG, noValue=no_price, cell_noValue="0",
        overrides=[money("Allocated cost"), money("Idle cost"), unit_override("Idle share", "percentunit")]), 10, 8)
    L.add(table("Cost per 1M generated tokens", [
        t(f'({cost(total("allocated"))}) / ({gen_tokens}) * 1e6', ref="A", ds=AGG, instant=True, fmt="table"),
    ], {"client": "Client", "Value": "Cost per 1M tokens"}, desc=one_price, ds=AGG, merge=False,
        noValue=no_price + " (or no vLLM tokens)", overrides=[money("Cost per 1M tokens")]), 8, 8)

    L.row("Live allocation", collapsed=True)
    L.add(ts("Allocated GPUs now per client", [t('sum by (client) (client:gpu_allocated:count{client=~"$client"})', "{{client}}")],
             "", "none",
             noValue=no_alloc), 12, 8)
    L.add(ts("Busy GPUs now per client", [
        t('sum by (client) (client:gpu_busy:sum{client=~"$client"})', "{{client}}", "A"),
        t('sum by (client) (client:gpu_busy_degraded:sum{client=~"$client"})', "{{client}} DEGRADED (from GPU_UTIL)", "B")],
        "DEGRADED = the part from the GPU_UTIL fallback.", "none",
        overrides=[DEGRADED_LIVE_OVR], noValue=no_alloc), 12, 8)
    L.add(assignment_table("GPUs held by these clients", 'client=~"$client"',
                           ASSIGN_DESC, no_alloc), 24, 8)

    L.row("Attribution", collapsed=True)
    L.tiles(
        stat("Unattributed GPUs allocated now",
             or_zero(f"sum(client:gpu_allocated:count{{{UNATT}}})", "count(gpu:busy:ratio)"),
             "Ignores the client filter.", "none",
             steps=GREEN_ORANGE, noValue="No GPU metrics (DCGM)"),
        stat("Unattributed GPU-hours", unatt_or_zero,
             "", GPUH, AGG,
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.01}], noValue=NO_FIN))
    pie = {"pieType": "donut", "legend": {"displayMode": "table", "placement": "right", "values": ["value", "percent"]},
           "tooltip": {"mode": "multi", "sort": "desc"},
           "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}
    L.add(panel("piechart", "Namespaces by attribution source",
                [t("count by (attribution_source) (namespace:client:info)", "{{attribution_source}}", instant=True)],
                "", "short", defaults={"color": BY_NAME}, overrides=[fixed("none", "orange")], options=pie,
                noValue="No namespaces found"), 12, 8)
    L.add(panel("piechart", "Allocated GPUs by workload type",
                [t('sum by (workload_type) (client:gpu_allocated:count{client=~"$client"})', "{{workload_type}}", instant=True)],
                unit="none", defaults={"color": BY_NAME}, options=pie, noValue=no_alloc), 12, 8)

    L.row("Quota vs use (Kueue)", collapsed=True)
    csel = '{client=~"$client"}'
    L.add(stat("Quota held but not busy", f"sum(client:kueue_gpu_reserved_not_busy:sum{csel})",
               "", "none",
               steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.5}], noValue=no_kueue), 6, 8)
    L.add(ts("Quota, reserved and busy GPUs", [
        t(f"sum by (client, flavor) (client:kueue_gpu_quota:sum{csel})", "{{client}} {{flavor}} quota", "A"),
        t(f"sum by (client, flavor) (client:kueue_gpu_reserved:sum{csel})", "{{client}} {{flavor}} reserved", "B"),
        t(f"sum by (client) (client:gpu_busy:sum{csel})", "{{client}} busy", "C")], unit="none",
        noValue=no_kueue), 18, 8)
    L.add(ts("Pending Kueue workloads", [
        t(f"sum by (client, status) (client:kueue_pending_workloads:sum{csel})", "{{client}} {{status}}")],
        "inadmissible = cannot be admitted as things stand.", "short", noValue="Nothing pending (or Kueue not installed)"), 12, 8)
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
        desc="Steps need not shrink: Kueue can borrow, and pods can run outside Kueue. Details: " + GUIDE,
        noValue="No quota and no GPU pods for these clients", cell_noValue="-",
        overrides=[unit_override(n, "none") for n in ("Quota", "Reserved", "Admitted (Kueue)", "Allocated (all pods)", "Busy")]
        + [unit_override("Pending workloads", "short"), cap_override("Reserved (% of quota)")]), 24, 6)

    L.row("Tokens", collapsed=True)
    no_tokens = "No vLLM token traffic for these clients"
    tok_h = f"({hour(TOKENS + CLIENT_SEL)} and on () ({HEARTBEAT_H} >= 59 / 60))"
    L.add(ts("Tokens per second by client", [
        t('sum by (client, model_name, type) (client:vllm_tokens:rate5m{client=~"$client"})',
          "{{client}} {{model_name}} {{type}}")],
        "", "short", decimals=1, noValue=no_tokens), 12, 8)
    L.add(ts("Tokens per hour", [t(f"sum by (client, model_name, type) {tok_h}",
                                    "{{client}} {{model_name}} {{type}}", ds=AGG, interval="1h")],
             HOURLY_DESC, "short", AGG, bars=True, decimals=1, noValue=no_tokens, **HOURLY), 12, 8)
    L.add(table("Tokens in range per client and model", [
        t(f"sum by (client, model_name, type) (sum_over_time({tok_h}[$__range:1h]))", ref="A", ds=AGG, instant=True,
          fmt="table")], {"client": "Client", "model_name": "Model", "type": "Type", "Value": "Tokens"},
        ds=AGG, merge=False, overrides=[unit_override("Tokens", "short")],
        noValue=no_tokens), 24, 6)

    L.row("Daily totals (day boundary = $tz)", collapsed=True)
    daily_kw = {"interval": "1d", "maxDataPoints": 400}
    L.add(ts("Allocated vs busy GPU-hours per day", [
        t(daily("allocated"), "{{client}} allocated", "A", AGG, interval="1d"),
        t(daily("busy"), "{{client}} busy", "B", AGG, interval="1d"),
        t(daily("busy_hours_degraded"), "{{client}} busy DEGRADED (GPU_UTIL)", "C", AGG, interval="1d")],
        DAILY_DESC, GPUH, AGG, bars=True,
        overrides=[DEGRADED_LIVE_OVR], noValue=NO_FIN, **daily_kw), 24, 8)
    L.add(ts("Idle GPU-hours per day", [t(daily("idle"), "{{client}}", ds=AGG, interval="1d")],
             DAILY_DESC, GPUH, AGG, bars=True, noValue=NO_FIN, **daily_kw), 12, 8)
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
             EFF_DESC, "percentunit", AGG, minmax=(0, 1),
             noValue="No profiling data (dcgm-profiling overlay off)", **HOURLY), 12, 8)

    L.row("Data quality", collapsed=True)
    L.add(stat("Collection coverage (avg)", f"avg_over_time({COVERAGE_H}[$__range:1h])",
               COVERAGE_DESC + " Hours with no sample are not averaged in.",
               "percentunit", AGG,
               steps=[{"color": "red", "value": None}, {"color": "orange", "value": 0.95}, {"color": "green", "value": 59 / 60}],
               noValue=NO_FIN), 6, 8)
    L.add(ts("Collection coverage per hour", [t(COVERAGE_H, "coverage", ds=AGG, interval="1h")],
             COVERAGE_DESC, "percentunit", AGG, minmax=(0, 1), show_legend=False,
             noValue=NO_FIN, **HOURLY), 18, 8)
    L.add(panel("state-timeline", "Hour completeness", [t(COMPLETE_H, "finalized hour", ds=AGG, interval="1h")],
                "", None, AGG,
                {"mappings": [{"type": "value", "options": {"0": {"text": "INCOMPLETE", "color": "red"},
                                                            "1": {"text": "complete", "color": "green"}}}],
                 "color": {"mode": "thresholds"},
                 "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}]}},
                options={"showValue": "never", "mergeValues": True, "legend": {"showLegend": False},
                         "tooltip": {"mode": "multi", "sort": "desc"}},
                noValue=NO_FIN, decimals=0, **HOURLY), 24, 4)

    variables = [qvar("client", "Client", "label_values(client:gpu_allocated_hours_v1:1h, client)", ds=AGG, all_value=".*"), tz_var(),
                 textvar("gpu_hour_price", "Price per GPU-hour", "0", "Used by the Cost row; 0 hides the costs.")]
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
             "", "reqps",
             noValue=no_vllm, spark=True),
        stat("Time to first token (p95)", "histogram_quantile(0.95, sum by (le) "
             f"(rate(vllm:time_to_first_token_seconds_bucket{{{VSEL}}}[$__rate_interval])))",
             "", "s", noValue=no_vllm, spark=True),
        stat("Waiting requests", f"sum(vllm:num_requests_waiting{{{VSEL}}})",
             "", "short", noValue=no_vllm, spark=True),
        stat("KV cache usage (fullest pod)", f"max(vllm:kv_cache_usage_perc{{{VSEL}}})",
             "", "percentunit", steps=CAP_STEPS,
             noValue=no_vllm, spark=True),
        stat("Component pods not ready", or_zero(f"count({ops_ready} == 0)", f"count({ops_ready})"),
             "Details: Platform health row.", "short", steps=GREEN_RED, noValue="No component pods found"),
        stat("Scrape targets down (raw)", or_zero("count(up == 0)", "count(up)"), unit="short", steps=GREEN_RED,
             noValue="Prometheus A not answering"))

    L.row("Trends")
    L.add(ts("Requests by finished reason", [
        t(f"sum by (model_name, finished_reason) (rate(vllm:request_success_total{{{VSEL}}}[$__rate_interval]))",
          "{{model_name}} {{finished_reason}}")],
        "", "reqps",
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
             "Rises before time to first token does.", "s", noValue=no_vllm), 8, 8)
    L.add(ts("Preemptions per second", [
        t(f"sum by (pod) (rate(vllm:num_preemptions_total{{{VSEL}}}[$__rate_interval]))", "{{pod}}")],
        "", "short", decimals=2, noValue=no_vllm), 8, 8)
    L.add(ts("Prefix cache hit rate", [
        t(f"sum by (model_name) (rate(vllm:prefix_cache_hits_total{{{VSEL}}}[$__rate_interval])) / "
          f"sum by (model_name) (rate(vllm:prefix_cache_queries_total{{{VSEL}}}[$__rate_interval]))", "{{model_name}}")],
        "", "percentunit", minmax=(0, 1), noValue="No prompt traffic (or no vLLM pods)"), 8, 8)

    L.row("llm-d router", collapsed=True)
    L.add(stat("Ready endpoints", f"sum(llm_d_epp_ready_endpoints{{{LSEL}}})", "", "short", noValue=no_llmd), 6, 8)
    L.add(ts("Router request rate and errors", [
        t(f"sum by (target_model_name) (rate(llm_d_epp_request_total{{{LSEL}}}[$__rate_interval]))", "{{target_model_name}}", "A"),
        t(f"sum by (error_code) (rate(llm_d_epp_request_error_total{{{LSEL}}}[$__rate_interval]))", "error {{error_code}}", "B")],
        "Errors = requests the router rejects; model server errors count in vLLM.", "reqps", overrides=[fixed("error.*", "red", regex=True)], noValue=no_llmd), 9, 8)
    L.add(ts("Router request latency",
             quantiles("llm_d_epp_request_duration_seconds", "target_model_name", LSEL), "", "s",
             noValue=no_llmd), 9, 8)

    L.row("Platform health", collapsed=True)
    def ready(title, ns, pod):
        sel = f'pod:status_ready:bool{{namespace=~"{ns}", pod=~"{pod}"}}'
        return stat(title, "", "", "short", noValue="No pods found",
                    targets=[t(f"sum({sel})", "ready", "A", instant=True), t(f"count({sel})", "pods", "B", instant=True)],
                    text_mode="value_and_name")
    L.tiles(*[ready(*c) for c in COMPONENTS[:6]])
    L.tiles(*[ready(*c) for c in COMPONENTS[6:]],
            stat("Scrape targets down (agg)", or_zero("count(up == 0)", "count(up)"), unit="short", ds=AGG,
                 steps=GREEN_RED, noValue="Prometheus B not answering"),
            stat("Prometheus disk used", "", "", "percentunit", steps=CAP_STEPS, noValue="No storage metrics",
                 targets=[t("prometheus:storage_used:ratio", "{{job}}", instant=True)], text_mode="value_and_name"),
            stat("Hours without complete data (last 24h)", missing_hours("1d"), MISSING_DESC, "short", AGG,
                 steps=GREEN_RED, noValue="No data from Prometheus B"))
    L.add(table("Targets down and pods not ready", [
        t("up == 0", ref="A", instant=True, fmt="table"),
        t(f"{ops_ready} == 0", ref="B", instant=True, fmt="table")],
        {"job": "Job", "instance": "Instance", "namespace": "Namespace", "pod": "Pod"},
        merge=False,
        noValue="All targets up, all component pods ready"), 24, 7)
    L.add(table("Container restarts", [
        t(f'sum by (namespace, pod) (increase(kube_pod_container_status_restarts_total{{namespace=~"{OPS_NS}"}}[$__range])) > 0',
          ref="A", instant=True, fmt="table")], {"namespace": "Namespace", "pod": "Pod", "Value": "Restarts"},
        merge=False,
        overrides=[unit_override("Restarts", "short")], noValue="No restarts in this time range"), 24, 7)

    L.row("Kernel and operator logs (Loki)", collapsed=True)
    log_stat = {"thresholds": {"mode": "absolute", "steps": TXT}, "color": {"mode": "thresholds"}}
    L.tiles(
        panel("stat", "Node log lines", [lt(count_lines(NODE_LOGS, "$__range"), qtype="instant")],
              "", "short",
              LOKI_INFRA, dict(log_stat, **NO_LOGS), options=stat_options()),
        panel("stat", "Kernel and node error lines", [lt(
            f"{count_lines(NODE_LOGS, '$__range', filt=f' |~ `(?i)({KERNEL_RE})`')} or "
            f"({count_lines(NODE_LOGS, '$__range')} * 0)", qtype="instant")],
            "",
            "short", LOKI_INFRA, {"noValue": "NO LOGS FOUND", "color": {"mode": "thresholds"},
                                  "thresholds": {"mode": "absolute", "steps": GREEN_ORANGE}}, options=stat_options()),
        *[panel("stat", f"Operator log lines, {name} tenant", [lt(count_lines(OPS_LOGS[key], "$__range"), ds=ds, qtype="instant")],
                "",
                "short", ds, dict(log_stat, **NO_LOGS), options=stat_options())
          for name, key, ds in [("application", "app", LOKI_APP), ("infrastructure", "infra", LOKI_INFRA)]])
    log_legend = legend(calcs=("sum", "max"), sort_by="Total")
    L.add(panel("timeseries", "Error lines by type",
                [lt(count_lines(NODE_LOGS, "$__interval", filt=f" |~ `(?i)({p})`"), chr(65 + i), legend=name)
                 for i, (name, p) in enumerate(KERNEL_TYPES)],
                "",
                "short", LOKI_INFRA, BARS, options=log_legend, noValue="No error lines (or no node logs)"), 12, 8)
    L.add(panel("timeseries", "Error lines by node",
                [lt(count_lines(NODE_LOGS, "$__interval", by="${host_label}", filt=f" |~ `(?i)({KERNEL_RE})`"))],
                "", "short", LOKI_INFRA, BARS, options=log_legend,
                noValue="No error lines (or no node logs)"), 12, 8)
    L.add(panel("timeseries", "Operator lines matching severity", [
        lt(count_lines(OPS_LOGS["app"], "$__interval", "${ns_label}, ${pod_label}", SEVERITY), "A", LOKI_APP),
        lt(count_lines(OPS_LOGS["infra"], "$__interval", "${ns_label}, ${pod_label}", SEVERITY), "B", LOKI_INFRA)],
        "", "short", MIXED,
        BARS, options=log_legend, noValue="No matching operator lines (or no logs)"), 24, 8)
    L.add(panel("table", "Latest kernel errors", [lt(
        f"{NODE_LOGS} |~ `(?i)({KERNEL_RE})` | regexp `Xid \\(PCI:[^)]+\\): (?P<xid>\\d+)` "
        "| regexp `(?P<pci_dom>[0-9a-fA-F]{4}):(?P<pci_bus>[0-9a-fA-F]{2}):(?P<pci_dev>[0-9a-fA-F]{2})` "
        '| label_format pci_bus_id="{{if .pci_bus}}0000{{.pci_dom}}:{{upper .pci_bus}}:{{upper .pci_dev}}.0{{end}}"')],
        "Click pci_bus_id to filter the GPU map. Xid meanings and PCI mapping are unverified.",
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
        "", None, MIXED,
        options={"showTime": True, "sortOrder": "Descending", "wrapLogMessage": True, "enableLogDetails": True},
        noValue="No operator lines with these severity words"), 24, 10)
    L.add(panel("table", "Log lines per node", [lt(count_lines(NODE_LOGS, "$__range", by="${host_label}"), qtype="instant")],
                "", "short", LOKI_INFRA,
                transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True},
                                                                "renameByName": {"Value": "lines"}}}],
                options={"showHeader": True, "cellHeight": "sm"}, noValue="NO LOGS FOUND"), 24, 6)
    L.add(table("GPU PCI address map", [
        t(f'max by ({HOST}, gpu, UUID, modelName, pci_bus_id) ({M_UTIL}{{{HOST}=~"$node", pci_bus_id=~"(?i)$pci_bus_id"}})',
          instant=True, fmt="table")], {HOST: "Node", "gpu": "GPU", "UUID": "UUID", "modelName": "Model", "pci_bus_id": "pci_bus_id"},
        merge=False, noValue="No DCGM data for these nodes", widths={"UUID": 330}), 24, 7)
    L.add(panel("table", "Xid codes seen", [lt(
        f"sum by (xid) (count_over_time({NODE_LOGS} |= \"Xid\" | regexp `Xid \\(PCI:[^)]+\\): (?P<xid>\\d+)` [$__range]))",
        qtype="instant")],
        "GPU health alerts use DCGM metrics, not this panel.", "short", LOKI_INFRA, {}, [XID_OVR],
        options={"showHeader": True, "cellHeight": "sm"}, noValue="No Xid in node logs in this time range",
        transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True},
                                                        "renameByName": {"Value": "lines"}}}]), 24, 6)
    xid_md = ("From the NVIDIA Xid catalog (docs.nvidia.com/deploy/xid-errors); unverified, not complete. Unlisted codes "
              "count as hardware or driver, as in the XID alerts.\n\n| Xid | Meaning | Cause |\n|---|---|---|\n" +
              "".join(f"| {k} | {v} | {'application' if k in XID_APP else 'ignored, no alert' if k in XID_IGNORE else 'hardware or driver'} |\n" for k, v in XID.items()))
    L.add({"type": "text", "title": "Xid lookup",
           "description": describe("Xid lookup"),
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
        nsvar("gpu_operator_ns", "GPU Operator namespace",
              "nvidia-(dcgm-exporter|device-plugin-daemonset|operator-validator)-.*", "nvidia-gpu-operator"),
        nsvar("nfd_ns", "NFD namespace",
              "nfd-(master|worker|controller-manager)-.*|.*node-feature-discovery-(master|worker)-.*", "openshift-nfd"),
        nsvar("rhoai_operator_ns", "OpenShift AI operator namespace",
              "rhods-operator-.*|opendatahub-operator-controller-manager-.*", "redhat-ods-operator"),
        nsvar("rhoai_apps_ns", "OpenShift AI applications namespace", "kserve-controller-manager-.*",
              "redhat-ods-applications"),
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

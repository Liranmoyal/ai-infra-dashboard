#!/usr/bin/env python3
"""Generates dashboards/{hardware,gpu-by-model,inventory,clients,overview}.json.

Raw metric and label names live once, in the constants below. After a rename:
    python3 tools/gen-dashboards.py dashboards && make test-dashboards
Usage: gen-dashboards.py OUTDIR [hardware|gpu-by-model|inventory|clients|overview ...]
"""
import json
import os
import sys

# ---------- names (dcgm-exporter 4.9.0, sandbox capture 2026-12-14) ----------
M_UTIL = "DCGM_FI_DEV_GPU_UTIL_RATIO"  # 0..1; every GPU has it, so it also fills the variables
M_FB_USED = "DCGM_FI_DEV_FB_USED_BYTES"
M_FB_CAP = "DCGM_FI_DEV_FB_CAPACITY_BYTES"
M_POWER = "DCGM_FI_DEV_BOARD_POWER_WATTS"
M_POWER_LIMIT = "DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS"  # not in the default counters
M_TEMP = "DCGM_FI_DEV_GPU_TEMP_CELSIUS"
M_SLOWDOWN = "DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS"  # not in the default counters
HOST = "hostname"  # DCGM node label (lowercase in 4.x)
COMPLETE = "client:gpu_hour_complete_v1:1h"
COVERAGE = "client:gpu_hour_coverage_v1:1h"  # 0..1 share of the hour Prometheus A was up
HEARTBEAT = "client:gpu_hour_heartbeat_v1:1h"  # same share, cluster-wide, written every hour even with no GPU allocated

RAW = {"type": "prometheus", "uid": "prometheus-raw"}
AGG = {"type": "prometheus", "uid": "prometheus-agg"}
TAGS = ["gpu-usage"]
LINKS = [{"type": "dashboards", "tags": TAGS, "asDropdown": True, "title": "GPU dashboards",
          "includeVars": False, "keepTime": True}]


class Layout:
    def __init__(self):
        self.x = self.y = self.rowh = 0
        self.id = 0
        self.panels = []

    def add(self, p, w, h):
        if self.x + w > 24:
            self.x, self.y, self.rowh = 0, self.y + self.rowh, 0
        self.id += 1
        p["id"] = self.id
        p["gridPos"] = {"h": h, "w": w, "x": self.x, "y": self.y}
        self.x += w
        self.rowh = max(self.rowh, h)
        self.panels.append(p)

    def row(self, title, repeat=None):
        self.x, self.y, self.rowh = 0, self.y + self.rowh, 0
        p = {"type": "row", "title": title, "collapsed": False, "panels": []}
        if repeat:
            p["repeat"] = repeat
        self.add(p, 24, 1)
        self.x, self.y, self.rowh = 0, self.y + 1, 0


def t(expr, legend="", ref="A", ds=RAW, instant=False, fmt=None, interval=None):
    d = {"refId": ref, "datasource": ds, "expr": expr, "legendFormat": legend or "__auto",
         "range": not instant, "instant": instant}
    if fmt:
        d["format"] = fmt
    if interval:
        d["interval"] = interval
    return d


def panel(kind, title, targets, desc="", unit=None, ds=RAW, defaults=None, overrides=None,
          options=None, transformations=None, **extra):
    fd = {"unit": unit} if unit else {}
    fd.update(defaults or {})
    p = {"type": kind, "title": title, "description": desc, "datasource": ds, "targets": targets,
         "fieldConfig": {"defaults": fd, "overrides": overrides or []}, "options": options or {}}
    if transformations:
        p["transformations"] = transformations
    p.update(extra)
    return p


def ts(title, targets, desc="", unit=None, ds=RAW, minmax=None, overrides=None, bars=False, **extra):
    custom = {"spanNulls": False, "showPoints": "never", "lineWidth": 1, "fillOpacity": 10}
    if bars:
        custom.update({"drawStyle": "bars", "fillOpacity": 80, "stacking": {"mode": "none"}})
    d = {"custom": custom}
    if minmax:
        d["min"], d["max"] = minmax
    return panel("timeseries", title, targets, desc, unit, ds, d, overrides,
                 {"legend": {"displayMode": "table", "placement": "bottom", "calcs": ["mean", "max"]},
                  "tooltip": {"mode": "multi", "sort": "desc"}}, **extra)


def stat(title, expr, desc="", unit=None, ds=RAW, steps=None, color_mode="value", noValue=None, mappings=None):
    d = {"thresholds": {"mode": "absolute", "steps": steps or [{"color": "green", "value": None}]},
         "color": {"mode": "thresholds"}}
    if noValue is not None:
        d["noValue"] = noValue
    if mappings:
        d["mappings"] = mappings
    return panel("stat", title, [t(expr, instant=True, ds=ds)], desc, unit, ds, d,
                 options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                          "colorMode": color_mode, "graphMode": "none", "textMode": "auto"})


def table(title, targets, rename, desc="", ds=RAW, overrides=None, noValue=None, hide=None):
    """targets are instant table queries merged into one row per series key."""
    excl = {"Time": True}
    for h in hide or []:
        excl[h] = True
    d = {"noValue": noValue} if noValue is not None else {}
    return panel("table", title, targets, desc, None, ds, d, overrides,
                 {"showHeader": True, "cellHeight": "sm"},
                 [{"id": "merge", "options": {}},
                  {"id": "organize", "options": {"excludeByName": excl, "renameByName": rename}}])


def unit_override(name, unit):
    return {"matcher": {"id": "byName", "options": name}, "properties": [{"id": "unit", "value": unit}]}


def qvar(name, label, query, ds=RAW):
    return {"type": "query", "name": name, "label": label, "datasource": ds, "definition": query,
            "query": {"qryType": 1, "query": query, "refId": "PrometheusVariableQueryEditor-VariableQuery"},
            "refresh": 2, "sort": 1, "multi": True, "includeAll": True,
            "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
            "options": [], "regex": "", "hide": 0}


def dashboard(uid, title, desc, lay, variables, time_from="now-24h", timezone="browser", refresh="1m"):
    return {"uid": uid, "title": title, "description": desc, "tags": TAGS, "editable": True,
            "schemaVersion": 39, "version": 1, "graphTooltip": 1, "timezone": timezone,
            "time": {"from": time_from, "to": "now"}, "refresh": refresh,
            "annotations": {"list": []}, "links": LINKS,
            "templating": {"list": variables}, "panels": lay.panels}


GREEN_RED = [{"color": "green", "value": None}, {"color": "red", "value": 1}]
GREEN_ORANGE = [{"color": "green", "value": None}, {"color": "orange", "value": 1}]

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
MEM_TOTAL = f"{M_FB_CAP}{{{F}}}"
FB_PCT = f"{M_FB_USED}{{{F}}} / {M_FB_CAP}{{{F}}}"
POWER_PCT = f"{M_POWER}{{{F}}} / {M_POWER_LIMIT}{{{F}}}"
OFF_BY_DEFAULT = "n/a = the counter is not exported (it is commented out in the default dcgm-exporter counters)."
LIMIT_OVR = [unit_override("Memory total", "bytes"), unit_override("Power limit", "watt"),
             unit_override("Slowdown temp", "celsius")]
LIMIT_NAMES = {"Value #A": "Memory total", "Value #B": "Power limit", "Value #C": "Slowdown temp"}


def limit_targets(by):
    return [t(f"max by ({by}) ({MEM_TOTAL})", ref="A", instant=True, fmt="table"),
            t(f"max by ({by}) ({M_POWER_LIMIT}{{{F}}})", ref="B", instant=True, fmt="table"),
            t(f"max by ({by}) ({M_SLOWDOWN}{{{F}}})", ref="C", instant=True, fmt="table")]


def hardware():
    L = Layout()
    L.row("GPUs")
    L.add(table("GPU list and limits (from DCGM, per GPU)", limit_targets(GPU_KEY),
                dict({HOST: "Node", "modelName": "Model", "pci_bus_id": "PCI bus", "gpu": "GPU"}, **LIMIT_NAMES),
                desc="Limits come from each GPU's own DCGM fields. Memory total = DCGM_FI_DEV_FB_CAPACITY_BYTES. "
                     + OFF_BY_DEFAULT, noValue="n/a", overrides=LIMIT_OVR), 24, 8)
    L.add(ts("Framebuffer used (% of capacity)", [t(FB_PCT, LEG)], unit="percentunit", minmax=(0, 1)), 12, 8)
    L.add(ts("Power draw (% of power limit)", [t(POWER_PCT, LEG)],
             desc="Needs DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS. " + OFF_BY_DEFAULT,
             unit="percentunit", minmax=(0, None)), 12, 8)
    L.add(ts("Power draw (W)", [t(f"{M_POWER}{{{F}}}", LEG)], unit="watt"), 12, 8)
    L.add(ts("Temperature headroom to slowdown", [t(f"{M_SLOWDOWN}{{{F}}} - {M_TEMP}{{{F}}}", LEG)],
             desc="Slowdown temperature reported by the GPU minus current temperature. Near zero means thermal "
                  "throttling. Needs DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS. " + OFF_BY_DEFAULT, unit="celsius"), 12, 8)
    L.add(ts("GPU temperature", [t(f"{M_TEMP}{{{F}}}", LEG)], unit="celsius"), 12, 8)
    L.add(ts("GPU_UTIL (coarse, not the busy measure)", [t(f"{M_UTIL}{{{F}}}", LEG)],
             desc="DCGM_FI_DEV_GPU_UTIL_RATIO is a coarse 'any kernel running' signal. The busy measure used for "
                  "budgets is GR_ENGINE_UTIL_RATIO, on the GPU by model dashboard.", unit="percentunit", minmax=(0, 1)), 12, 8)
    L.row("Nodes")
    L.add(table("Node capacity", [
        t('max by (node) (kube_node_status_capacity{resource="cpu", node=~"$node"})', ref="A", instant=True, fmt="table"),
        t('max by (node) (kube_node_status_capacity{resource="memory", node=~"$node"})', ref="B", instant=True, fmt="table"),
        t('max by (node) (kube_node_status_capacity{resource="nvidia_com_gpu", node=~"$node"})', ref="C", instant=True, fmt="table"),
        t('max by (node) (kube_node_status_allocatable{resource="nvidia_com_gpu", node=~"$node"})', ref="D", instant=True, fmt="table"),
    ], {"node": "Node", "Value #A": "CPU cores", "Value #B": "Memory", "Value #C": "GPUs (capacity)",
        "Value #D": "GPUs (allocatable)"}, overrides=[unit_override("Memory", "bytes")]), 24, 6)
    L.add(ts("Node CPU busy", [t('1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle", instance=~"$node"}[$__rate_interval]))', "{{instance}}")],
             unit="percentunit", minmax=(0, 1)), 12, 8)
    L.add(ts("Node memory used", [t('1 - node_memory_MemAvailable_bytes{instance=~"$node"} / node_memory_MemTotal_bytes{instance=~"$node"}', "{{instance}}")],
             unit="percentunit", minmax=(0, 1)), 12, 8)
    return dashboard("gpu-hardware", "GPU hardware and nodes",
                     "Per-GPU and per-node hardware health. Models, nodes and GPUs come from the data.", L, GPU_VARS)


def gpu_by_model():
    L = Layout()
    L.row("$model", repeat="model")
    L.add(stat("GPUs", f"count({M_UTIL}{{{F}}})"), 4, 4)
    L.add(stat("Busy (avg)", f"avg(max by (UUID) (gpu:busy:ratio{{{F}}}))", BUSY_DESC, "percentunit"), 5, 4)
    L.add(stat("Degraded GPUs (busy from GPU_UTIL)", f'count(max by (UUID) (gpu:busy:ratio{{{F}, degraded="true"}})) or vector(0)',
               "GPUs whose busy number falls back to GPU_UTIL because profiling fields are missing. Not the real busy measure.",
               steps=GREEN_ORANGE, color_mode="background"), 5, 4)
    L.add(stat("Efficiency, SM active (avg)", f"avg(gpu:efficiency:ratio{{{F}}})", EFF_DESC, "percentunit",
               steps=[{"color": "blue", "value": None}]), 5, 4)
    L.add(stat("Memory per GPU", f"max({MEM_TOTAL})", "DCGM_FI_DEV_FB_CAPACITY_BYTES.", "bytes",
               steps=[{"color": "text", "value": None}]), 5, 4)
    L.add(table("Limits for this model (from DCGM)", limit_targets("modelName"), dict({"modelName": "Model"}, **LIMIT_NAMES),
                desc="Highest value reported by any GPU of this model. " + OFF_BY_DEFAULT, noValue="n/a",
                overrides=LIMIT_OVR), 24, 4)
    L.add(ts("Busy per GPU", [t(f"max by ({HOST}, UUID, degraded) (gpu:busy:ratio{{{F}}})",
                                f"{{{{{HOST}}}}} {{{{UUID}}}} degraded={{{{degraded}}}}")],
             BUSY_DESC, "percentunit", minmax=(0, 1), overrides=[DEGRADED_OVR]), 12, 8)
    L.add(ts("Efficiency per GPU (SM active)", [t(f"gpu:efficiency:ratio{{{F}}}", LEG)],
             EFF_DESC, "percentunit", minmax=(0, 1)), 12, 8)
    L.add(ts("Framebuffer used (% of capacity)", [t(FB_PCT, LEG)], unit="percentunit", minmax=(0, 1)), 12, 8)
    L.add(ts("Power draw (% of power limit)", [t(POWER_PCT, LEG)], OFF_BY_DEFAULT, "percentunit", minmax=(0, None)), 12, 8)
    return dashboard("gpu-by-model", "GPU by model",
                     "One row per GPU model found in the data (repeated on the model variable), with per-model limits.",
                     L, GPU_VARS)


def inventory():
    L = Layout()
    sel = 'label_nvidia_com_gpu_count!="", label_nvidia_com_gpu_product=~"$product", node=~"$node"'
    dcgm_nodes = f'label_replace({M_UTIL}, "node", "$1", "{HOST}", "(.*)")'
    missing = f"kube_node_labels{{{sel}}} unless on(node) {dcgm_nodes}"
    L.add(stat("GPU nodes", f"count(kube_node_labels{{{sel}}})"), 6, 4)
    L.add(stat("GPUs (node capacity)", 'sum(kube_node_status_capacity{resource="nvidia_com_gpu", node=~"$node"})'), 6, 4)
    L.add(stat("GPUs reporting DCGM", f'count({M_UTIL}{{{HOST}=~"$node"}})'), 6, 4)
    L.add(stat("GPU nodes without DCGM data", f"count({missing}) or vector(0)",
               "Nodes labelled with GPUs by GPU feature discovery that have no DCGM series.",
               steps=GREEN_RED, color_mode="background"), 6, 4)
    L.add(table("GPU nodes", [
        t(f"max by (node, label_nvidia_com_gpu_product, label_nvidia_com_gpu_count, label_nvidia_com_gpu_memory, "
          f"label_node_kubernetes_io_instance_type) (kube_node_labels{{{sel}}})", ref="A", instant=True, fmt="table"),
        t(f'count by (node) (label_replace({M_UTIL}{{{HOST}=~"$node"}}, "node", "$1", "{HOST}", "(.*)"))', ref="B", instant=True, fmt="table"),
        t('sum by (node) (kube_node_status_allocatable{resource="nvidia_com_gpu", node=~"$node"})', ref="C", instant=True, fmt="table"),
    ], {"node": "Node", "label_nvidia_com_gpu_product": "GPU model (node label)", "label_nvidia_com_gpu_count": "GPU count",
        "label_nvidia_com_gpu_memory": "GPU memory (MiB)", "label_node_kubernetes_io_instance_type": "Instance type",
        "Value #B": "GPUs reporting DCGM", "Value #C": "GPUs allocatable"},
        desc="Every node labelled by GPU feature discovery. 'NO DCGM DATA' = GPUs present but no DCGM series.",
        hide=["Value #A"],
        overrides=[{"matcher": {"id": "byName", "options": "GPUs reporting DCGM"},
                    "properties": [{"id": "noValue", "value": "NO DCGM DATA"},
                                   {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                   {"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}]}]), 24, 10)
    L.add(table("GPU nodes without DCGM data", [t(missing, ref="A", instant=True, fmt="table")],
                {"node": "Node", "label_nvidia_com_gpu_product": "GPU model (node label)", "label_nvidia_com_gpu_count": "GPU count"},
                desc="Empty table = every GPU node exports DCGM data.", hide=["Value", "__name__"]), 24, 6)
    variables = [
        qvar("product", "GPU model (node label)", 'label_values(kube_node_labels{label_nvidia_com_gpu_count!=""}, label_nvidia_com_gpu_product)'),
        qvar("node", "Node", 'label_values(kube_node_labels{label_nvidia_com_gpu_count!="", label_nvidia_com_gpu_product=~"$product"}, node)'),
    ]
    return dashboard("gpu-inventory", "GPU node inventory",
                     "Every GPU node from node labels, and nodes that have GPUs but no DCGM data.", L, variables, refresh="5m")


# ---------- finalized (_v1, prometheus-agg) ----------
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
COVERAGE_DESC = "Share of each hour in which Prometheus A collected GPU data; an hour is complete at 59/60 or more."


def fin(m, sel='client=~"$client"'):
    """value of the hour ending at T, complete hours only (incomplete hours become gaps)."""
    name = m if m in ("efficiency", "busy_hours_degraded") else m + "_hours"
    return f"({hour(f'client:gpu_{name}_v1:1h{{{sel}}}')} and on(client) ({hour(COMPLETE)} == 1))"


def total(m, sel='client=~"$client"', by="client"):
    agg = f"sum by ({by})" if by else "sum"
    return f"{agg} (sum_over_time({fin(m, sel)}[$__range:1h]))"


def daily(m):
    return f"sum by (client) (sum_over_time({fin(m)}[1d:1h] offset $tz))"


def missing_hours(rng):
    """wall-clock hours minus hours whose heartbeat shows complete collection (same 59/60 rule as
    client:gpu_hour_complete_v1:1h): an hour with no heartbeat at all counts as missing, an idle hour does not."""
    return (f"count_over_time(vector(1)[{rng}:1h]) - "
            f"(count_over_time(({HEARTBEAT_H} >= 59 / 60)[{rng}:1h]) or vector(0))")


GPUH = "suffix: GPU-h"
UNATT = 'client="unattributed"'
NO_FIN = "no finalized data"
MISSING_DESC = ("Hours in the range in which collection was incomplete: Prometheus A was unavailable for more "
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


def clients():
    L = Layout()
    unatt = total("allocated", UNATT, by=None)
    all_alloc = total("allocated", "", by=None)
    unatt_or_zero = f"({unatt} or 0 * {all_alloc})"  # 0 only when finalized data exists
    L.row("Selected range (finalized, complete hours only)")
    L.add(table("Per client totals", [
        t(total("allocated"), ref="A", ds=AGG, instant=True, fmt="table"),
        t(total("busy"), ref="B", ds=AGG, instant=True, fmt="table"),
        t(total("busy_hours_degraded"), ref="G", ds=AGG, instant=True, fmt="table"),
        t(total("idle"), ref="C", ds=AGG, instant=True, fmt="table"),
        t(f'{total("busy")} / {total("allocated")}', ref="D", ds=AGG, instant=True, fmt="table"),
        t(f"avg by (client) (avg_over_time({fin('efficiency')}[$__range:1h]))", ref="E", ds=AGG, instant=True, fmt="table"),
        t(f"sum by (client) (count_over_time(({hour(COMPLETE_CLIENT)} == 0)[$__range:1h]))",
          ref="F", ds=AGG, instant=True, fmt="table"),
        t(f"avg by (client) (avg_over_time({hour(COVERAGE_CLIENT)}[$__range:1h]))", ref="H", ds=AGG, instant=True, fmt="table"),
    ], {"client": "Client", "Value #A": "Allocated", "Value #B": "Busy", "Value #C": "Idle", "Value #D": "Busy share",
        "Value #E": "Efficiency (SM active)", "Value #F": "Hours marked incomplete (excluded)",
        "Value #G": "Busy, DEGRADED part (GPU_UTIL)", "Value #H": "Coverage (avg)"},
        desc="Busy = GR_ENGINE_UTIL_RATIO; idle = allocated minus busy. " + EFF_DESC +
             " Client 'unattributed' = no label and no requester.",
        ds=AGG, noValue="0",
        overrides=[unit_override(n, GPUH) for n in ("Allocated", "Busy", "Idle", "Busy, DEGRADED part (GPU_UTIL)")] +
                  [unit_override(n, "percentunit") for n in ("Busy share", "Efficiency (SM active)", "Coverage (avg)")] +
                  [{"matcher": {"id": "byName", "options": "Busy, DEGRADED part (GPU_UTIL)"},
                    "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}},
                                   {"id": "color", "value": {"mode": "fixed", "fixedColor": "orange"}}]}]), 24, 8)
    L.add(stat("Unattributed share of allocated GPU-hours", f"{unatt_or_zero} / {all_alloc}",
               "Share of all allocated GPU-hours in the range (all clients) that has no client.", "percentunit", AGG,
               steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.05}], noValue=NO_FIN), 6, 4)
    L.add(stat("Unattributed GPU-hours", unatt_or_zero,
               "Allocated GPU-hours of namespaces with no client label and no requester.", GPUH, AGG,
               steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.01}], noValue=NO_FIN), 6, 4)
    L.add(stat("Hours without complete data", missing_hours("$__range"), MISSING_DESC, None, AGG,
               steps=GREEN_RED, color_mode="background"), 6, 4)
    L.add(stat("Collection coverage (avg)", f"avg_over_time({COVERAGE_H}[$__range:1h])",
               COVERAGE_DESC + " Hours with no sample are not in this average; see the stat on the left.", "percentunit", AGG,
               steps=[{"color": "red", "value": None}, {"color": "orange", "value": 0.95}, {"color": "green", "value": 59 / 60}],
               noValue=NO_FIN), 6, 4)
    L.row("Daily (day boundary = $tz)")
    daily_kw = {"interval": "1d", "maxDataPoints": 400}
    L.add(ts("Allocated vs busy GPU-hours per day", [
        t(daily("allocated"), "{{client}} allocated", "A", AGG, interval="1d"),
        t(daily("busy"), "{{client}} busy", "B", AGG, interval="1d"),
        t(daily("busy_hours_degraded"), "{{client}} busy DEGRADED (GPU_UTIL)", "C", AGG, interval="1d")],
        DAILY_DESC + " DEGRADED = the part of busy hours that rests on the GPU_UTIL fallback.", GPUH, AGG, bars=True,
        overrides=[DEGRADED_LIVE_OVR], **daily_kw), 24, 9)
    L.add(ts("Idle GPU-hours per day", [t(daily("idle"), "{{client}}", ds=AGG, interval="1d")],
             "Idle = allocated minus busy. " + DAILY_DESC, GPUH, AGG, bars=True, **daily_kw), 12, 8)
    L.add(ts("Busy share of allocated per day", [t(f'{daily("busy")} / {daily("allocated")}', "{{client}}", ds=AGG, interval="1d")],
             DAILY_DESC, "percentunit", AGG, minmax=(0, 1), **daily_kw), 12, 8)
    L.row("Hourly trend (UTC hours; gaps = missing or incomplete hours)")
    L.add(ts("Allocated and busy GPU-hours per hour", [
        t(f"sum by (client) {fin('allocated')}", "{{client}} allocated", "A", AGG, interval="1h"),
        t(f"sum by (client) {fin('busy')}", "{{client}} busy", "B", AGG, interval="1h"),
        t(f"sum by (client) {fin('busy_hours_degraded')}", "{{client}} busy DEGRADED (GPU_UTIL)", "C", AGG, interval="1h")],
        HOURLY_DESC, GPUH, AGG, overrides=[DEGRADED_LIVE_OVR], **HOURLY), 24, 8)
    L.add(panel("state-timeline", "Hour completeness", [t(COMPLETE_H, "finalized hour", ds=AGG, interval="1h")],
                MISSING_DESC + " Empty = no finalized value written for that hour.", None, AGG,
                {"mappings": [{"type": "value", "options": {"0": {"text": "INCOMPLETE", "color": "red"},
                                                            "1": {"text": "complete", "color": "green"}}}],
                 "color": {"mode": "thresholds"},
                 "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}]}},
                options={"showValue": "never", "mergeValues": True, "legend": {"showLegend": False}}, **HOURLY), 24, 4)
    L.add(ts("Collection coverage per hour", [t(COVERAGE_H, "coverage", ds=AGG, interval="1h")],
             COVERAGE_DESC + " " + HOURLY_DESC, "percentunit", AGG, minmax=(0, 1), **HOURLY), 24, 6)
    L.add(ts("Efficiency per hour (SM active)", [t(f"avg by (client) {fin('efficiency')}", "{{client}}", ds=AGG, interval="1h")],
             EFF_DESC + " " + HOURLY_DESC, "percentunit", AGG, minmax=(0, 1), **HOURLY), 24, 8)
    L.row("Live (prometheus-raw)")
    L.add(ts("Allocated GPUs now per client", [t('sum by (client) (client:gpu_allocated:count{client=~"$client"})', "{{client}}")],
             "GPU requests of running pods (a shared GPU counts once, split between its pods).", "none"), 12, 8)
    L.add(ts("Busy GPUs now per client", [
        t('sum by (client) (client:gpu_busy:sum{client=~"$client"})', "{{client}}", "A"),
        t('sum by (client) (gpu:busy:ratio{degraded="true"} * ignoring (degraded, client, workload_type) '
          'group_left (client, workload_type) gpu:allocated:share{client=~"$client"})',
          "{{client}} DEGRADED (from GPU_UTIL)", "B")],
        "Busy ratio summed over each client's allocated GPUs (busy-GPU equivalents). " + BUSY_DESC +
        " The DEGRADED series is the part of the total that comes from the fallback.", "none",
        overrides=[DEGRADED_LIVE_OVR]), 12, 8)
    pie = {"pieType": "pie", "legend": {"displayMode": "table", "placement": "right", "values": ["value", "percent"]},
           "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}
    L.add(panel("piechart", "Namespaces by attribution source (live)",
                [t("count by (attribution_source) (namespace:client:info)", "{{attribution_source}}", instant=True)],
                "label = namespace label 'client'; requester = openshift.io/requester annotation; none = unattributed.",
                options=pie), 8, 8)
    L.add(panel("piechart", "Allocated GPUs by workload type (live)",
                [t('sum by (workload_type) (client:gpu_allocated:count{client=~"$client"})', "{{workload_type}}", instant=True)],
                options=pie), 8, 8)
    L.add(stat("Unattributed GPUs allocated now", f"sum(client:gpu_allocated:count{{{UNATT}}}) or vector(0)",
               "Always shown, whatever the client filter.", steps=GREEN_ORANGE, color_mode="background"), 8, 8)
    variables = [qvar("client", "Client", "label_values(client:gpu_allocated_hours_v1:1h, client)", ds=AGG), tz_var()]
    return dashboard("gpu-clients", "GPU client accountability",
                     "Per client busy vs allocated GPU-hours, idle hours, trend and attribution. History from finalized "
                     "_v1 series (prometheus-agg, 180 days); live from prometheus-raw.",
                     L, variables, time_from="now-30d", timezone="utc", refresh="5m")


def overview():
    L = Layout()
    L.row("Fleet, finalized (selected range, complete hours only)")
    txt = [{"color": "text", "value": None}]
    L.add(stat("Idle GPU-hours", total("idle", "", by=None), "Allocated minus busy.", GPUH, AGG, txt, noValue=NO_FIN), 6, 4)
    L.add(stat("Allocated GPU-hours", total("allocated", "", by=None), "", GPUH, AGG, txt, noValue=NO_FIN), 6, 4)
    L.add(stat("Busy share of allocated", f'{total("busy", "", by=None)} / {total("allocated", "", by=None)}', BUSY_DESC,
               "percentunit", AGG, txt, noValue=NO_FIN), 6, 4)
    L.add(stat("Hours without complete data", missing_hours("$__range"), MISSING_DESC, None, AGG,
               steps=GREEN_RED, color_mode="background"), 6, 4)
    L.add(panel("bargauge", "Top 10 idle clients (GPU-hours)",
                [t(f'topk(10, {total("idle", "")})', "{{client}}", ds=AGG, instant=True)],
                "Includes client 'unattributed'.", GPUH, AGG,
                options={"orientation": "horizontal", "displayMode": "basic", "showUnfilled": True,
                         "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}), 12, 9)
    L.add(ts("Fleet busy and idle GPU-hours per hour", [
        t(f"sum({fin('busy', '')})", "busy", "A", AGG, interval="1h"),
        t(f"sum({fin('idle', '')})", "idle", "B", AGG, interval="1h")], HOURLY_DESC, GPUH, AGG, **HOURLY), 12, 9)
    L.row("Now (live)")
    L.add(stat("Allocated GPUs", "sum(client:gpu_allocated:count) or vector(0)"), 6, 4)
    L.add(stat("Fleet busy (avg over all GPUs)", "avg(max by (UUID) (gpu:busy:ratio))", BUSY_DESC, "percentunit"), 6, 4)
    L.add(stat("Degraded GPUs (busy from GPU_UTIL)", 'count(max by (UUID) (gpu:busy:ratio{degraded="true"})) or vector(0)',
               "Busy for these GPUs is the GPU_UTIL fallback, not the real measure.", steps=GREEN_ORANGE,
               color_mode="background"), 6, 4)
    L.add(stat("Unattributed GPUs allocated", f"sum(client:gpu_allocated:count{{{UNATT}}}) or vector(0)",
               steps=GREEN_ORANGE, color_mode="background"), 6, 4)
    L.row("Failing components")
    L.add(stat("Scrape targets down (prometheus-raw)", "count(up == 0) or vector(0)", steps=GREEN_RED,
               color_mode="background"), 6, 4)
    L.add(stat("Scrape targets down (prometheus-agg)", "count(up == 0) or vector(0)", "Federation from prometheus-raw.",
               ds=AGG, steps=GREEN_RED, color_mode="background"), 6, 4)
    # one finalized sample per hour: look back a day so a stopped series turns orange, then red,
    # and shows the 1-day sentinel (red, labelled) instead of "No data" once it is older.
    L.add(stat("Age of newest finalized hour", f"time() - max(max_over_time(timestamp({HEARTBEAT})[1d:1m])) or vector(86400)",
               "Normally under 1h. Grows past 2 hours when recording or remote write stops.", "s", AGG,
               steps=[{"color": "green", "value": None}, {"color": "orange", "value": 7200}, {"color": "red", "value": 10800}],
               color_mode="background", noValue="NO FINALIZED DATA",
               mappings=[{"type": "range", "options": {"from": 86400, "to": None,
                                                       "result": {"text": "none in 24h", "color": "red"}}}]), 6, 4)
    L.add(stat("Hours without complete data (last 24h)", missing_hours("1d"), MISSING_DESC, None, AGG,
               steps=GREEN_RED, color_mode="background"), 6, 4)
    L.add(table("Targets down (prometheus-raw)", [t("up == 0", ref="A", instant=True, fmt="table")],
                {"job": "Job", "instance": "Instance", "namespace": "Namespace"},
                desc="Empty = all targets up. GPU nodes without DCGM data: see the GPU node inventory dashboard.",
                hide=["Value", "__name__"]), 24, 6)
    return dashboard("gpu-overview", "GPU overview",
                     "Fleet idle GPU-hours, top idle clients, live state and failing components.", L, [],
                     time_from="now-7d", refresh="5m")


BUILDERS = {"hardware": hardware, "gpu-by-model": gpu_by_model, "inventory": inventory,
            "clients": clients, "overview": overview}

if __name__ == "__main__":
    out = sys.argv[1]
    for name in sys.argv[2:] or BUILDERS:
        with open(os.path.join(out, name + ".json"), "w") as fh:
            json.dump(BUILDERS[name](), fh, indent=2)
            fh.write("\n")

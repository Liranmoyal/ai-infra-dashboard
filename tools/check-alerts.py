#!/usr/bin/env python3
"""Fail when an alert in rules/*.rules.yaml lacks severity, layer, summary, description or dashboard,
or when a finalized `_v1`/`_v2` recording rule lacks the `minute() == 0` gate or would not pass Prometheus B's
remote-write keep regex (prometheus-raw.yml), so it would be written every minute or never reach B.

Reads the simple layout of our rule files line by line (no YAML library on the build hosts).
"""
import glob
import os
import re
import sys

LAYERS = {"hardware", "platform", "scheduling", "workload", "serving", "accounting", "monitoring"}
NEEDED = ("severity", "layer", "summary", "description", "dashboard")


def alerts(path):
    """(name, {key: value}) per alert block."""
    name, keys = None, {}
    for line in open(path):
        m = re.match(r"^\s+- (alert|record): (\S+)", line)
        if m:
            if name:
                yield name, keys
            name, keys = (m.group(2), {}) if m.group(1) == "alert" else (None, {})
            continue
        k = re.match(r"^\s+(\w+): (.+)$", line)
        if name and k:
            keys[k.group(1)] = k.group(2).strip()
    if name:
        yield name, keys


def v1_problems(path, keep):
    """Problems of the finalized (_v1, _v2) recording rules in one rule file."""
    out, name, expr = [], None, []
    for line in open(path).read().split("\n") + ["  - record: END"]:
        m = re.match(r"^\s+- (alert|record): (\S+)", line)
        if m:
            if name and re.search(r"_v\d+:", name):
                if not re.search(r"minute\(\)\s*==\s*0", "\n".join(expr)):
                    out.append(f"{os.path.basename(path)}: {name} lacks the minute() == 0 gate")
                if not keep.fullmatch(name):
                    out.append(f"{os.path.basename(path)}: {name} does not match B's keep regex {keep.pattern}")
            name, expr = (m.group(2), []) if m.group(1) == "record" else (None, [])
        elif name and not line.lstrip().startswith("#"):
            expr.append(line)
    return out


def keep_regex(root):
    """The write_relabel_configs keep regex of the remote write to Prometheus B."""
    text = open(os.path.join(root, "manifests", "base", "config", "prometheus-raw.yml")).read()
    m = re.search(r"write_relabel_configs:.*?regex:\s*(\S+)", text, re.S)
    assert m, "no write_relabel_configs regex in prometheus-raw.yml"
    return re.compile(m.group(1))


def main():
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    bad, count = [], 0
    for path in sorted(glob.glob(os.path.join(root, "rules", "*.rules.yaml")) +
                       glob.glob(os.path.join(root, "rules", "agg", "*.rules.yaml"))):
        for name, keys in alerts(path):
            count += 1
            missing = [k for k in NEEDED if k not in keys]
            if missing:
                bad.append(f"{os.path.basename(path)}: {name} lacks {', '.join(missing)}")
            elif keys["layer"] not in LAYERS:
                bad.append(f"{os.path.basename(path)}: {name} has unknown layer {keys['layer']}")
    assert count, "no alerts found"
    keep = keep_regex(root)
    v1 = 0
    for path in sorted(glob.glob(os.path.join(root, "rules", "*.rules.yaml"))):
        v1 += open(path).read().count("_v1:1h\n")
        bad += v1_problems(path, keep)
    assert v1, "no _v1 recording rules found"
    if bad:
        sys.exit("\n".join(bad))
    print(f"{count} alerts have severity, layer, summary, description and dashboard; "
          f"_v1/_v2 rules are gated on minute() == 0 and match {keep.pattern}")


if __name__ == "__main__":
    main()

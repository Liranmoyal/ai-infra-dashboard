#!/usr/bin/env python3
"""Fail when an alert in rules/*.rules.yaml lacks severity, layer, summary, description or dashboard.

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
    if bad:
        sys.exit("\n".join(bad))
    print(f"{count} alerts have severity, layer, summary, description and dashboard")


if __name__ == "__main__":
    main()

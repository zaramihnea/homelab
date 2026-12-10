#!/usr/bin/env python3
"""Print every container image used in render.py output and in manifests/, one per line.

usage: images.py <dir> [<dir> ...]
"""
import pathlib
import sys

import yaml

yaml.SafeLoader.add_constructor("tag:yaml.org,2002:value", yaml.SafeLoader.construct_scalar)
OPERATOR_KINDS = {"Prometheus", "PrometheusAgent", "Alertmanager", "ThanosRuler"}


def walk(node, found):
    if isinstance(node, dict):
        for key in ("containers", "initContainers", "ephemeralContainers"):
            for c in node.get(key) or []:
                if isinstance(c, dict) and isinstance(c.get("image"), str):
                    found.add(c["image"])
        for v in node.values():
            walk(v, found)
    elif isinstance(node, list):
        for v in node:
            walk(v, found)


found = set()
for d in sys.argv[1:]:
    for f in pathlib.Path(d).rglob("*.y*ml"):
        for doc in yaml.safe_load_all(f.read_text()):
            if not isinstance(doc, dict) or doc.get("kind") == "CustomResourceDefinition":
                continue
            walk(doc, found)
            # prometheus-operator builds these pods itself from spec.image
            if doc.get("kind") in OPERATOR_KINDS and isinstance((doc.get("spec") or {}).get("image"), str):
                found.add(doc["spec"]["image"])
print("\n".join(sorted(found)))

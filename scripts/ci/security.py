#!/usr/bin/env python3
"""Turn Trivy JSON reports into Markdown.

usage:
  security.py config <base.json> <head.json>   misconfigurations the PR adds (head minus base)
  security.py images <dir>                     HIGH/CRITICAL CVEs per image, one trivy JSON per image in <dir>
"""
import json
import pathlib
import sys


def warn(title, msg):
    """GitHub Actions warning annotation: shows on the check run, never fails it."""
    print(f"::warning title={title}::{msg}", file=sys.stderr)


def misconfigs(path):
    out = {}
    for r in json.loads(pathlib.Path(path).read_text()).get("Results") or []:
        for m in r.get("Misconfigurations") or []:
            # Key on rule + message, not line numbers: those move whenever anything above changes.
            out[(r["Target"], m["ID"], m.get("Message", ""))] = (m["Severity"], m["Title"])
    return out


def config(base, head):
    old = misconfigs(base)
    new = {k: v for k, v in misconfigs(head).items() if k not in old}
    print("### New Trivy misconfigurations\n")
    if not new:
        print("None. This PR adds no HIGH/CRITICAL misconfiguration.")
        return
    print("Findings present in this PR's render but not in `main`'s. Informational, not blocking.\n")
    print("| Severity | Rule | File | Detail |\n|---|---|---|---|")
    for (target, rule, msg), (sev, title) in sorted(new.items(), key=lambda kv: (kv[1][0] != "CRITICAL", kv[0])):
        warn(f"Trivy {sev} {rule}", f"{target}: {msg}")
        print(f"| {sev} | [{rule}](https://avd.aquasec.com/misconfig/{rule.lower()}) {title} | {target} | {msg.replace('|', '/')} |")


def images(d):
    rows = []
    for f in sorted(pathlib.Path(d).glob("*.json")):
        rep = json.loads(f.read_text())
        vulns = [v for r in rep.get("Results") or [] for v in r.get("Vulnerabilities") or []]
        crit = sorted({v["VulnerabilityID"] for v in vulns if v["Severity"] == "CRITICAL"})
        high = {v["VulnerabilityID"] for v in vulns if v["Severity"] == "HIGH"}
        rows.append((rep.get("ArtifactName", f.stem), len(crit), len(high), crit))
    failed_file = pathlib.Path(d) / "failed.txt"
    failed = failed_file.read_text().split() if failed_file.exists() else []
    if not rows and not failed:
        print("No images scanned.")
        return
    print("HIGH/CRITICAL CVEs that have a fixed version upstream (unfixed ones are hidden).\n")
    print("| Image | Critical | High | Critical CVEs |\n|---|---|---|---|")
    for name, c, h, ids in sorted(rows, key=lambda r: (-r[1], -r[2], r[0])):
        shown = ", ".join(f"[{i}](https://avd.aquasec.com/nvd/{i.lower()})" for i in ids[:5]) + (" …" if len(ids) > 5 else "")
        print(f"| `{name}` | {c} | {h} | {shown} |")
        if c or h:
            warn("Trivy CVEs", f"{name}: {c} critical, {h} high (fixable)")
    for name in failed:
        print(f"| `{name}` | ? | ? | scan failed, see the workflow log |")


if __name__ == "__main__":
    {"config": lambda: config(*sys.argv[2:4]), "images": lambda: images(sys.argv[2])}[sys.argv[1]]()

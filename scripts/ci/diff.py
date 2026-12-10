#!/usr/bin/env python3
"""Compare two render.py outputs per resource and write a Markdown PR comment.

usage: diff.py <base-dir> <head-dir> <comment.md> <full.diff>

The comment lists added/removed/changed resources per app with a unified diff
for each changed one. CRD bodies are huge and rarely worth reading line by line,
so they are only listed. Everything is also written uncut to <full.diff>.
"""
import difflib
import pathlib
import sys

import yaml

MAX_COMMENT = 50_000  # GitHub's limit is 65,536; leave room for the Trivy sections
MARKER = "<!-- rendered-diff -->"
# Some CRDs contain a bare `=` scalar, which PyYAML reads as the obsolete !!value tag.
yaml.SafeLoader.add_constructor("tag:yaml.org,2002:value", yaml.SafeLoader.construct_scalar)


# Labels every chart bumps on every resource; they hide the real changes.
NOISY_LABELS = {"helm.sh/chart", "chart", "app.kubernetes.io/version"}


def strip_noise(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "labels" and isinstance(v, dict):
                for label in NOISY_LABELS & v.keys():
                    del v[label]
            strip_noise(v)
    elif isinstance(node, list):
        for v in node:
            strip_noise(v)


def load(d):
    res = {}
    for f in sorted(pathlib.Path(d).glob("*.yaml")):
        for doc in yaml.safe_load_all(f.read_text()):
            if not isinstance(doc, dict) or "kind" not in doc:
                continue
            strip_noise(doc)
            md = doc.get("metadata", {})
            key = (f.stem, doc["kind"], md.get("namespace", ""), md.get("name", ""))
            res[key] = yaml.safe_dump(doc, sort_keys=True, width=200)
    return res


def label(key):
    _, kind, ns, name = key
    return f"{kind} {ns + '/' if ns else ''}{name}"


def main():
    base, head = load(sys.argv[1]), load(sys.argv[2])
    comment_path, full_path = pathlib.Path(sys.argv[3]), pathlib.Path(sys.argv[4])

    apps = {}
    for key in sorted(base.keys() | head.keys()):
        old, new = base.get(key), head.get(key)
        if old == new:
            continue
        diff = "".join(difflib.unified_diff(
            (old or "").splitlines(True), (new or "").splitlines(True),
            f"main/{label(key)}", f"pr/{label(key)}", n=3))
        status = "added" if old is None else "removed" if new is None else "changed"
        apps.setdefault(key[0], []).append((key, status, diff))

    full_path.write_text("".join(d for items in apps.values() for _, _, d in items))

    if not apps:
        comment_path.write_text(f"{MARKER}\n### Rendered diff\n\nNo change to any rendered Helm chart or external source.\n")
        return

    head_md = [MARKER, "### Rendered diff", "",
               "What Argo CD will apply differently after merge (Helm charts and external sources, rendered for both `main` and this PR).", "",
               "| App | Added | Removed | Changed |", "|---|---|---|---|"]
    for app, items in apps.items():
        c = {s: sum(1 for _, st, _ in items if st == s) for s in ("added", "removed", "changed")}
        head_md.append(f"| {app} | {c['added']} | {c['removed']} | {c['changed']} |")
    head_md.append("")

    body, truncated = [], False
    budget = MAX_COMMENT - len("\n".join(head_md)) - 500
    for app, items in apps.items():
        section = [f"<details><summary><b>{app}</b> ({len(items)} resources)</summary>", ""]
        crds = [k for k, _, _ in items if k[1] == "CustomResourceDefinition"]
        if crds:
            section.append("CRDs " + ", ".join(f"{s}: `{k[3]}`" for k, s, _ in items if k[1] == "CustomResourceDefinition") + "\n")
        for key, status, diff in items:
            if key[1] == "CustomResourceDefinition":
                continue
            section += [f"**{status}**: `{label(key)}`", "```diff", diff.rstrip(), "```", ""]
        section.append("</details>")
        text = "\n".join(section)
        if len(text) > budget:
            truncated = True
            body.append(f"<details><summary><b>{app}</b> ({len(items)} resources): too long for a comment, see the workflow artifact</summary></details>")
            budget -= 200
        else:
            body.append(text)
            budget -= len(text)
    if truncated:
        body.append("\nSome diffs were cut. The full diff is in the `rendered-diff` artifact of this run.")
    comment_path.write_text("\n".join(head_md + body) + "\n")


if __name__ == "__main__":
    main()

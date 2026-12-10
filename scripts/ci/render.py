#!/usr/bin/env python3
"""Render every Argo CD Application in argocd/apps/ to plain YAML, the way Argo would.

usage: render.py <repo-root> <out-dir>

Writes <out-dir>/<app>.yaml for each Helm chart source and each external git
source (e.g. the Gateway API CRDs). Sources pointing back at this repo (the root
app, the manifests ApplicationSet) are skipped: their YAML is already in git.

Charts and git checkouts are cached in $RENDER_CACHE (default ~/.cache/homelab-render)
so rendering main and the PR branch back to back downloads each chart once.
"""
import hashlib
import os
import pathlib
import subprocess
import sys

import yaml

THIS_REPO = "github.com/zaramihnea/homelab"
HERE = pathlib.Path(__file__).resolve().parent
CACHE = pathlib.Path(os.environ.get("RENDER_CACHE", pathlib.Path.home() / ".cache/homelab-render"))
# Kept in sync by hand with the cluster (kubectl version / kubectl api-versions).
# Charts use these to decide whether to emit ServiceMonitors, HTTPRoutes, etc.
KUBE_VERSION = "1.36.3"
API_VERSIONS = (HERE / "api-versions.txt").read_text().split()


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, capture_output=True, **kw).stdout


def fetch_chart(repo, chart, version):
    key = hashlib.sha256(f"{repo}|{chart}|{version}".encode()).hexdigest()[:16]
    dest = CACHE / "charts" / key
    if not dest.exists():
        tmp = dest.with_suffix(".tmp")
        run(["rm", "-rf", str(tmp)])
        if repo.startswith("oci://") or "://" not in repo:
            ref = repo if repo.startswith("oci://") else f"oci://{repo}"
            run(["helm", "pull", f"{ref.rstrip('/')}/{chart}", "--version", version, "--untar", "-d", str(tmp)])
        else:
            run(["helm", "pull", chart, "--repo", repo, "--version", version, "--untar", "-d", str(tmp)])
        tmp.rename(dest)
    return dest / chart


def fetch_git(repo, rev):
    key = hashlib.sha256(f"{repo}|{rev}".encode()).hexdigest()[:16]
    dest = CACHE / "git" / key
    if not dest.exists():
        run(["git", "clone", "-q", "--depth", "1", "--branch", rev, repo, str(dest)])
    return dest


def render_helm(src, app, ns, root, values_root):
    helm = src.get("helm", {})
    cmd = [
        "helm", "template", helm.get("releaseName", app),
        str(fetch_chart(src["repoURL"], src["chart"], str(src["targetRevision"]))),
        "--namespace", ns, "--include-crds", "--kube-version", KUBE_VERSION,
    ]
    for v in API_VERSIONS:
        cmd += ["--api-versions", v]
    for f in helm.get("valueFiles", []):
        if f.startswith("$values/"):
            f = str(values_root / f.removeprefix("$values/"))
        cmd += ["-f", f]
    inline = helm.get("valuesObject") or (yaml.safe_load(helm["values"]) if helm.get("values") else None)
    if inline:
        p = root / f".render-inline-{app}.yaml"
        p.write_text(yaml.safe_dump(inline))
        cmd += ["-f", str(p)]
    for p in helm.get("parameters", []):
        cmd += ["--set-string" if p.get("forceString") else "--set", f"{p['name']}={p['value']}"]
    try:
        return run(cmd)
    finally:
        (root / f".render-inline-{app}.yaml").unlink(missing_ok=True)


def render_dir(src):
    base = fetch_git(src["repoURL"], str(src["targetRevision"])) / src.get("path", ".")
    docs = []
    for f in sorted(base.rglob("*.y*ml")):
        if f.suffix in (".yaml", ".yml") and not f.name.startswith("kustomization"):
            docs.append(f"# Source: {f.relative_to(base)}\n{f.read_text().strip()}\n")
    return "---\n".join(docs)


def main():
    root, out = pathlib.Path(sys.argv[1]).resolve(), pathlib.Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    failed = []
    for f in sorted((root / "argocd/apps").glob("*.yaml")):
        doc = yaml.safe_load(f.read_text())
        if doc.get("kind") != "Application":
            continue
        app, spec = doc["metadata"]["name"], doc["spec"]
        ns = spec.get("destination", {}).get("namespace", "default")
        sources = spec.get("sources") or [spec["source"]]
        # A `ref: values` source is this repo; value files under $values come from root.
        rendered = []
        for src in sources:
            if src.get("ref") or THIS_REPO in src["repoURL"]:
                continue
            try:
                rendered.append(render_helm(src, app, ns, root, root) if src.get("chart") else render_dir(src))
            except subprocess.CalledProcessError as e:
                failed.append(app)
                print(f"::error file=argocd/apps/{f.name}::{app}: {e.stderr.strip()}", file=sys.stderr)
        if rendered:
            (out / f"{app}.yaml").write_text("---\n".join(rendered))
            print(f"rendered {app}")
    if failed:
        sys.exit(f"failed to render: {', '.join(failed)}")


if __name__ == "__main__":
    main()

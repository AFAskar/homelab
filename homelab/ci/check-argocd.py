"""Compare the rendered Argo CD resource filters with the pinned release."""

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.request import urlopen

import yaml

MANIFESTS = Path(__file__).resolve().parents[2] / "kubernetes/argocd/manifests"
UPDATE_FILTER = (
    "resource.customizations.ignoreResourceUpdates.discovery.k8s.io_EndpointSlice"
)


def config(manifests):
    (data,) = (
        doc["data"]
        for doc in yaml.safe_load_all(manifests)
        if doc and doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == "argocd-cm"
    )
    return data


def main():
    overlay = yaml.safe_load((MANIFESTS / "kustomization.yaml").read_text())
    resources = overlay["resources"]
    (url,) = (
        item
        for item in resources
        if re.fullmatch(
            r"https://raw\.githubusercontent\.com/argoproj/argo-cd/v[\d.]+/manifests/install\.yaml",
            item,
        )
    )
    # Render the same bytes we compare against, without editing the checkout.
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / "manifests"
        shutil.copytree(MANIFESTS, local)
        with urlopen(url, timeout=30) as response:
            release = response.read()
        upstream = config(release)
        (local / "install.yaml").write_bytes(release)
        resources[resources.index(url)] = "install.yaml"
        (local / "kustomization.yaml").write_text(yaml.safe_dump(overlay))
        rendered = config(subprocess.check_output(["kubectl", "kustomize", str(local)]))

    # Fail on a change to the upstream grouping rather than silently losing new rules.
    expected = yaml.safe_load(upstream["resource.exclusions"])
    network = {
        "apiGroups": ["", "discovery.k8s.io"],
        "kinds": ["Endpoints", "EndpointSlice"],
    }
    if network not in expected:
        raise SystemExit("Review the new upstream network exclusions")
    expected[expected.index(network)] = {"apiGroups": [""], "kinds": ["Endpoints"]}
    if yaml.safe_load(rendered["resource.exclusions"]) != expected:
        raise SystemExit(
            "Reconcile resource.exclusions with the pinned Argo CD release"
        )
    if yaml.safe_load(rendered[UPDATE_FILTER]) != {"jsonPointers": []}:
        raise SystemExit("Explicitly clear the EndpointSlice update filter")


if __name__ == "__main__":
    main()

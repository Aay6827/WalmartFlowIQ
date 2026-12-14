"""Static checks on the Helm chart and kind config. Run without a cluster; with `helm` on the PATH
they also lint and render the chart."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CHART = ROOT / "deploy" / "helm" / "flowiq"
SERVICES = {"event-ingest", "feature", "forecast", "replenishment", "allocation",
            "order-promise", "copilot", "api-gateway"}


def values() -> dict:
    return yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))


def compose() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]


def test_chart_metadata():
    meta = yaml.safe_load((CHART / "Chart.yaml").read_text(encoding="utf-8"))
    assert meta["apiVersion"] == "v2" and meta["name"] == "flowiq" and meta["type"] == "application"


def test_chart_has_exactly_the_compose_services():
    assert set(values()["services"]) == SERVICES


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_service_matches_its_compose_definition(name):
    """Same module, port and environment as docker-compose.yml, so the two stacks cannot drift."""
    c, v = compose()[name], values()["services"][name]
    cmd = c["command"]
    assert cmd[1].split(":")[0] == v["module"], "uvicorn module differs from compose"
    assert int(cmd[-1]) == v["port"], "port differs from compose"
    static = {k: str(val) for k, val in c.get("environment", {}).items() if "${" not in str(val)}
    for k, val in static.items():
        assert v["env"].get(k) == val, f"{name}: env {k} differs from compose"
    extra = set(v.get("env", {})) - set(c.get("environment", {}))
    assert not extra, f"{name}: env keys not in compose: {extra}"


def test_templates_only_reference_values_that_exist():
    vals = values()
    refs = set()
    for path in (CHART / "templates").glob("*"):
        refs |= set(re.findall(r"\.Values\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)", path.read_text(encoding="utf-8")))
    assert refs, "no value references found"
    for ref in sorted(refs):
        node = vals
        for part in ref.split("."):
            assert isinstance(node, dict) and part in node, f".Values.{ref} is not defined in values.yaml"
            node = node[part]


def test_kind_ports_match_the_chart():
    kind = yaml.safe_load((ROOT / "deploy" / "kind" / "kind-config.yaml").read_text(encoding="utf-8"))
    maps = kind["nodes"][0]["extraPortMappings"]
    by_container = {m["containerPort"]: m for m in maps}
    v = values()
    assert set(by_container) == {v["gateway"]["nodePort"], v["mlflow"]["nodePort"]}
    for m in maps:
        assert m["listenAddress"] == "127.0.0.1", "host ports must stay on loopback"
        assert m["hostPort"] not in (34007, 34010), "must not clash with the Compose stack"


def test_argocd_application_points_at_the_chart():
    app = yaml.safe_load((ROOT / "deploy" / "argocd" / "application.yaml").read_text(encoding="utf-8"))
    assert app["spec"]["source"]["path"] == "deploy/helm/flowiq"
    assert (ROOT / app["spec"]["source"]["path"] / "Chart.yaml").exists()
    assert app["spec"]["destination"]["namespace"] == "flowiq"


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")
def test_helm_lints_and_renders_valid_objects():
    subprocess.run(["helm", "lint", str(CHART)], check=True, capture_output=True)
    out = subprocess.run(["helm", "template", "flowiq", str(CHART), "--namespace", "flowiq"],
                         check=True, capture_output=True, text=True).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    kinds = [d["kind"] for d in docs]
    assert kinds.count("Deployment") == 9          # 8 services + MLflow
    assert kinds.count("Job") == 1 and kinds.count("PersistentVolumeClaim") == 4
    for d in docs:
        if d["kind"] == "Deployment":
            pod = d["spec"]["template"]["spec"]
            assert pod["securityContext"]["runAsNonRoot"] is True
            for ctr in pod["containers"]:
                assert ctr["securityContext"]["allowPrivilegeEscalation"] is False
                assert ctr["securityContext"]["capabilities"]["drop"] == ["ALL"]
    gateway = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "api-gateway")
    assert gateway["spec"]["type"] == "NodePort"
    others = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] not in ("api-gateway", "mlflow")]
    assert all(d["spec"].get("type", "ClusterIP") == "ClusterIP" for d in others)

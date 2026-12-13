"""Guards that keep dashboards and alert rules tied to metrics the services really expose."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEFINE = re.compile(r'\b(Counter|Gauge|Histogram)\(\s*"(flowiq_\w+)"')
USED = re.compile(r"\bflowiq_[a-z0-9_]+")
SERVICES = {"event-ingest", "feature", "forecast", "replenishment", "allocation",
            "order-promise", "copilot", "api-gateway"}


def exposed_metric_names() -> set[str]:
    names: set[str] = set()
    for path in (ROOT / "services").glob("*/*/app.py"):
        for kind, name in DEFINE.findall(path.read_text(encoding="utf-8")):
            if kind == "Counter":
                names.add(f"{name}_total")
            elif kind == "Histogram":
                names.update({f"{name}_bucket", f"{name}_sum", f"{name}_count"})
            else:
                names.add(name)
    return names


def test_services_define_metrics():
    assert len(exposed_metric_names()) > 40


def test_dashboard_is_valid_and_only_uses_exposed_metrics():
    dash = json.loads((ROOT / "monitoring/grafana/dashboards/flowiq-overview.json").read_text("utf-8"))
    exprs = [t["expr"] for p in dash["panels"] for t in p["targets"]]
    assert len(dash["panels"]) >= 15 and all(exprs)
    missing = {m for e in exprs for m in USED.findall(e)} - exposed_metric_names()
    assert not missing, f"dashboard uses metrics no service exposes: {sorted(missing)}"


def test_alert_rules_only_use_exposed_metrics():
    text = (ROOT / "monitoring/prometheus/alerts.yml").read_text("utf-8")
    missing = set(USED.findall(text)) - exposed_metric_names()
    assert not missing, f"alert rules use metrics no service exposes: {sorted(missing)}"


def test_every_alert_has_a_severity_and_the_unit_tests_cover_the_core_ones():
    rules = (ROOT / "monitoring/prometheus/alerts.yml").read_text("utf-8")
    alerts = re.findall(r"- alert: (\w+)", rules)
    assert len(alerts) == len(set(alerts)) >= 10
    assert rules.count("severity:") == len(alerts)
    tested = (ROOT / "monitoring/prometheus/tests/alerts_test.yml").read_text("utf-8")
    for name in ("ServiceDown", "GatewayServerErrors", "CircuitBreakerOpen",
                 "PromiseConfidenceDrift", "ForecastNoModel"):
        assert f"alertname: {name}" in tested


def test_prometheus_scrapes_every_service():
    cfg = (ROOT / "monitoring/prometheus/prometheus.yml").read_text("utf-8")
    assert set(re.findall(r"job_name: (\S+)", cfg)) == SERVICES


def test_every_rule_file_in_the_prometheus_folder_is_loaded():
    """A rule file nobody loads silently does nothing; fail instead of letting one linger."""
    folder = ROOT / "monitoring" / "prometheus"
    cfg = (folder / "prometheus.yml").read_text(encoding="utf-8")
    loaded = set(re.findall(r"^\s*-\s*([\w./-]+\.ya?ml)\s*$", cfg, flags=re.M))
    on_disk = {p.name for p in folder.glob("*.yml")} - {"prometheus.yml"}
    assert on_disk == loaded, f"files not in rule_files: {on_disk - loaded}; listed but missing: {loaded - on_disk}"

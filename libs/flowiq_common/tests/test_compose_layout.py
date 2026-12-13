"""Guards on docker-compose.yml that are easy to break by editing (text checks, no YAML parser)."""
import re
from pathlib import Path

TEXT = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(encoding="utf-8")


def test_only_the_edge_and_ui_services_publish_ports_and_only_on_loopback():
    published = re.findall(r'ports:\s*\[?\s*-?\s*"?([^"\]\n]+)"?', TEXT)
    assert sorted(published) == ["127.0.0.1:34007:34007", "127.0.0.1:34010:5000",
                                 "127.0.0.1:34030:3000", "127.0.0.1:34090:9090"]


def test_every_service_has_a_healthcheck_except_one_shot_jobs():
    blocks = re.split(r"\n  (?=[a-z-]+:\n)", TEXT.split("\nservices:\n", 1)[1].split("\nnetworks:")[0])
    names = {b.split(":", 1)[0].strip(): b for b in blocks if b.strip()}
    one_shot = {"seed", "trainer", "replay"}
    assert set(names) >= {"event-ingest", "feature", "forecast", "replenishment", "allocation",
                          "order-promise", "copilot", "api-gateway", "mlflow", "redpanda",
                          "prometheus", "grafana"}
    for name, body in names.items():
        assert ("healthcheck" in body) != (name in one_shot), name


def test_forecast_waits_for_training_and_gateway_waits_for_every_service():
    forecast = TEXT.split("\n  forecast:\n", 1)[1].split("\n\n", 1)[0].split("\n  replenishment:")[0]
    assert "trainer: {condition: service_completed_successfully}" in forecast
    gateway = TEXT.split("\n  api-gateway:\n", 1)[1].split("\n\n", 1)[0].split("\n  redpanda:")[0]
    for dep in ("event-ingest", "feature", "forecast", "replenishment", "allocation",
                "order-promise", "copilot"):
        assert f"{dep}: {{condition: service_healthy}}" in gateway

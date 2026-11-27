"""Experiment tracking. MLflow is optional; the NullTracker keeps training dependency-free."""
from __future__ import annotations

from pathlib import Path
from typing import Protocol


class Tracker(Protocol):
    def log(self, run_name: str, params: dict, metrics: dict, artifacts: list[Path]) -> None: ...


class NullTracker:
    def log(self, run_name: str, params: dict, metrics: dict, artifacts: list[Path]) -> None:
        return None


class MlflowTracker:
    def __init__(self, tracking_uri: str, experiment: str = "walmart-flowiq-forecast") -> None:
        try:
            import mlflow
        except ImportError as exc:
            raise RuntimeError("mlflow is not installed; run: python -m pip install mlflow") from exc
        self._mlflow = mlflow
        mlflow.set_tracking_uri(tracking_uri)
        mlflow.set_experiment(experiment)

    def log(self, run_name: str, params: dict, metrics: dict, artifacts: list[Path]) -> None:
        with self._mlflow.start_run(run_name=run_name):
            self._mlflow.log_params(params)
            self._mlflow.log_metrics(metrics)
            for artifact in artifacts:
                self._mlflow.log_artifact(str(artifact))
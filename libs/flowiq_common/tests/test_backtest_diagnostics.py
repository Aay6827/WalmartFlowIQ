import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "backtest_diagnostics.py"


def _load():
    spec = importlib.util.spec_from_file_location("backtest_diagnostics", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_swanson_and_sigma():
    m = _load()
    assert m.swanson((10, 20, 30)) == pytest.approx(20.0)
    assert m.sigma((10, 20, 30)) == pytest.approx(20 / (2 * 1.2815515655446004))


def test_sigma_never_zero():
    assert _load().sigma((5, 5, 5)) > 0

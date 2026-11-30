import pytest

from order_promise_service.calibration import brier, reliability


def test_brier_perfect_and_worst():
    assert brier([1.0, 0.0], [1, 0]) == 0.0
    assert brier([1.0, 0.0], [0, 1]) == 1.0
    assert brier([0.5, 0.5], [1, 0]) == 0.25


def test_brier_rejects_bad_input():
    with pytest.raises(ValueError):
        brier([], [])
    with pytest.raises(ValueError):
        brier([0.5], [1, 0])


def test_reliability_buckets_and_top_edge():
    rows = reliability([0.05, 0.05, 0.95, 1.0], [0, 1, 1, 1], bins=10)
    assert [r["n"] for r in rows] == [2, 2]
    assert rows[0]["lo"] == 0.0 and rows[0]["observed"] == 0.5
    assert rows[1]["hi"] == 1.0 and rows[1]["observed"] == 1.0
    assert rows[1]["mean_pred"] == pytest.approx(0.975)


def test_reliability_omits_empty_buckets():
    assert len(reliability([0.1, 0.9], [0, 1], bins=10)) == 2


def test_well_calibrated_sample_matches_observed_rate():
    preds = [0.8] * 10
    outcomes = [1] * 8 + [0] * 2
    row, = reliability(preds, outcomes)
    assert row["mean_pred"] == pytest.approx(row["observed"])

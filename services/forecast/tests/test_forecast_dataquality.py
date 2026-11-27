from datetime import date, timedelta

import pytest

from flowiq_features import DailyCounts
from forecast_service.training import DataQualityError, assert_node_level


def hist(values):
    return {date(2026, 9, 1) + timedelta(days=i): DailyCounts(order_placed=v)
            for i, v in enumerate(values)}


def test_identical_series_across_nodes_is_rejected():
    h = {("ITEM-001", "DC-BLR"): hist([5, 6, 7]), ("ITEM-001", "DC-HYD"): hist([5, 6, 7])}
    with pytest.raises(DataQualityError, match="node_id"):
        assert_node_level(h)


def test_distinct_node_series_pass():
    h = {("ITEM-001", "DC-BLR"): hist([5, 6, 7]), ("ITEM-001", "DC-HYD"): hist([2, 3, 4])}
    assert_node_level(h)


def test_single_node_and_empty_histories_are_not_flagged():
    assert_node_level({("ITEM-001", "DC-BLR"): hist([5, 6, 7])})
    assert_node_level({("ITEM-002", "DC-BLR"): {}, ("ITEM-002", "DC-HYD"): {}})
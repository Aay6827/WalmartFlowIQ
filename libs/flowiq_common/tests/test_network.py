from flowiq_common.network import (
    NODE_REGION, REGIONS, SHIP_COST, TRANSIT_DAYS, UNIT_HANDLING_COST, shipment_cost,
)


def test_every_node_has_cost_and_transit_for_every_region():
    for node in NODE_REGION:
        assert set(SHIP_COST[node]) == set(REGIONS)
        assert set(TRANSIT_DAYS[node]) == set(REGIONS)


def test_a_dc_is_cheapest_and_fastest_for_its_own_region():
    for node, region in NODE_REGION.items():
        assert SHIP_COST[node][region] == min(SHIP_COST[node].values())
        assert TRANSIT_DAYS[node][region] == min(TRANSIT_DAYS[node].values()) == 1


def test_shipment_cost_adds_unit_handling():
    assert shipment_cost("DC-BLR", "south", 10) == SHIP_COST["DC-BLR"]["south"] + 10 * UNIT_HANDLING_COST

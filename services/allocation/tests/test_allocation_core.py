import random
from collections import defaultdict
from dataclasses import replace

from allocation_service.allocator import (
    DEFAULT_NETWORK, NetworkModel, allocate_order, allocate_orders,
)
from flowiq_common.network import NODE_REGION, REGIONS

NODES = sorted(NODE_REGION)
NO_DELAY = replace(DEFAULT_NETWORK, delay_penalty_per_day=0.0)


def test_single_line_ships_from_the_cheapest_dc_with_stock():
    d = allocate_order("o1", "south", [("A", 10)],
                       {("A", "DC-BLR"): 100, ("A", "DC-HYD"): 100}, NODES, NO_DELAY)
    assert d.allocations == (("A", "DC-BLR", 10),) and d.nodes_used == ("DC-BLR",)
    assert d.cost == 60.0 and d.unfulfilled == ()


def test_consolidating_into_one_shipment_beats_cheapest_dc_per_line():
    stock = {("A", "DC-BLR"): 50, ("A", "DC-HYD"): 50, ("B", "DC-HYD"): 50}
    d = allocate_order("o1", "south", [("A", 10), ("B", 10)], stock, NODES, NO_DELAY)
    assert d.allocations == (("A", "DC-HYD", 10), ("B", "DC-HYD", 10))
    assert d.nodes_used == ("DC-HYD",) and d.cost == 85.0


def test_split_is_used_only_when_no_single_dc_can_cover_the_order():
    stock = {("A", "DC-BLR"): 50, ("B", "DC-DEL"): 50}
    d = allocate_order("o1", "south", [("A", 10), ("B", 10)], stock, NODES, NO_DELAY)
    assert d.nodes_used == ("DC-BLR", "DC-DEL") and len(d.allocations) == 2
    assert d.cost == 220.0


def test_partial_fulfilment_ships_what_exists_and_reports_the_shortfall():
    stock = {("A", "DC-BLR"): 12, ("A", "DC-HYD"): 8}
    d = allocate_order("o1", "south", [("A", 30)], stock, NODES, NO_DELAY)
    assert d.allocations == (("A", "DC-BLR", 12), ("A", "DC-HYD", 8))
    assert d.unfulfilled == (("A", 10),) and d.cost == 125.0


def test_no_stock_anywhere_gives_an_empty_plan():
    d = allocate_order("o1", "west", [("A", 5)], {}, NODES)
    assert d.allocations == () and d.unfulfilled == (("A", 5),)
    assert d.nodes_used == () and d.cost == 0.0


def test_a_single_line_can_be_filled_from_two_dcs():
    stock = {("A", "DC-BLR"): 10, ("A", "DC-HYD"): 10}
    d = allocate_order("o1", "south", [("A", 15)], stock, NODES, NO_DELAY)
    assert d.allocations == (("A", "DC-BLR", 10), ("A", "DC-HYD", 5))
    assert d.cost == 115.0


def test_delay_penalty_can_flip_the_choice_to_a_faster_dc():
    net = NetworkModel(ship_cost=lambda n, r: {"X": 100.0, "Y": 110.0}[n],
                       transit_days=lambda n, r: {"X": 3, "Y": 1}[n],
                       unit_handling=0.0, delay_penalty_per_day=0.0)
    stock = {("A", "X"): 5, ("A", "Y"): 5}
    assert allocate_order("o", "r", [("A", 1)], stock, ["X", "Y"], net).nodes_used == ("X",)
    slow_is_costly = replace(net, delay_penalty_per_day=10.0)
    assert allocate_order("o", "r", [("A", 1)], stock, ["X", "Y"], slow_is_costly).nodes_used == ("Y",)


def test_equal_cost_plans_break_ties_deterministically():
    net = NetworkModel(ship_cost=lambda n, r: 50.0, transit_days=lambda n, r: 1,
                       unit_handling=0.0, delay_penalty_per_day=0.0)
    stock = {("A", "N1"): 5, ("A", "N2"): 5}
    assert allocate_order("o", "r", [("A", 1)], stock, ["N2", "N1"], net).nodes_used == ("N1",)


def test_sequential_orders_see_earlier_reservations():
    stock = {("A", "DC-BLR"): 10, ("A", "DC-HYD"): 10}
    orders = [("o1", "south", [("A", 10)]), ("o2", "south", [("A", 10)]), ("o3", "south", [("A", 5)])]
    d1, d2, d3 = allocate_orders(orders, stock, NODES, NO_DELAY)
    assert d1.allocations == (("A", "DC-BLR", 10),)
    assert d2.allocations == (("A", "DC-HYD", 10),)
    assert d3.allocations == () and d3.unfulfilled == (("A", 5),)
    assert stock[("A", "DC-BLR")] == 10  # the caller's availability is untouched


def test_random_orders_never_oversell_and_account_for_every_unit():
    rng = random.Random(7)
    items = [f"ITEM-{i:03d}" for i in range(4)]
    for _ in range(100):
        avail = {(i, n): rng.choice([0, 0, 5, 20, 60]) for i in items for n in NODES}
        orders = []
        for k in range(rng.randint(1, 6)):
            chosen = rng.sample(items, rng.randint(1, 3))
            orders.append((f"o{k}", rng.choice(REGIONS), [(i, rng.randint(1, 40)) for i in chosen]))
        decisions = allocate_orders(orders, avail, NODES)
        used = defaultdict(int)
        for (_, _, lines), d in zip(orders, decisions):
            got = defaultdict(int)
            for item, node, qty in d.allocations:
                assert qty > 0
                used[(item, node)] += qty
                got[item] += qty
            short = dict(d.unfulfilled)
            for item, qty in lines:
                assert got[item] + short.get(item, 0) == qty
        assert all(used[key] <= avail[key] for key in used)


def test_network_nodes_match_the_generator():
    from flowiq_datagen import NODES as GEN_NODES
    assert dict(GEN_NODES) == NODE_REGION

"""Static distribution-network configuration shared by allocation and order promise."""
from __future__ import annotations

NODE_REGION: dict[str, str] = {
    "DC-BLR": "south", "DC-HYD": "south", "DC-DEL": "north", "DC-MUM": "west", "DC-KOL": "east",
}
REGIONS: tuple[str, ...] = ("south", "north", "west", "east")

# Per-shipment cost (INR) from a DC to a destination region.
SHIP_COST: dict[str, dict[str, float]] = {
    "DC-BLR": {"south": 40.0, "west": 90.0, "north": 140.0, "east": 130.0},
    "DC-HYD": {"south": 45.0, "west": 85.0, "north": 120.0, "east": 110.0},
    "DC-DEL": {"north": 40.0, "west": 100.0, "south": 140.0, "east": 105.0},
    "DC-MUM": {"west": 40.0, "south": 90.0, "north": 100.0, "east": 140.0},
    "DC-KOL": {"east": 40.0, "north": 105.0, "south": 130.0, "west": 140.0},
}

# Transit days from a DC to a destination region.
TRANSIT_DAYS: dict[str, dict[str, int]] = {
    "DC-BLR": {"south": 1, "west": 2, "north": 3, "east": 3},
    "DC-HYD": {"south": 1, "west": 2, "north": 2, "east": 2},
    "DC-DEL": {"north": 1, "west": 2, "south": 3, "east": 2},
    "DC-MUM": {"west": 1, "south": 2, "north": 2, "east": 3},
    "DC-KOL": {"east": 1, "north": 2, "south": 3, "west": 3},
}

UNIT_HANDLING_COST = 2.0  # INR per unit picked and packed


def shipment_cost(node_id: str, region: str, units: int) -> float:
    return SHIP_COST[node_id][region] + UNIT_HANDLING_COST * units


def transit_days(node_id: str, region: str) -> int:
    return TRANSIT_DAYS[node_id][region]

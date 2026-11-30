"""Map an Indian PIN code to one of the four network regions.

The first PIN digit identifies a postal zone. The mapping to our four regions is an
approximation (for example Rajasthan sits in zone 3 and is treated as west here).
"""
from __future__ import annotations

ZONE_REGION: dict[str, str] = {
    "1": "north", "2": "north", "3": "west", "4": "west",
    "5": "south", "6": "south", "7": "east", "8": "east",
}


def pincode_region(pincode: str) -> str | None:
    """Return the region, or None for zone 0 and 9 (not served by the network)."""
    if len(pincode) != 6 or not pincode.isdigit():
        return None
    return ZONE_REGION.get(pincode[0])

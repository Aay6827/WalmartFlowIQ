"""Turn a question into an intent and a list of tool calls. No model is involved.

Tool choice is deterministic on purpose: the model (if any) only writes the answer from
tool results, so it cannot invent a lookup or a number the platform did not return.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

NODES = ("DC-BLR", "DC-DEL", "DC-HYD", "DC-KOL", "DC-MUM")
CITY_NODE = {"bengaluru": "DC-BLR", "bangalore": "DC-BLR", "hyderabad": "DC-HYD",
             "delhi": "DC-DEL", "mumbai": "DC-MUM", "kolkata": "DC-KOL", "calcutta": "DC-KOL"}
FORECAST_DAYS = 7

ITEM_RE = re.compile(r"\bITEM-\d{3}\b", re.I)
NODE_RE = re.compile(r"\bDC-[A-Z]{3}\b", re.I)
PIN_RE = re.compile(r"\b\d{6}\b")
QTY_RES = (re.compile(r"\b(\d{1,4})\s*(?:units?|pcs|pieces)\b", re.I),
           re.compile(r"\b(\d{1,4})\s*(?:x|×)\s*(?=ITEM-)", re.I),
           re.compile(r"\b(\d{1,4})\s+(?:of\s+)?(?=ITEM-)", re.I))

PROMISE_WORDS = re.compile(r"deliver|delivery|promise|arriv|ship(?:ped|ping)? to|when can|"
                           r"when will|how soon|get \d*\s*(?:units? )?(?:of )?item", re.I)
REORDER_WORDS = re.compile(r"reorder|re-order|replenish|order more|safety stock|restock|"
                           r"purchase order|should we (?:order|buy)|reorder point", re.I)
FORECAST_WORDS = re.compile(r"forecast|predict|expected demand|demand|how much will|"
                            r"will .* sell|next week", re.I)
STOCK_WORDS = re.compile(r"stock|inventory|available|on hand|on-hand|units left|how many", re.I)

HELP = ("I can answer four kinds of question: delivery promises "
        "(e.g. 'When can I get 10 of ITEM-005 to 560001?'), replenishment decisions "
        "('Should DC-BLR reorder ITEM-001?'), demand forecasts "
        "('What is the demand forecast for ITEM-001 at DC-BLR?') and stock levels "
        "('How much ITEM-003 is in stock?').")


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict


@dataclass
class Intent:
    kind: str | None
    item_id: str | None = None
    node_id: str | None = None
    pincode: str | None = None
    quantity: int = 1
    missing: list[str] = field(default_factory=list)


def parse(question: str) -> Intent:
    item = ITEM_RE.search(question)
    node = NODE_RE.search(question)
    node_id = node.group(0).upper() if node else None
    if node_id is None:
        lowered = question.lower()
        node_id = next((n for city, n in CITY_NODE.items() if city in lowered), None)
    if node_id is not None and node_id not in NODES:
        node_id = None
    pin = PIN_RE.search(question)
    quantity = 1
    for rx in QTY_RES:
        m = rx.search(question)
        if m and int(m.group(1)) > 0:
            quantity = int(m.group(1))
            break

    if PROMISE_WORDS.search(question) or (pin and STOCK_WORDS.search(question) is None
                                          and not REORDER_WORDS.search(question)):
        kind = "promise"
    elif REORDER_WORDS.search(question):
        kind = "reorder"
    elif FORECAST_WORDS.search(question):
        kind = "forecast"
    elif STOCK_WORDS.search(question):
        kind = "stock"
    else:
        kind = None

    intent = Intent(kind, item.group(0).upper() if item else None, node_id,
                    pin.group(0) if pin else None, quantity)
    if kind is None:
        return intent
    if intent.item_id is None:
        intent.missing.append("an item id such as ITEM-001")
    if kind == "promise" and intent.pincode is None:
        intent.missing.append("a 6-digit delivery PIN code")
    if kind in ("reorder", "forecast") and intent.node_id is None:
        intent.missing.append("a distribution centre such as DC-BLR")
    return intent


def plan(intent: Intent, as_of: date) -> list[ToolCall]:
    """as_of is the 'today' of the question: snapshots are from the end of the day before.

    The forecast service's first point is its own as_of day, so forecasts start at as_of.
    """
    snapshot_day = (as_of - timedelta(days=1)).isoformat()
    if intent.kind == "promise":
        return [ToolCall("promise", {"item_id": intent.item_id, "quantity": intent.quantity,
                                     "destination_pincode": intent.pincode,
                                     "as_of": as_of.isoformat()})]
    if intent.kind == "reorder":
        return [ToolCall("replenishment", {"item_id": intent.item_id, "node_id": intent.node_id,
                                           "as_of": as_of.isoformat()}),
                ToolCall("inventory", {"item_id": intent.item_id, "node_id": intent.node_id,
                                       "as_of": snapshot_day})]
    if intent.kind == "forecast":
        return [ToolCall("forecast", {"item_id": intent.item_id, "node_id": intent.node_id,
                                      "as_of": as_of.isoformat(),
                                      "horizon_days": FORECAST_DAYS})]
    if intent.kind == "stock":
        nodes = [intent.node_id] if intent.node_id else list(NODES)
        return [ToolCall("inventory", {"item_id": intent.item_id, "node_id": n,
                                       "as_of": snapshot_day}) for n in nodes]
    return []

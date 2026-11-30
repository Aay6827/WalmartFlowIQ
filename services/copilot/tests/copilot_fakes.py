"""Canned tool data shared by the copilot tests."""
from datetime import date

from copilot_service.planner import ToolCall
from copilot_service.tools import ToolResult

AS_OF = date(2026, 11, 28)


def inventory(node="DC-BLR", item="ITEM-001", on_hand=120, reserved=8, in_transit=40):
    return {"item_id": item, "node_id": node, "node_type": "dc", "on_hand": on_hand,
            "in_transit": in_transit, "reserved": reserved, "available": on_hand - reserved,
            "day": "2026-11-27"}


def forecast(item="ITEM-001", node="DC-BLR"):
    p50 = [57.3, 61.8, 64.2, 58.9, 70.4, 66.1, 55.0]
    return {"item_id": item, "node_id": node,
            "model_version": "hgbq-2026-11-27-n116550-815be51f-cqr",
            "points": [{"target_date": f"2026-11-{28 + i:02d}" if 28 + i <= 30 else f"2026-12-0{i - 2}",
                        "p10": round(v * 0.7, 1), "p50": v, "p90": round(v * 1.4, 1)}
                       for i, v in enumerate(p50)]}


def replenishment(action="hold"):
    return {"item_id": "ITEM-001", "node_id": "DC-BLR", "service_level": 0.95,
            "safety_stock": 181, "reorder_point": 420,
            "order_qty": 0 if action == "hold" else 300,
            "reason": "inventory position 612 is above reorder point 420" if action == "hold"
            else "inventory position 380 is below reorder point 420",
            "as_of": "2026-11-28", "action": action,
            "inventory_position": 612 if action == "hold" else 380, "order_up_to": 900,
            "lead_time_days": 4, "review_period_days": 1, "mean_daily_demand": 63.2,
            "days_of_cover": 9.65, "forecast_model_version": "hgbq-2026-11-27-n116550-815be51f-cqr"}


def promise():
    return {"promise_date": "2026-11-30", "mode": "ship_from_dc", "node_id": "DC-BLR",
            "cost_to_serve": 60.0, "confidence": 0.9604, "item_id": "ITEM-005", "quantity": 10,
            "destination_region": "south", "ship_date": "2026-11-29", "transit_days": 1,
            "buffer_days": 0, "stock_confidence": 0.98, "delivery_confidence": 0.98,
            "shipments": [{"node_id": "DC-BLR", "quantity": 10, "transit_days": 1,
                           "ship_cost": 40.0, "stock_confidence": 0.98,
                           "on_time_probability": 0.98}],
            "degraded": False, "at_risk": False, "rerouted": False,
            "reason": "ships 2026-11-29 from DC-BLR x10, 1d transit"}


class FakeTools:
    """Canned tool results; `errors` maps tool name (or name:node) to (status, detail)."""

    def __init__(self, errors=None, stock=None, action="hold"):
        self.errors, self.stock, self.action, self.calls = errors or {}, stock or {}, action, []

    def run(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        key = f"{call.name}:{call.args.get('node_id')}"
        err = self.errors.get(key) or self.errors.get(call.name)
        if err:
            return ToolResult(call, False, error={"status": err[0], "detail": err[1]})
        if call.name == "inventory":
            n = call.args["node_id"]
            return ToolResult(call, True, data=inventory(n, call.args["item_id"],
                                                         **self.stock.get(n, {})))
        if call.name == "forecast":
            return ToolResult(call, True, data=forecast(call.args["item_id"], call.args["node_id"]))
        if call.name == "replenishment":
            return ToolResult(call, True, data=replenishment(self.action))
        return ToolResult(call, True, data=promise())

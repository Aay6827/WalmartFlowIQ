"""Derived figures (totals, margins) computed in code so narrators never do arithmetic."""
from __future__ import annotations

from .planner import Intent
from .tools import ToolResult


def available(snapshot: dict) -> int:
    if "available" in snapshot:
        return int(snapshot["available"])
    return int(snapshot["on_hand"]) - int(snapshot.get("reserved", 0))


def derive(intent: Intent, results: list[ToolResult]) -> dict:
    facts: dict = {}
    ok = [r for r in results if r.ok]
    if intent.kind == "forecast" and ok:
        points = ok[0].data["points"]
        p50 = [float(p["p50"]) for p in points]
        peak = max(range(len(points)), key=lambda i: (p50[i], -i))
        facts.update({"days": len(points), "total_p50": round(sum(p50), 1),
                      "avg_p50": round(sum(p50) / len(p50), 1),
                      "peak_p50": round(p50[peak], 1), "peak_date": points[peak]["target_date"]})
    if intent.kind == "stock" and ok:
        per_node = {r.data["node_id"]: available(r.data) for r in ok}
        best = max(sorted(per_node), key=lambda n: per_node[n])
        facts.update({"nodes_reporting": len(per_node), "total_available": sum(per_node.values()),
                      "best_node": best, "best_node_available": per_node[best]})
    if intent.kind == "reorder":
        rec = next((r.data for r in ok if r.call.name == "replenishment"), None)
        if rec:
            facts["margin_to_reorder_point"] = abs(int(rec["inventory_position"])
                                                   - int(rec["reorder_point"]))
    return facts

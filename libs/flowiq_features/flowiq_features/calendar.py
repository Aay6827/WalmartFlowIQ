"""Promo and festive calendars: known-in-advance signals, safe to use for future dates."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

DateRange = tuple[date, date]


@dataclass(frozen=True)
class PromoCalendar:
    festive: tuple[DateRange, ...] = ()
    promos: dict[str, tuple[DateRange, ...]] = field(default_factory=dict)

    def is_festive(self, d: date) -> bool:
        return any(s <= d <= e for s, e in self.festive)

    def is_promo(self, item_id: str, d: date) -> bool:
        return any(s <= d <= e for s, e in self.promos.get(item_id, ()))

    @classmethod
    def from_promos_json(cls, path: str | Path, festive=()) -> "PromoCalendar":
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
        promos: dict[str, list[DateRange]] = {}
        for r in rows:
            promos.setdefault(r["item_id"], []).append(
                (date.fromisoformat(r["start"]), date.fromisoformat(r["end"])))
        return cls(festive=tuple(festive), promos={k: tuple(v) for k, v in promos.items()})
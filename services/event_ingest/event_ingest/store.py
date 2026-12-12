"""SQLite-backed event store with idempotent inserts."""
from __future__ import annotations

import sqlite3
import threading
from datetime import date, timezone

from flowiq_common import DemandEvent, EventType, InventorySnapshot


class EventStore:
    def __init__(self, path: str = ":memory:") -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS events (
                    event_id   TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    item_id    TEXT NOT NULL,
                    region     TEXT NOT NULL,
                    node_id    TEXT,
                    ts         TEXT NOT NULL,
                    day        TEXT NOT NULL,
                    quantity   INTEGER NOT NULL
                )"""
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_item_node_day ON events(item_id, node_id, day)"
            )
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS inventory (
                    item_id    TEXT NOT NULL,
                    node_id    TEXT NOT NULL,
                    day        TEXT NOT NULL,
                    ts         TEXT NOT NULL,
                    node_type  TEXT NOT NULL,
                    on_hand    INTEGER NOT NULL,
                    in_transit INTEGER NOT NULL,
                    reserved   INTEGER NOT NULL,
                    PRIMARY KEY (item_id, node_id, day)
                )"""
            )
            self._conn.commit()

    def insert_many(self, events: list[DemandEvent]) -> list[bool]:
        """Insert events atomically; return True for newly inserted events."""
        flags: list[bool] = []

        with self._lock:
            cur = self._conn.cursor()
            try:
                for e in events:
                    ts_utc = e.ts.astimezone(timezone.utc)
                    cur.execute(
                        "INSERT OR IGNORE INTO events "
                        "(event_id, event_type, item_id, region, node_id, ts, day, quantity) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (
                            e.event_id,
                            e.event_type.value,
                            e.item_id,
                            e.region,
                            e.node_id,
                            ts_utc.isoformat(),
                            ts_utc.date().isoformat(),
                            e.quantity,
                        ),
                    )
                    flags.append(cur.rowcount == 1)

                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        return flags

    def daily(self, item_id: str, start: date, end: date, region: str | None = None,
              node_id: str | None = None) -> list[dict]:
        sql = ("SELECT day, event_type, SUM(quantity) FROM events "
               "WHERE item_id = ? AND day BETWEEN ? AND ?")
        params: list = [item_id, start.isoformat(), end.isoformat()]
        if region:
            sql += " AND region = ?"
            params.append(region)
        if node_id:
            sql += " AND node_id = ?"
            params.append(node_id)
        sql += " GROUP BY day, event_type ORDER BY day"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        out: dict[str, dict] = {}
        for day, etype, total in rows:
            out.setdefault(day, {"day": day, **{t.value: 0 for t in EventType}})[etype] = int(total)
        return list(out.values())

    def count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert_inventory(self, snapshots: list[InventorySnapshot]) -> int:
        """Atomically upsert snapshots; later timestamps win within a UTC day."""
        applied = 0

        with self._lock:
            cur = self._conn.cursor()
            try:
                for s in snapshots:
                    ts_utc = s.ts.astimezone(timezone.utc)
                    cur.execute(
                        "INSERT INTO inventory "
                        "(item_id, node_id, day, ts, node_type, on_hand, in_transit, reserved) "
                        "VALUES (?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(item_id, node_id, day) DO UPDATE SET "
                        "ts=excluded.ts, node_type=excluded.node_type, "
                        "on_hand=excluded.on_hand, in_transit=excluded.in_transit, "
                        "reserved=excluded.reserved "
                        "WHERE excluded.ts >= inventory.ts",
                        (
                            s.item_id,
                            s.node_id,
                            ts_utc.date().isoformat(),
                            ts_utc.isoformat(),
                            s.node_type.value,
                            s.on_hand,
                            s.in_transit,
                            s.reserved,
                        ),
                    )
                    applied += cur.rowcount

                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        return applied

    def latest_inventory(self, item_id: str, node_id: str, as_of: date) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT day, node_type, on_hand, in_transit, reserved FROM inventory "
                "WHERE item_id = ? AND node_id = ? AND day <= ? ORDER BY day DESC LIMIT 1",
                (item_id, node_id, as_of.isoformat()),
            ).fetchone()
        if row is None:
            return None
        day, node_type, on_hand, in_transit, reserved = row
        return {"item_id": item_id, "node_id": node_id, "node_type": node_type, "day": day,
                "on_hand": on_hand, "in_transit": in_transit, "reserved": reserved,
                "available": on_hand - reserved}

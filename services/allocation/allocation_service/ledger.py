"""SQLite reservation ledger: idempotent order records plus per-day reserved units."""
from __future__ import annotations

import sqlite3
import threading
from datetime import date
from typing import Sequence


class Ledger:
    def __init__(self, path: str = ":memory:") -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS orders (
                    order_id    TEXT PRIMARY KEY,
                    as_of       TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    decision    TEXT NOT NULL
                )""")
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS reservations (
                    order_id TEXT NOT NULL,
                    as_of    TEXT NOT NULL,
                    item_id  TEXT NOT NULL,
                    node_id  TEXT NOT NULL,
                    qty      INTEGER NOT NULL
                )""")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_res_day_item ON reservations(as_of, item_id)")
            self._conn.commit()

    def get(self, order_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT as_of, fingerprint, decision FROM orders WHERE order_id = ?",
                (order_id,)).fetchone()
        if row is None:
            return None
        return {"as_of": row[0], "fingerprint": row[1], "decision": row[2]}

    def reserved(self, as_of: date, item_ids: Sequence[str]) -> dict[tuple[str, str], int]:
        ids = sorted(set(item_ids))
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._conn.execute(
                "SELECT item_id, node_id, SUM(qty) FROM reservations "
                f"WHERE as_of = ? AND item_id IN ({marks}) GROUP BY item_id, node_id",
                [as_of.isoformat(), *ids]).fetchall()
        return {(item, node): int(qty) for item, node, qty in rows}

    def commit(self, order_id: str, as_of: date, fingerprint: str, decision_json: str,
               allocations: Sequence[tuple[str, str, int]]) -> bool:
        """Record an order and its reservations atomically. False if the order_id exists."""
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO orders (order_id, as_of, fingerprint, decision) VALUES (?,?,?,?)",
                    (order_id, as_of.isoformat(), fingerprint, decision_json))
            except sqlite3.IntegrityError:
                self._conn.rollback()
                return False
            self._conn.executemany(
                "INSERT INTO reservations (order_id, as_of, item_id, node_id, qty) VALUES (?,?,?,?,?)",
                [(order_id, as_of.isoformat(), item, node, qty) for item, node, qty in allocations])
            self._conn.commit()
        return True

    def release(self, order_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM orders WHERE order_id = ?", (order_id,))
            self._conn.execute("DELETE FROM reservations WHERE order_id = ?", (order_id,))
            self._conn.commit()
            return cur.rowcount > 0

"""SQLite-based historical data storage."""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from typing import Any

log = logging.getLogger("km140f.persistence")


class DataPersistence:
    """SQLite-based data persistence for historical analysis.

    Each operation opens its own short-lived connection guarded by a lock, so
    instances are safe to share between bridge and HTTP threads. Initialization
    and write failures are logged and degrade gracefully instead of taking the
    bridge down.
    """

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._available = False
        self._init_db()

    @property
    def available(self) -> bool:
        return self._available

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10)

    def _init_db(self) -> None:
        """Initialize the database schema, migrating older databases."""
        parent = os.path.dirname(self.db_path)
        try:
            if parent:
                os.makedirs(parent, exist_ok=True)
            with self._lock, closing(self._connect()) as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sensor_data (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp REAL NOT NULL,
                        device_id TEXT NOT NULL DEFAULT '',
                        voltage REAL,
                        current REAL,
                        power REAL,
                        remaining_capacity REAL,
                        time_remaining INTEGER,
                        set_capacity REAL,
                        soc REAL,
                        status TEXT,
                        charge_kwh REAL,
                        discharge_kwh REAL
                    )
                    """
                )
                columns = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(sensor_data)").fetchall()
                }
                if "device_id" not in columns:
                    conn.execute(
                        "ALTER TABLE sensor_data ADD COLUMN device_id TEXT "
                        "NOT NULL DEFAULT ''"
                    )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_timestamp ON sensor_data(timestamp)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_device_timestamp "
                    "ON sensor_data(device_id, timestamp)"
                )
                conn.commit()
            self._available = True
        except (sqlite3.Error, OSError) as exc:
            self._available = False
            log.warning(
                "Data persistence disabled: cannot open %s: %s", self.db_path, exc
            )

    def insert(self, data: dict[str, Any], device_id: str = "") -> bool:
        """Insert one sensor sample. Returns True on success."""
        if not self._available:
            return False
        try:
            with self._lock, closing(self._connect()) as conn:
                conn.execute(
                    """INSERT INTO sensor_data
                    (timestamp, device_id, voltage, current, power,
                     remaining_capacity, time_remaining, set_capacity, soc,
                     status, charge_kwh, discharge_kwh)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        time.time(),
                        device_id,
                        data.get("voltage"),
                        data.get("current"),
                        data.get("power"),
                        data.get("remaining_capacity"),
                        data.get("time_remaining"),
                        data.get("set_capacity"),
                        data.get("soc"),
                        data.get("status"),
                        data.get("charge_kwh"),
                        data.get("discharge_kwh"),
                    ),
                )
                conn.commit()
            return True
        except sqlite3.Error as exc:
            log.warning("Failed to persist data: %s", exc)
            return False

    def cleanup_old_data(self, retention_days: int) -> int:
        """Remove data older than retention_days. Returns deleted row count."""
        if not self._available:
            return 0
        try:
            with self._lock, closing(self._connect()) as conn:
                cursor = conn.execute(
                    "DELETE FROM sensor_data WHERE timestamp < ?",
                    (time.time() - retention_days * 86400,),
                )
                conn.commit()
                return cursor.rowcount
        except sqlite3.Error as exc:
            log.warning("Failed to cleanup old data: %s", exc)
            return 0

    def get_recent(
        self, limit: int = 100, device_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Get recent sensor data, optionally filtered to one device."""
        if not self._available:
            return []
        try:
            with self._lock, closing(self._connect()) as conn:
                conn.row_factory = sqlite3.Row
                if device_id is None:
                    cursor = conn.execute(
                        "SELECT * FROM sensor_data ORDER BY timestamp DESC LIMIT ?",
                        (limit,),
                    )
                else:
                    cursor = conn.execute(
                        "SELECT * FROM sensor_data WHERE device_id = ? "
                        "ORDER BY timestamp DESC LIMIT ?",
                        (device_id, limit),
                    )
                return [dict(row) for row in cursor.fetchall()]
        except sqlite3.Error as exc:
            log.warning("Failed to get recent data: %s", exc)
            return []

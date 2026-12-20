"""SQLite-based historical data storage."""

from __future__ import annotations

import csv
import io
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta
from datetime import time as datetime_time
from typing import Any

log = logging.getLogger("km140f.persistence")


class DataPersistence:
    """SQLite-based data persistence for historical analysis.

    Each operation opens its own short-lived connection guarded by a lock, so
    instances are safe to share between bridge and HTTP threads. Initialization
    and write failures are logged and degrade gracefully instead of taking the
    bridge down.
    """

    def __init__(self, db_path: str, default_device_id: str = "") -> None:
        self.db_path = db_path
        self.default_device_id = default_device_id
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
                if self.default_device_id:
                    conn.execute(
                        "UPDATE sensor_data SET device_id = ? WHERE device_id = ''",
                        (self.default_device_id,),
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

    def get_daily_energy(
        self,
        device_id: str | None = None,
        days: int = 7,
    ) -> list[dict[str, Any]]:
        """Return per-day charged/discharged energy from cumulative totals.

        Deltas are computed per device so cumulative counters are never mixed
        across monitors, then summed per calendar day when no device filter is
        given. The lookback starts at local midnight of the earliest included
        day and uses each device's last energy reading before that boundary as
        baseline, so the first day is not truncated.
        """
        if not self._available:
            return []
        today = datetime.now().astimezone().date()
        start_date = today - timedelta(days=max(1, days) - 1)
        since = datetime.combine(start_date, datetime_time.min).astimezone().timestamp()

        energy_where = [
            "timestamp >= ?",
            "(charge_kwh IS NOT NULL OR discharge_kwh IS NOT NULL)",
        ]
        energy_params: list[Any] = [since]
        count_where = ["timestamp >= ?"]
        count_params: list[Any] = [since]
        baseline_where = [
            "timestamp < ?",
            "(charge_kwh IS NOT NULL OR discharge_kwh IS NOT NULL)",
        ]
        baseline_params: list[Any] = [since]
        if device_id is not None:
            energy_where.append("device_id = ?")
            energy_params.append(device_id)
            count_where.append("device_id = ?")
            count_params.append(device_id)
            baseline_where.append("device_id = ?")
            baseline_params.append(device_id)

        energy_sql = f"""
            WITH energy_rows AS (
                SELECT id, timestamp, device_id, charge_kwh, discharge_kwh
                FROM sensor_data
                WHERE {" AND ".join(energy_where)}
                UNION ALL
                SELECT s.id, s.timestamp, s.device_id, s.charge_kwh, s.discharge_kwh
                FROM sensor_data s
                JOIN (
                    SELECT device_id, MAX(id) AS max_id
                    FROM sensor_data
                    WHERE {" AND ".join(baseline_where)}
                    GROUP BY device_id
                ) b ON s.id = b.max_id
            ),
            ordered AS (
                SELECT id, timestamp, charge_kwh, discharge_kwh,
                       date(timestamp, 'unixepoch', 'localtime') AS day,
                       LAG(charge_kwh) OVER (
                           PARTITION BY device_id ORDER BY timestamp, id
                       ) AS prev_charge,
                       LAG(discharge_kwh) OVER (
                           PARTITION BY device_id ORDER BY timestamp, id
                       ) AS prev_discharge
                FROM energy_rows
            ),
            deltas AS (
                SELECT day,
                       CASE
                           WHEN charge_kwh IS NULL OR prev_charge IS NULL THEN 0.0
                           WHEN charge_kwh >= prev_charge
                               THEN charge_kwh - prev_charge
                           ELSE 0.0
                       END AS charged_kwh,
                       CASE
                           WHEN discharge_kwh IS NULL
                               OR prev_discharge IS NULL THEN 0.0
                           WHEN discharge_kwh >= prev_discharge
                               THEN discharge_kwh - prev_discharge
                           ELSE 0.0
                       END AS discharged_kwh
                FROM ordered
                WHERE timestamp >= ?
            )
            SELECT day,
                   ROUND(SUM(charged_kwh), 3) AS charged_kwh,
                   ROUND(SUM(discharged_kwh), 3) AS discharged_kwh
            FROM deltas
            GROUP BY day
        """
        count_sql = f"""
            SELECT date(timestamp, 'unixepoch', 'localtime') AS day,
                   COUNT(*) AS samples
            FROM sensor_data
            WHERE {" AND ".join(count_where)}
            GROUP BY day
            ORDER BY day DESC
        """
        try:
            with self._lock, closing(self._connect()) as conn:
                conn.row_factory = sqlite3.Row
                energy_by_day = {
                    row["day"]: row
                    for row in conn.execute(
                        energy_sql,
                        [*energy_params, *baseline_params, since],
                    )
                }
                sample_rows = conn.execute(count_sql, count_params).fetchall()
                rows: list[dict[str, Any]] = []
                for sample_row in sample_rows:
                    day = sample_row["day"]
                    energy = energy_by_day.get(day)
                    charged = energy["charged_kwh"] if energy is not None else 0.0
                    discharged = energy["discharged_kwh"] if energy is not None else 0.0
                    rows.append(
                        {
                            "day": day,
                            "charged_kwh": round(float(charged or 0.0), 3),
                            "discharged_kwh": round(float(discharged or 0.0), 3),
                            "samples": int(sample_row["samples"]),
                        }
                    )
                return rows
        except sqlite3.Error as exc:
            log.warning("Failed to get daily energy: %s", exc)
            return []

    def export_csv(
        self,
        device_id: str | None = None,
        limit: int = 1000,
    ) -> str:
        """Export recent history rows as CSV text."""
        rows = self.get_recent(limit=limit, device_id=device_id)
        buffer = io.StringIO()
        fieldnames = [
            "id",
            "timestamp",
            "device_id",
            "voltage",
            "current",
            "power",
            "remaining_capacity",
            "time_remaining",
            "set_capacity",
            "soc",
            "status",
            "charge_kwh",
            "discharge_kwh",
        ]
        writer = csv.DictWriter(
            buffer,
            fieldnames=fieldnames,
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
        return buffer.getvalue()

"""Tests for SQLite persistence, schema migration, and graceful failure."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from datetime import time as datetime_time
from pathlib import Path

import pytest
from km140f_app.persistence import DataPersistence


def _midnight(days_ago: int = 0) -> tuple[date, float]:
    day = datetime.now().astimezone().date() - timedelta(days=days_ago)
    return day, datetime.combine(day, datetime_time.min).astimezone().timestamp()


def _set_timestamps(path: Path, timestamps: list[float]) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.executemany(
            "UPDATE sensor_data SET timestamp = ? WHERE id = ?",
            [(timestamp, index) for index, timestamp in enumerate(timestamps, start=1)],
        )
        conn.commit()


def _sample(voltage: float = 12.5) -> dict[str, object]:
    return {
        "voltage": voltage,
        "current": 1.5,
        "power": 18.75,
        "remaining_capacity": 80.0,
        "time_remaining": 120,
        "set_capacity": 100.0,
        "soc": 80.0,
        "status": "Charging",
        "charge_kwh": 1.0,
        "discharge_kwh": 0.5,
    }


class TestDataPersistence:
    def test_insert_and_get_recent_filtered_by_device(self, tmp_path: Path) -> None:
        db = DataPersistence(str(tmp_path / "nested" / "km140f.db"))
        assert db.available is True
        assert db.insert(_sample(12.5), device_id="dev1") is True
        assert db.insert(_sample(13.0), device_id="dev2") is True
        rows1 = db.get_recent(limit=10, device_id="dev1")
        assert len(rows1) == 1
        assert rows1[0]["device_id"] == "dev1"
        assert rows1[0]["voltage"] == 12.5
        rows2 = db.get_recent(limit=10, device_id="dev2")
        assert rows2[0]["voltage"] == 13.0
        all_rows = db.get_recent(limit=10)
        assert len(all_rows) == 2

    def test_cleanup_removes_expired_rows_only(self, tmp_path: Path) -> None:
        path = tmp_path / "km.db"
        db = DataPersistence(str(path))
        db.insert(_sample(), device_id="dev1")
        db.insert(_sample(), device_id="dev1")
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(
                "UPDATE sensor_data SET timestamp = timestamp - ? WHERE id = 1",
                (40 * 86400,),
            )
            conn.commit()
        deleted = db.cleanup_old_data(30)
        assert deleted == 1
        assert len(db.get_recent(limit=10, device_id="dev1")) == 1

    def test_migrates_legacy_schema_without_device_id(self, tmp_path: Path) -> None:
        path = tmp_path / "legacy.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(
                """
                CREATE TABLE sensor_data (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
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
            conn.execute(
                "INSERT INTO sensor_data (timestamp, voltage) VALUES (?, ?)",
                (1.0, 11.0),
            )
            conn.commit()
        db = DataPersistence(str(path))
        assert db.available is True
        assert db.insert(_sample(12.5), device_id="dev1") is True
        rows = db.get_recent(limit=10, device_id="dev1")
        assert len(rows) == 1
        assert rows[0]["voltage"] == 12.5
        # Legacy row survives migration with empty device_id.
        legacy = db.get_recent(limit=10, device_id="")
        assert len(legacy) == 1

    def test_backfills_legacy_rows_to_default_device_id(self, tmp_path: Path) -> None:
        path = tmp_path / "backfill.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(
                """
                CREATE TABLE sensor_data (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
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
            conn.execute(
                "INSERT INTO sensor_data (timestamp, voltage) VALUES (?, ?)",
                (1.0, 11.0),
            )
            conn.commit()
        db = DataPersistence(str(path), default_device_id="primary")
        assert db.available is True
        rows = db.get_recent(limit=10, device_id="primary")
        assert len(rows) == 1
        assert rows[0]["voltage"] == 11.0
        assert rows[0]["device_id"] == "primary"
        assert db.get_recent(limit=10, device_id="") == []

    def test_backfill_preserves_non_empty_device_ids(self, tmp_path: Path) -> None:
        path = tmp_path / "mixed.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(
                """
                CREATE TABLE sensor_data (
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
            conn.execute(
                "INSERT INTO sensor_data (timestamp, device_id, voltage) "
                "VALUES (?, ?, ?)",
                (1.0, "", 11.0),
            )
            conn.execute(
                "INSERT INTO sensor_data (timestamp, device_id, voltage) "
                "VALUES (?, ?, ?)",
                (2.0, "secondary", 12.0),
            )
            conn.commit()
        db = DataPersistence(str(path), default_device_id="primary")
        assert db.available is True
        primary = db.get_recent(limit=10, device_id="primary")
        assert len(primary) == 1
        assert primary[0]["voltage"] == 11.0
        secondary = db.get_recent(limit=10, device_id="secondary")
        assert len(secondary) == 1
        assert secondary[0]["voltage"] == 12.0
        assert db.get_recent(limit=10, device_id="") == []

    def test_energy_includes_backfilled_legacy_rows(self, tmp_path: Path) -> None:
        path = tmp_path / "energy_legacy.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(
                """
                CREATE TABLE sensor_data (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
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
            conn.execute(
                "INSERT INTO sensor_data (timestamp, charge_kwh, discharge_kwh) "
                "VALUES (?, ?, ?)",
                (time.time(), 5.0, 2.0),
            )
            conn.commit()
        db = DataPersistence(str(path), default_device_id="primary")
        assert db.available is True
        db.insert({"charge_kwh": 5.4, "discharge_kwh": 2.3}, device_id="primary")
        rows = db.get_daily_energy(device_id="primary", days=7)
        assert len(rows) == 1
        assert rows[0]["charged_kwh"] == 0.4
        assert rows[0]["discharged_kwh"] == 0.3
        assert rows[0]["samples"] == 2

    def test_relative_path_works(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        db = DataPersistence("relative.db")
        assert db.available is True
        assert db.insert(_sample(), device_id="dev1") is True
        assert len(db.get_recent(limit=5, device_id="dev1")) == 1

    def test_unwritable_path_degrades_gracefully(self, tmp_path: Path) -> None:
        blocker = tmp_path / "not_a_dir"
        blocker.write_text("x")
        db = DataPersistence(str(blocker / "km140f.db"))
        assert db.available is False
        assert db.insert(_sample(), device_id="dev1") is False
        assert db.get_recent(limit=5, device_id="dev1") == []
        assert db.get_daily_energy(days=7) == []
        assert db.cleanup_old_data(30) == 0
        assert "timestamp" in db.export_csv()

    def test_daily_energy_aggregates_cumulative_totals(self, tmp_path: Path) -> None:
        db = DataPersistence(str(tmp_path / "energy.db"))
        db.insert({"charge_kwh": 1.0, "discharge_kwh": 2.0}, device_id="dev1")
        db.insert({"charge_kwh": 1.4, "discharge_kwh": 2.3}, device_id="dev1")
        db.insert({"charge_kwh": 9.0, "discharge_kwh": 9.0}, device_id="dev2")
        rows = db.get_daily_energy(device_id="dev1", days=7)
        assert len(rows) == 1
        assert rows[0]["charged_kwh"] == 0.4
        assert rows[0]["discharged_kwh"] == 0.3
        assert rows[0]["samples"] == 2
        all_rows = db.get_daily_energy(days=7)
        assert all_rows[0]["samples"] == 3
        # Device counters are never mixed; a lone dev2 sample contributes zero.
        assert all_rows[0]["charged_kwh"] == 0.4
        assert all_rows[0]["discharged_kwh"] == 0.3

    def test_daily_energy_uses_pre_window_baseline_and_local_days(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "baseline.db"
        db = DataPersistence(str(path))
        yesterday, yesterday_start = _midnight(days_ago=1)
        today, today_start = _midnight()
        baseline_time = _midnight(days_ago=2)[1] + 3600
        db.insert({"charge_kwh": 10.0, "discharge_kwh": 5.0}, device_id="dev1")
        db.insert({"charge_kwh": 11.2, "discharge_kwh": 5.4}, device_id="dev1")
        db.insert({"charge_kwh": 11.7, "discharge_kwh": 5.6}, device_id="dev1")
        _set_timestamps(
            path,
            [baseline_time, yesterday_start + 60, today_start + 60],
        )
        rows = {row["day"]: row for row in db.get_daily_energy(days=2)}
        assert set(rows) == {yesterday.isoformat(), today.isoformat()}
        assert rows[yesterday.isoformat()]["charged_kwh"] == 1.2
        assert rows[yesterday.isoformat()]["discharged_kwh"] == 0.4
        assert rows[yesterday.isoformat()]["samples"] == 1
        assert rows[today.isoformat()]["charged_kwh"] == 0.5
        assert rows[today.isoformat()]["discharged_kwh"] == 0.2
        assert rows[today.isoformat()]["samples"] == 1

    def test_daily_energy_ignores_counter_resets_and_missing_baseline(
        self, tmp_path: Path
    ) -> None:
        db = DataPersistence(str(tmp_path / "resets.db"))
        for charge, discharge in ((5.0, 1.0), (5.2, 1.3), (0.1, 0.0), (0.6, 0.4)):
            db.insert(
                {"charge_kwh": charge, "discharge_kwh": discharge},
                device_id="dev1",
            )
        db.insert({"charge_kwh": 9.0, "discharge_kwh": 9.0}, device_id="dev2")
        rows = db.get_daily_energy(device_id="dev1", days=7)
        assert len(rows) == 1
        assert rows[0]["charged_kwh"] == 0.7
        assert rows[0]["discharged_kwh"] == 0.7
        assert rows[0]["samples"] == 4
        all_rows = db.get_daily_energy(days=7)
        assert all_rows[0]["charged_kwh"] == 0.7
        assert all_rows[0]["discharged_kwh"] == 0.7
        assert all_rows[0]["samples"] == 5

    def test_export_csv_contains_header_and_rows(self, tmp_path: Path) -> None:
        db = DataPersistence(str(tmp_path / "export.db"))
        db.insert(_sample(12.7), device_id="dev1")
        text = db.export_csv(device_id="dev1", limit=10)
        lines = text.strip().splitlines()
        assert lines[0].startswith("id,timestamp,device_id,voltage")
        assert "dev1" in lines[1]
        assert "12.7" in lines[1]
        assert db.export_csv(device_id="missing") == lines[0] + "\n"

    def test_export_csv_escapes_special_values(self, tmp_path: Path) -> None:
        db = DataPersistence(str(tmp_path / "escape.db"))
        db.insert({"status": 'Charging, "fast"'}, device_id="dev1")
        text = db.export_csv(device_id="dev1")
        assert '"Charging, ""fast"""' in text

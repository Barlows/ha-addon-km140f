"""Tests for SQLite persistence, schema migration, and graceful failure."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from km140f_app.persistence import DataPersistence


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
        assert db.cleanup_old_data(30) == 0

"""Mutable per-device bridge state."""

from __future__ import annotations

from typing import Any


class BridgeState:
    """Mutable per-device state; accessed under the owning bridge's lock."""

    def __init__(self) -> None:
        self.tcp_connected: bool = False
        self.last_published_values: dict[str, Any] = {}
        self.last_heartbeat_time: float = 0.0
        # Time of the last bytes received from the monitor, valid or not.
        self.last_data_time: float = 0.0
        # Time of the last successfully parsed frame of any type.
        self.last_valid_data_time: float = 0.0
        # Time of the last valid battery (:A) frame. Health checks use this so
        # a stream of malformed or energy-only frames cannot mask a dead
        # battery measurement.
        self.last_valid_battery_time: float = 0.0
        self.last_valid_energy_time: float = 0.0
        self.metrics: dict[str, int] = {
            "tcp_reconnects": 0,
            "frames_received": 0,
            "frames_invalid": 0,
            "bytes_received": 0,
        }
        self.alerts: dict[str, float] = {}  # stable alert key -> last log time
        self.last_persist_time: float = 0.0
        self.last_cleanup_time: float = 0.0
        self.last_diagnostics_time: float = 0.0
        self.nominal_voltage: float = 0.0
        self.volts_min: float = 0.0
        self.volts_max: float = 0.0
        self.volts_auto: bool = True
        self.active_alerts: list[str] = []
        self.alert_state: str = "ok"
        self.pending_nominal: float = 0.0
        self.pending_count: int = 0
        self.last_error: str = ""

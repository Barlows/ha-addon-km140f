"""Per-device TCP-to-MQTT bridge."""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from dataclasses import replace
from typing import Any

from .alerts import evaluate_alerts, update_voltage_class
from .config import Config, DeviceSpec
from .discovery import (
    alert_state_topic,
    alerts_topic,
    availability_topic,
    diagnostics_topic,
    state_topic,
)
from .mqtt import MqttPublisher, build_mqtt_client
from .persistence import DataPersistence
from .protocol import MAX_LINE_BYTES, extract_lines, parse_frame
from .state import BridgeState

log = logging.getLogger("km140f.bridge")

__all__ = [
    "BridgeManager",
    "BridgeState",
    "DeviceBridge",
    "MqttPublisher",
    "build_discovery_components",
    "build_mqtt_client",
]


class DeviceBridge:
    """Connects to one KM140F monitor, parses frames and publishes its data."""

    def __init__(
        self,
        spec: DeviceSpec,
        config: Config,
        publisher: MqttPublisher,
        persistence: DataPersistence | None = None,
    ) -> None:
        self.spec = spec
        self.config = config
        self.publisher = publisher
        self.persistence = persistence
        self.state = BridgeState()
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None
        self._rx_buffer = b""
        self._thread: threading.Thread | None = None
        self._session_got_data = False
        self._last_alert_signature: tuple[str, ...] | None = None
        self.start_time = time.monotonic()

        self._nominal_override = (
            spec.nominal_voltage
            if spec.nominal_voltage is not None
            else config.nominal_voltage
        )
        self._chemistry = spec.battery_chemistry or config.battery_chemistry
        self._capacity_ah = (
            spec.capacity_ah
            if spec.capacity_ah is not None
            else config.battery_capacity_ah
        )
        alert_config = config
        if spec.alert_soc_min is not None:
            alert_config = replace(alert_config, alert_soc_min=spec.alert_soc_min)
        if spec.alert_soc_recovery is not None:
            alert_config = replace(
                alert_config, alert_soc_recovery=spec.alert_soc_recovery
            )
        self._alert_config = alert_config

    @property
    def state_topic(self) -> str:
        return state_topic(self.spec.device_id)

    @property
    def availability_topic(self) -> str:
        return availability_topic(self.spec.device_id)

    @property
    def alert_state_topic(self) -> str:
        return alert_state_topic(self.spec.device_id)

    @property
    def alerts_topic(self) -> str:
        return alerts_topic(self.spec.device_id)

    @property
    def diagnostics_topic(self) -> str:
        return diagnostics_topic(self.spec.device_id)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.clear_inactive_alerts()
        self._thread = threading.Thread(
            target=self._run,
            name=f"tcp-{self.spec.device_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        with self._lock:
            sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def is_tcp_connected(self) -> bool:
        with self._lock:
            return self.state.tcp_connected

    # --- publishing / alerts ------------------------------------------------

    def publish_state(self, data: dict[str, Any]) -> bool:
        with self._lock:
            if self.state.nominal_voltage and "nominal_voltage" not in data:
                data = {**data, "nominal_voltage": self.state.nominal_voltage}
            now = time.monotonic()
            should_publish = (
                self.state.last_heartbeat_time == 0.0
                or now - self.state.last_heartbeat_time
                >= self.config.throttle_heartbeat_interval
            )
            if should_publish:
                self.state.last_heartbeat_time = now
            for key, value in data.items():
                if (
                    key not in self.state.last_published_values
                    or self.state.last_published_values[key] != value
                ):
                    self.state.last_published_values[key] = value
                    should_publish = True
            if not should_publish:
                return True
            payload = json.dumps(self.state.last_published_values)
            snapshot = dict(self.state.last_published_values)
        published = self.publisher.publish(self.state_topic, payload, retain=True)
        if not published:
            self._write_fallback({"device_id": self.spec.device_id, **snapshot})
        return published

    def _write_fallback(self, data: dict[str, Any]) -> None:
        path = self.config.fallback_file_path
        if not path:
            return
        try:
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            if (
                os.path.exists(path)
                and os.path.getsize(path) >= self.config.fallback_max_bytes
            ):
                try:
                    os.replace(path, f"{path}.1")
                except OSError:
                    pass
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(data) + "\n")
            log.debug("Wrote data to fallback file: %s", path)
        except OSError as exc:
            log.warning("Failed to write to fallback file: %s", exc)

    def update_voltage_class(self, voltage: float) -> None:
        """Latch nominal voltage using the configured profile and overrides."""
        with self._lock:
            update_voltage_class(
                self.state,
                self._alert_config,
                voltage,
                self._nominal_override,
                self._chemistry,
            )

    def clear_inactive_alerts(self) -> None:
        """Clear stale retained alert state when alerts are disabled.

        A previously retained ``alert`` can otherwise stay latched in Home
        Assistant forever once ``enable_alerts`` is turned off, because no code
        ever publishes an inactive transition. This resets local state and, on
        the first call, publishes retained ``ok``/inactive payloads so the
        broker reflects the disabled state even if no battery frame arrives.
        """
        if self._alert_config.enable_alerts:
            return
        with self._lock:
            signature: tuple[str, ...] = ()
            alert_state = "ok"
            should_publish = (
                signature != self._last_alert_signature
                or alert_state != self.state.alert_state
            )
            self._last_alert_signature = signature
            self.state.active_alerts = []
            self.state.alert_state = alert_state
            payload = {
                "active": False,
                "count": 0,
                "alerts": [],
                "details": [],
                "nominal_voltage": self.state.nominal_voltage,
                "battery_chemistry": self._chemistry,
            }

        if should_publish:
            self.publisher.publish(self.alert_state_topic, alert_state, retain=True)
            self.publisher.publish(self.alerts_topic, json.dumps(payload), retain=True)

    def check_alerts(
        self,
        data: dict[str, Any],
        *,
        refresh_voltage_class: bool = True,
    ) -> list[str]:
        """Evaluate thresholds and publish alert state only when it changes."""
        if not self._alert_config.enable_alerts:
            self.clear_inactive_alerts()
            return []

        now = time.monotonic()
        with self._lock:
            evaluation = evaluate_alerts(
                self.state,
                self._alert_config,
                data,
                self._nominal_override,
                self._chemistry,
                refresh_voltage_class=refresh_voltage_class,
            )
            details_by_key = dict(
                zip(evaluation.active_keys, evaluation.details, strict=False)
            )
            for key in evaluation.active_keys:
                last_logged = self.state.alerts.get(key)
                if (
                    last_logged is None
                    or now - last_logged >= self._alert_config.alert_cooldown
                ):
                    self.state.alerts[key] = now
                    log.warning(
                        "ALERT [%s]: %s",
                        self.spec.device_id,
                        details_by_key.get(key, key),
                    )

            signature = tuple(evaluation.active_keys)
            alert_state = evaluation.state
            should_publish = (
                signature != self._last_alert_signature
                or alert_state != self.state.alert_state
            )
            self._last_alert_signature = signature
            self.state.active_alerts = evaluation.active_keys
            self.state.alert_state = alert_state
            payload = {
                "active": bool(evaluation.active_keys),
                "count": len(evaluation.active_keys),
                "alerts": evaluation.active_keys,
                "details": evaluation.details,
                "nominal_voltage": self.state.nominal_voltage,
                "battery_chemistry": self._chemistry,
            }

        if should_publish:
            self.publisher.publish(self.alert_state_topic, alert_state, retain=True)
            self.publisher.publish(self.alerts_topic, json.dumps(payload), retain=True)
        return list(signature)

    def _connection_quality_locked(self) -> float:
        received = self.state.metrics.get("frames_received", 0)
        invalid = self.state.metrics.get("frames_invalid", 0)
        total = received + invalid
        if total == 0:
            return 100.0 if self.state.tcp_connected else 0.0
        return round(received / total * 100.0, 1)

    def build_diagnostics(self) -> dict[str, Any]:
        """Return a diagnostic snapshot suitable for MQTT and the web UI."""
        now = time.monotonic()
        with self._lock:
            state = self.state
            metrics = dict(state.metrics)
            age = (
                round(now - state.last_valid_data_time, 1)
                if state.last_valid_data_time
                else None
            )
            diagnostics: dict[str, Any] = {
                "monitor_connected": 1 if state.tcp_connected else 0,
                "last_valid_reading_age": age,
                "connection_quality": self._connection_quality_locked(),
                "tcp_reconnects": metrics.get("tcp_reconnects", 0),
                "frames_received": metrics.get("frames_received", 0),
                "frames_invalid": metrics.get("frames_invalid", 0),
                "nominal_voltage": state.nominal_voltage,
                "battery_chemistry": self._chemistry,
                "battery_capacity_ah": self._capacity_ah,
                "alert_state": state.alert_state,
                "active_alert_count": len(state.active_alerts),
                "last_error": state.last_error,
                "uptime": round(now - self.start_time, 0),
            }
        publisher_snapshot = self.publisher.snapshot()
        publisher_metrics = publisher_snapshot.get("metrics", {})
        diagnostics.update(
            {
                "mqtt_reconnects": publisher_metrics.get("mqtt_reconnects", 0),
                "buffered_messages": publisher_snapshot.get("buffer_size", 0),
                "dropped_messages": publisher_metrics.get("messages_dropped", 0),
                "database_available": (
                    1
                    if self.persistence is not None and self.persistence.available
                    else 0
                ),
            }
        )
        return diagnostics

    def publish_diagnostics(self, force: bool = False) -> None:
        """Publish diagnostics on the configured interval (or when forced)."""
        now = time.monotonic()
        with self._lock:
            interval = self.config.diagnostics_interval
            if (
                not force
                and self.state.last_diagnostics_time
                and now - self.state.last_diagnostics_time < interval
            ):
                return
            self.state.last_diagnostics_time = now
        payload = self.build_diagnostics()
        self.publisher.publish(self.diagnostics_topic, json.dumps(payload), retain=True)

    # --- data pipeline ------------------------------------------------------

    @staticmethod
    def _frame_type(data: dict[str, Any]) -> str:
        if set(data).issubset({"charge_kwh", "discharge_kwh"}):
            return "energy"
        return "battery"

    def handle_data(self, data: dict[str, Any], frame_type: str | None = None) -> None:
        if frame_type is None:
            frame_type = self._frame_type(data)
        if frame_type == "battery" and data.get("voltage") is not None:
            self.update_voltage_class(float(data["voltage"]))
        self.publish_state(data)
        if frame_type == "battery":
            self.check_alerts(data, refresh_voltage_class=False)
        self._maybe_persist(data)
        self.publish_diagnostics()

    def _maybe_persist(self, data: dict[str, Any]) -> None:
        if self.persistence is None:
            return
        now = time.monotonic()
        with self._lock:
            state = self.state
            do_persist = (
                state.last_persist_time == 0.0
                or now - state.last_persist_time >= self.config.db_write_interval
            )
            merged: dict[str, Any] = {}
            if do_persist:
                state.last_persist_time = now
                merged = {**state.last_published_values, **data}
            do_cleanup = (
                state.last_cleanup_time == 0.0
                or now - state.last_cleanup_time >= self.config.db_cleanup_interval
            )
            if do_cleanup:
                state.last_cleanup_time = now
        if do_persist:
            self.persistence.insert(merged, device_id=self.spec.device_id)
        if do_cleanup:
            self.persistence.cleanup_old_data(self.config.db_retention_days)
            log.debug(
                "Purged sensor data older than %d days",
                self.config.db_retention_days,
            )

    # --- TCP loop -----------------------------------------------------------

    def _run(self) -> None:
        delay = self.config.reconnect_delay
        while not self._stop_event.is_set():
            self._session_got_data = False
            try:
                self._stream()
            except (OSError, ConnectionError, ValueError) as exc:
                if self._stop_event.is_set():
                    break
                with self._lock:
                    self.state.last_error = str(exc)
                if self._session_got_data:
                    # Successful data flow resets the backoff for next time.
                    delay = self.config.reconnect_delay
                log.error(
                    "TCP error for %s (%s): %s; reconnecting in %ds",
                    self.spec.device_id,
                    self.spec.host,
                    exc,
                    delay,
                )
            except Exception as exc:
                # One bad read must not end polling for this monitor.
                if self._stop_event.is_set():
                    break
                with self._lock:
                    self.state.last_error = str(exc)
                log.exception(
                    "Unexpected error for %s (%s); reconnecting in %ds",
                    self.spec.device_id,
                    self.spec.host,
                    delay,
                )
            else:
                continue
            if self._stop_event.wait(delay):
                break
            delay = min(delay * 2, self.config.max_reconnect_delay)

    def _stream(self) -> None:
        sock: socket.socket | None = None
        try:
            log.info(
                "Connecting to monitor %s at %s:%d",
                self.spec.device_id,
                self.spec.host,
                self.config.monitor_port,
            )
            sock = socket.create_connection(
                (self.spec.host, self.config.monitor_port),
                timeout=min(10, self.config.socket_timeout),
            )
            sock.settimeout(self.config.socket_timeout)
            connected_at = time.monotonic()
            with self._lock:
                self._sock = sock
                self.state.tcp_connected = True
                self.state.metrics["tcp_reconnects"] += 1
                self.state.last_data_time = connected_at
                self.state.last_valid_data_time = connected_at
                self.state.last_valid_battery_time = connected_at
                self.state.last_error = ""
            if self._stop_event.is_set():
                return
            self.publisher.publish(self.availability_topic, "online", retain=True)
            self.publish_diagnostics(force=True)
            log.info("Bridge %s is now ONLINE", self.spec.device_id)

            # Health is measured by valid battery frames, not raw bytes, so a
            # malfunctioning monitor cannot stay "healthy" by sending garbage.
            last_valid_battery = connected_at
            last_c_request = 0.0
            self._rx_buffer = b""

            while not self._stop_event.is_set():
                now = time.monotonic()
                if now - last_valid_battery >= self.config.stale_timeout:
                    raise ConnectionError(
                        f"No valid battery data for {self.config.stale_timeout}s"
                    )

                if now - last_c_request >= self.config.poll_c_interval:
                    try:
                        sock.sendall(b":C\n")
                        last_c_request = now
                    except OSError as exc:
                        raise ConnectionError(
                            f"Failed to send :C poll command: {exc}"
                        ) from exc

                try:
                    chunk = sock.recv(512)
                except TimeoutError:
                    if self._stop_event.is_set():
                        break
                    try:
                        sock.sendall(b":A\n")
                        continue
                    except OSError as exc:
                        raise ConnectionError(
                            f"Keepalive heartbeat failed: {exc}"
                        ) from exc
                except OSError as exc:
                    if self._stop_event.is_set():
                        break
                    raise ConnectionError(f"Socket read error: {exc}") from exc

                if not chunk:
                    raise ConnectionResetError("Connection closed by monitor")

                received_at = time.monotonic()
                with self._lock:
                    self.state.last_data_time = received_at
                    self.state.metrics["bytes_received"] += len(chunk)

                lines, self._rx_buffer, dropped = extract_lines(
                    self._rx_buffer + chunk, MAX_LINE_BYTES
                )
                if dropped:
                    with self._lock:
                        self.state.metrics["frames_invalid"] += 1
                    log.warning(
                        "Dropped oversized or malformed line from %s",
                        self.spec.device_id,
                    )
                for line_bytes in lines:
                    line_str = line_bytes.decode("ascii", errors="replace").strip()
                    if not line_str:
                        continue
                    parsed = parse_frame(line_str)
                    if parsed is None:
                        with self._lock:
                            self.state.metrics["frames_invalid"] += 1
                        continue
                    frame_type, data = parsed
                    frame_at = time.monotonic()
                    with self._lock:
                        self.state.metrics["frames_received"] += 1
                        self.state.last_valid_data_time = frame_at
                        if frame_type == "battery":
                            self.state.last_valid_battery_time = frame_at
                            last_valid_battery = frame_at
                        else:
                            self.state.last_valid_energy_time = frame_at
                    self._session_got_data = True
                    self.handle_data(data, frame_type)
        finally:
            with self._lock:
                if self._sock is sock:
                    self._sock = None
                was_connected = self.state.tcp_connected
                self.state.tcp_connected = False
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            if was_connected and not self._stop_event.is_set():
                self.publisher.publish(self.availability_topic, "offline", retain=True)
                self.publish_diagnostics(force=True)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            age = (
                time.monotonic() - self.state.last_data_time
                if self.state.last_data_time
                else None
            )
            valid_age = (
                time.monotonic() - self.state.last_valid_data_time
                if self.state.last_valid_data_time
                else None
            )
            return {
                "device_id": self.spec.device_id,
                "device_name": self.spec.device_name,
                "host": self.spec.host,
                "tcp_connected": self.state.tcp_connected,
                "last_published_values": dict(self.state.last_published_values),
                "active_alerts": list(self.state.active_alerts),
                "alert_state": self.state.alert_state,
                "nominal_voltage": self.state.nominal_voltage,
                "volts_min": self.state.volts_min,
                "volts_max": self.state.volts_max,
                "battery_chemistry": self._chemistry,
                "battery_capacity_ah": self._capacity_ah,
                "metrics": dict(self.state.metrics),
                "connection_quality": self._connection_quality_locked(),
                "last_data_age": age,
                "last_valid_data_age": valid_age,
                "last_error": self.state.last_error,
            }


def build_discovery_components() -> list[str]:
    """Return component UIDs for logging (kept small to avoid payload rebuild)."""
    from .discovery import ALERT_STATE_SENSOR, DIAGNOSTIC_SENSORS, SENSORS, TEXT_SENSORS

    return (
        [s["uid"] for s in SENSORS]
        + [s["uid"] for s in TEXT_SENSORS]
        + [ALERT_STATE_SENSOR["uid"]]
        + [s["uid"] for s in DIAGNOSTIC_SENSORS]
    )


# BridgeManager lives in manager.py; re-exported here for backwards compatibility.
from .manager import BridgeManager

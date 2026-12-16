"""TCP-to-MQTT bridge, MQTT publisher, and multi-device manager."""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

import paho.mqtt.client as mqtt

from .config import Config, DeviceSpec, build_device_specs, load_config
from .discovery import (
    HA_STATUS_TOPIC,
    alert_state_topic,
    alerts_topic,
    availability_topic,
    publish_discovery,
    state_topic,
)
from .persistence import DataPersistence
from .protocol import MAX_LINE_BYTES, detect_voltage_class, extract_lines, parse_line

log = logging.getLogger("km140f.bridge")


def build_mqtt_client(config: Config) -> mqtt.Client:
    """Create a paho MQTT client (v2 callback API) from config."""
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=config.device_id)
    if config.mqtt_user:
        client.username_pw_set(config.mqtt_user, config.mqtt_pass)

    if config.mqtt_use_tls:
        if config.mqtt_tls_ca_cert:
            client.tls_set(ca_certs=config.mqtt_tls_ca_cert)
        else:
            client.tls_set()
        log.info("MQTT TLS enabled")

    client.will_set(availability_topic(config.device_id), "offline", retain=True)
    return client


class MqttPublisher:
    """Thread-safe MQTT publishing with reconnect buffering of latest values.

    The buffer keeps only the newest payload per topic. On reconnect the
    latest discovery/availability/state values are flushed instead of replaying
    a long queue of stale snapshots.
    """

    def __init__(
        self,
        config: Config,
        client: mqtt.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._clock = clock
        self._lock = threading.RLock()
        self._client = client if client is not None else build_mqtt_client(config)
        self._connected = False
        self._buffer: OrderedDict[str, tuple[str, bool]] = OrderedDict()
        self._flushing = False
        self.metrics: dict[str, int] = {
            "mqtt_reconnects": 0,
            "messages_published": 0,
            "messages_buffered": 0,
            "messages_dropped": 0,
            "buffer_size": 0,
        }
        self._on_connected: Callable[[MqttPublisher], None] | None = None
        self._on_birth: Callable[[MqttPublisher], None] | None = None
        self._client.on_connect = self._handle_connect
        self._client.on_disconnect = self._handle_disconnect
        self._client.on_message = self._handle_message

    def set_handlers(
        self,
        on_connected: Callable[[MqttPublisher], None] | None = None,
        on_birth: Callable[[MqttPublisher], None] | None = None,
    ) -> None:
        self._on_connected = on_connected
        self._on_birth = on_birth

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    def start(self) -> None:
        """Start the network loop; paho handles initial connect and retries."""
        self._client.connect_async(
            self.config.mqtt_host,
            self.config.mqtt_port,
            keepalive=self.config.mqtt_keepalive,
        )
        self._client.loop_start()

    def stop(self) -> None:
        """Disconnect cleanly, giving the DISCONNECT packet a chance to flush."""
        try:
            if self.connected:
                self._client.disconnect()
                time.sleep(0.05)
        except (OSError, RuntimeError) as exc:
            log.debug("Error during MQTT disconnect: %s", exc)
        try:
            self._client.loop_stop()
        except (OSError, RuntimeError) as exc:
            log.debug("Error stopping MQTT loop: %s", exc)

    def publish(self, topic: str, payload: str, retain: bool = False) -> bool:
        """Publish a message, buffering the latest payload on failure."""
        with self._lock:
            if not self._connected:
                self._buffer_locked(topic, payload, retain)
                return False
            result = self._client.publish(topic, payload, retain=retain)
            if result.rc != mqtt.MQTT_ERR_SUCCESS:
                log.warning(
                    "Failed to publish %s: rc=%s — buffering latest value",
                    topic,
                    result.rc,
                )
                self._buffer_locked(topic, payload, retain)
                return False
            self.metrics["messages_published"] += 1
            if self._buffer and not self._flushing:
                self._flush_locked()
            return True

    def _buffer_locked(self, topic: str, payload: str, retain: bool) -> None:
        self.metrics["messages_buffered"] += 1
        if topic in self._buffer:
            # Replace an older queued value for the same topic without growing.
            self._buffer.move_to_end(topic)
            self._buffer[topic] = (payload, retain)
            self.metrics["buffer_size"] = len(self._buffer)
            return
        self._buffer[topic] = (payload, retain)
        while len(self._buffer) > self.config.buffer_max_size:
            self._buffer.popitem(last=False)
            self.metrics["messages_dropped"] += 1
        self.metrics["buffer_size"] = len(self._buffer)

    def flush(self) -> None:
        with self._lock:
            self._flush_locked()

    def _flush_locked(self) -> None:
        if not self._connected or self._flushing:
            return
        self._flushing = True
        try:
            while self._buffer:
                topic = next(iter(self._buffer))
                payload, retain = self._buffer[topic]
                result = self._client.publish(topic, payload, retain=retain)
                if result.rc != mqtt.MQTT_ERR_SUCCESS:
                    log.warning("Failed to flush buffered message: rc=%s", result.rc)
                    break
                del self._buffer[topic]
                self.metrics["messages_published"] += 1
            self.metrics["buffer_size"] = len(self._buffer)
        finally:
            self._flushing = False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "connected": self._connected,
                "buffer_size": len(self._buffer),
                "metrics": dict(self.metrics),
            }

    # --- paho callbacks (CallbackAPIVersion.VERSION2) ----------------------

    def _handle_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        del userdata, flags, properties
        if reason_code == 0:
            log.info("MQTT connected")
            with self._lock:
                self._connected = True
                self.metrics["mqtt_reconnects"] += 1
            try:
                client.subscribe(HA_STATUS_TOPIC, qos=1)
                log.debug("Subscribed to %s for birth messages", HA_STATUS_TOPIC)
            except (OSError, RuntimeError) as exc:
                log.warning("Failed to subscribe to HA status topic: %s", exc)
            if self._on_connected is not None:
                try:
                    self._on_connected(self)
                except (OSError, RuntimeError) as exc:
                    log.warning("Post-connect handler failed: %s", exc)
            self.flush()
        else:
            log.error("MQTT connect failed: %s", reason_code)

    def _handle_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        disconnect_flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        del client, userdata, disconnect_flags, properties
        with self._lock:
            self._connected = False
        if reason_code != 0:
            log.warning(
                "MQTT disconnected unexpectedly: %s — will auto-reconnect",
                reason_code,
            )
        else:
            log.info("MQTT disconnected cleanly")

    def _handle_message(
        self, client: mqtt.Client, userdata: Any, msg: mqtt.MQTTMessage
    ) -> None:
        del client, userdata
        payload = msg.payload.decode("utf-8", errors="replace").strip()
        if payload == "online":
            log.info("HA birth message received — republishing discovery")
            if self._on_birth is not None:
                try:
                    self._on_birth(self)
                except (OSError, RuntimeError) as exc:
                    log.warning("Birth handler failed: %s", exc)


class BridgeState:
    """Mutable per-device state; accessed under the owning bridge's lock."""

    def __init__(self) -> None:
        self.tcp_connected: bool = False
        self.last_published_values: dict[str, Any] = {}
        self.last_heartbeat_time: float = 0.0
        self.last_data_time: float = 0.0
        self.metrics: dict[str, int] = {"tcp_reconnects": 0}
        self.alerts: dict[str, float] = {}  # stable alert key -> last log time
        self.last_persist_time: float = 0.0
        self.last_cleanup_time: float = 0.0
        self.nominal_voltage: float = 0.0
        self.volts_min: float = 0.0
        self.volts_max: float = 0.0
        self.volts_auto: bool = True
        self.active_alerts: list[str] = []
        self.alert_state: str = "ok"
        self.pending_nominal: float = 0.0
        self.pending_count: int = 0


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

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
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
        """Latch nominal voltage after two consistent observations.

        Thresholds are kept in sync with the latched nominal value, never with
        a transient reading from a different band.
        """
        nominal, low, high = detect_voltage_class(voltage)
        with self._lock:
            state = self.state
            if state.nominal_voltage == 0.0:
                if state.pending_nominal == nominal:
                    state.pending_count += 1
                else:
                    state.pending_nominal = nominal
                    state.pending_count = 1
                if state.pending_count >= 2:
                    state.nominal_voltage = nominal
                    state.volts_min = low
                    state.volts_max = high
                    state.pending_nominal = 0.0
                    state.pending_count = 0
                return

            outside_latched = (
                abs(voltage - state.nominal_voltage) / state.nominal_voltage > 0.5
            )
            if outside_latched:
                if state.pending_nominal == nominal:
                    state.pending_count += 1
                else:
                    state.pending_nominal = nominal
                    state.pending_count = 1
                if state.pending_count >= 2:
                    state.nominal_voltage = nominal
                    state.volts_min = low
                    state.volts_max = high
                    state.pending_nominal = 0.0
                    state.pending_count = 0
            else:
                state.pending_nominal = 0.0
                state.pending_count = 0

    def check_alerts(self, data: dict[str, Any]) -> list[str]:
        """Evaluate thresholds and publish alert state only when it changes."""
        if not self.config.enable_alerts:
            return []

        now = time.monotonic()
        with self._lock:
            state = self.state
            voltage = data.get("voltage")
            if voltage is not None:
                self.update_voltage_class(float(voltage))

            active_details: list[tuple[str, str]] = []
            if voltage is not None:
                vmin = self.config.alert_voltage_min
                if vmin is None and state.nominal_voltage:
                    vmin = state.volts_min
                vmax = self.config.alert_voltage_max
                if vmax is None and state.nominal_voltage:
                    vmax = state.volts_max
                if vmin is not None and voltage < vmin:
                    active_details.append(
                        ("voltage_low", f"voltage_low: {voltage}V < {vmin}V")
                    )
                elif vmax is not None and voltage > vmax:
                    active_details.append(
                        ("voltage_high", f"voltage_high: {voltage}V > {vmax}V")
                    )

            soc = data.get("soc")
            if soc is not None and soc < self.config.alert_soc_min:
                active_details.append(
                    ("soc_low", f"soc_low: {soc}% < {self.config.alert_soc_min}%")
                )

            for key, detail in active_details:
                last_logged = state.alerts.get(key)
                if (
                    last_logged is None
                    or now - last_logged >= self.config.alert_cooldown
                ):
                    state.alerts[key] = now
                    log.warning("ALERT [%s]: %s", self.spec.device_id, detail)

            active_keys = [key for key, _detail in active_details]
            signature = tuple(active_keys)
            alert_state = "alert" if active_keys else "ok"
            should_publish = (
                signature != self._last_alert_signature
                or alert_state != state.alert_state
            )
            self._last_alert_signature = signature
            state.active_alerts = active_keys
            state.alert_state = alert_state
            payload = {
                "active": bool(active_keys),
                "count": len(active_keys),
                "alerts": active_keys,
                "details": [detail for _key, detail in active_details],
                "nominal_voltage": state.nominal_voltage,
            }

        if should_publish:
            self.publisher.publish(self.alert_state_topic, alert_state, retain=True)
            self.publisher.publish(self.alerts_topic, json.dumps(payload), retain=True)
        return list(signature)

    # --- data pipeline ------------------------------------------------------

    def handle_data(self, data: dict[str, Any]) -> None:
        self.publish_state(data)
        self.check_alerts(data)
        self._maybe_persist(data)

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
            with self._lock:
                self._sock = sock
                self.state.tcp_connected = True
                self.state.metrics["tcp_reconnects"] += 1
            if self._stop_event.is_set():
                return
            self.publisher.publish(self.availability_topic, "online", retain=True)
            log.info("Bridge %s is now ONLINE", self.spec.device_id)

            last_data_time = time.monotonic()
            last_c_request = 0.0
            self._rx_buffer = b""

            while not self._stop_event.is_set():
                now = time.monotonic()
                if now - last_data_time >= self.config.stale_timeout:
                    raise ConnectionError(
                        f"No data received for {self.config.stale_timeout}s"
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

                last_data_time = time.monotonic()
                with self._lock:
                    self.state.last_data_time = last_data_time

                lines, self._rx_buffer, dropped = extract_lines(
                    self._rx_buffer + chunk, MAX_LINE_BYTES
                )
                if dropped:
                    log.warning(
                        "Dropped oversized or malformed line from %s",
                        self.spec.device_id,
                    )
                for line_bytes in lines:
                    line_str = line_bytes.decode("ascii", errors="replace").strip()
                    data = parse_line(line_str)
                    if data:
                        self._session_got_data = True
                        self.handle_data(data)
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

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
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
                "metrics": dict(self.state.metrics),
                "last_data_age": (
                    time.monotonic() - self.state.last_data_time
                    if self.state.last_data_time
                    else None
                ),
            }


class BridgeManager:
    """Owns the MQTT publisher and one DeviceBridge per configured monitor."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._lock = threading.RLock()
        self.publisher: MqttPublisher | None = None
        self.bridges: list[DeviceBridge] = []
        self.persistence: DataPersistence | None = None
        self.start_time = time.monotonic()
        self._started = False

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._build_locked()
            self._started = True

    def _build_locked(self) -> None:
        if self.config.enable_persistence:
            self.persistence = DataPersistence(self.config.db_path)
            if self.persistence.available:
                log.info("Data persistence enabled: %s", self.config.db_path)
        else:
            self.persistence = None
        publisher = MqttPublisher(self.config)
        publisher.set_handlers(
            on_connected=self._on_mqtt_connected, on_birth=self._on_ha_birth
        )
        self.publisher = publisher
        self.bridges = [
            DeviceBridge(spec, self.config, publisher, self.persistence)
            for spec in build_device_specs(self.config)
        ]
        publisher.start()
        for bridge in self.bridges:
            bridge.start()

    def _on_mqtt_connected(self, publisher: MqttPublisher) -> None:
        with self._lock:
            bridges = list(self.bridges)
            config = self.config
        for bridge in bridges:
            publish_discovery(
                publisher.publish,
                bridge.spec.device_id,
                bridge.spec.device_name,
                config.sw_version,
            )
            log.info(
                "Published device discovery for %s (%d components)",
                bridge.spec.device_id,
                len(build_discovery_components()),
            )
            if bridge.is_tcp_connected():
                publisher.publish(bridge.availability_topic, "online", retain=True)

    def _on_ha_birth(self, publisher: MqttPublisher) -> None:
        with self._lock:
            bridges = list(self.bridges)
            config = self.config
        for bridge in bridges:
            publish_discovery(
                publisher.publish,
                bridge.spec.device_id,
                bridge.spec.device_name,
                config.sw_version,
            )
            if bridge.is_tcp_connected():
                publisher.publish(bridge.availability_topic, "online", retain=True)

    def reload(self, environ: dict[str, str] | None = None) -> bool:
        """Reload config from the environment and rebuild all connections."""
        new_config, errors = load_config(environ)
        if errors:
            for error in errors:
                log.error("Configuration error during reload: %s", error)
            log.error("Reload aborted; keeping existing configuration")
            return False

        with self._lock:
            old_bridges = self.bridges
            old_publisher = self.publisher
            self.bridges = []
            self.publisher = None
        self._stop_components(old_bridges, old_publisher)

        with self._lock:
            self.config = new_config
            if self._started:
                self._build_locked()
        log.info(
            "Configuration reloaded: %d monitor(s), MQTT %s:%d",
            len(new_config.monitor_hosts),
            new_config.mqtt_host,
            new_config.mqtt_port,
        )
        return True

    def _stop_components(
        self, bridges: list[DeviceBridge], publisher: MqttPublisher | None
    ) -> None:
        for bridge in bridges:
            bridge.stop()
        if publisher is not None:
            publisher.stop()

    def shutdown(self) -> None:
        with self._lock:
            bridges = self.bridges
            publisher = self.publisher
            self.bridges = []
            self.publisher = None
            self._started = False
        for bridge in bridges:
            bridge.stop()
        if publisher is not None:
            for bridge in bridges:
                publisher.publish(bridge.availability_topic, "offline", retain=True)
            if publisher.connected:
                time.sleep(0.05)
            publisher.stop()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            bridges = list(self.bridges)
            publisher = self.publisher
            persistence = self.persistence
        devices = [bridge.snapshot() for bridge in bridges]
        pub = (
            publisher.snapshot()
            if publisher is not None
            else {
                "connected": False,
                "buffer_size": 0,
                "metrics": {
                    "mqtt_reconnects": 0,
                    "messages_published": 0,
                    "messages_buffered": 0,
                    "messages_dropped": 0,
                    "buffer_size": 0,
                },
            }
        )
        metrics = {
            "mqtt_reconnects": pub["metrics"].get("mqtt_reconnects", 0),
            "messages_published": pub["metrics"].get("messages_published", 0),
            "messages_buffered": pub["metrics"].get("messages_buffered", 0),
            "messages_dropped": pub["metrics"].get("messages_dropped", 0),
        }
        healthy = (
            bool(pub["connected"])
            and bool(devices)
            and all(bool(device["tcp_connected"]) for device in devices)
        )
        return {
            "uptime": time.monotonic() - self.start_time,
            "healthy": healthy,
            "mqtt_connected": bool(pub["connected"]),
            "buffer_size": pub["buffer_size"],
            "metrics": metrics,
            "devices": devices,
            "persistence_available": (
                persistence.available if persistence is not None else None
            ),
        }


def build_discovery_components() -> list[str]:
    """Return component UIDs for logging (kept small to avoid payload rebuild)."""
    from .discovery import SENSORS, TEXT_SENSORS

    return (
        [s["uid"] for s in SENSORS] + [s["uid"] for s in TEXT_SENSORS] + ["alert_state"]
    )

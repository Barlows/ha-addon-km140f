"""Multi-device orchestration for the KM140F bridge."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .config import (
    Config,
    build_device_specs,
    load_config,
    load_runtime_environ,
)
from .discovery import bridge_availability_topic, publish_discovery
from .mqtt import MqttPublisher
from .persistence import DataPersistence

if TYPE_CHECKING:
    from .bridge import DeviceBridge

log = logging.getLogger("km140f.manager")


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
        self._diag_stop: threading.Event | None = None
        self._diag_thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._build_locked()
            self._started = True

    def _build_locked(self) -> None:
        from .bridge import DeviceBridge

        specs = build_device_specs(self.config)
        if self.config.enable_persistence:
            default_device_id = specs[0].device_id if specs else self.config.device_id
            self.persistence = DataPersistence(
                self.config.db_path, default_device_id=default_device_id
            )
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
            for spec in specs
        ]
        publisher.start()
        for bridge in self.bridges:
            bridge.start()
        self._start_diagnostics_locked()

    def _start_diagnostics_locked(self) -> None:
        stop = threading.Event()
        self._diag_stop = stop
        interval = self.config.diagnostics_interval

        def loop() -> None:
            while not stop.wait(interval):
                with self._lock:
                    bridges = list(self.bridges)
                for bridge in bridges:
                    bridge.publish_diagnostics(force=True)

        thread = threading.Thread(target=loop, name="km140f-diagnostics", daemon=True)
        self._diag_thread = thread
        thread.start()

    def _stop_diagnostics_locked(self) -> None:
        stop = self._diag_stop
        thread = self._diag_thread
        self._diag_stop = None
        self._diag_thread = None
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _bridge_availability_topic(self) -> str:
        return bridge_availability_topic(self.config.device_id)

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
                config.device_id,
            )
            log.info(
                "Published device discovery for %s (%d components)",
                bridge.spec.device_id,
                len(_discovery_component_ids()),
            )
        # Reconcile every per-device availability topic before declaring the
        # bridge online. A broker may still retain "online" from before an
        # ungraceful restart, so disconnected monitors must be explicitly reset.
        for bridge in bridges:
            publisher.publish(
                bridge.availability_topic,
                "online" if bridge.is_tcp_connected() else "offline",
                retain=True,
            )
        for bridge in bridges:
            bridge.publish_diagnostics(force=True)
        publisher.publish(self._bridge_availability_topic(), "online", retain=True)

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
                config.device_id,
            )
        for bridge in bridges:
            publisher.publish(
                bridge.availability_topic,
                "online" if bridge.is_tcp_connected() else "offline",
                retain=True,
            )
        publisher.publish(self._bridge_availability_topic(), "online", retain=True)

    def reload(self, environ: Mapping[str, str] | None = None) -> bool:
        """Reload options/environment and rebuild all connections."""
        if environ is None:
            try:
                environ = load_runtime_environ()
            except ValueError as exc:
                log.error("Configuration error during reload: %s", exc)
                log.error("Reload aborted; keeping existing configuration")
                return False
        new_config, errors = load_config(environ)
        if errors:
            for error in errors:
                log.error("Configuration error during reload: %s", error)
            log.error("Reload aborted; keeping existing configuration")
            return False

        with self._lock:
            old_bridges = self.bridges
            old_publisher = self.publisher
            old_bridge_topic = self._bridge_availability_topic()
            self.bridges = []
            self.publisher = None
            self._stop_diagnostics_locked()
        self._stop_components(old_bridges, old_publisher, old_bridge_topic)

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
        self,
        bridges: list[DeviceBridge],
        publisher: MqttPublisher | None,
        bridge_availability_topic: str | None = None,
    ) -> None:
        for bridge in bridges:
            bridge.stop()
        if publisher is not None:
            for bridge in bridges:
                publisher.publish(bridge.availability_topic, "offline", retain=True)
            if bridge_availability_topic:
                publisher.publish(bridge_availability_topic, "offline", retain=True)
            if publisher.connected:
                time.sleep(0.05)
            publisher.stop()

    def shutdown(self) -> None:
        with self._lock:
            bridges = self.bridges
            publisher = self.publisher
            bridge_topic = self._bridge_availability_topic()
            self.bridges = []
            self.publisher = None
            self._started = False
            self._stop_diagnostics_locked()
        self._stop_components(bridges, publisher, bridge_topic)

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
        quality_values = [
            float(device.get("connection_quality", 0.0)) for device in devices
        ]
        return {
            "uptime": time.monotonic() - self.start_time,
            "healthy": healthy,
            "mqtt_connected": bool(pub["connected"]),
            "buffer_size": pub["buffer_size"],
            "metrics": metrics,
            "devices": devices,
            "connection_quality": (
                round(sum(quality_values) / len(quality_values), 1)
                if quality_values
                else 0.0
            ),
            "persistence_available": (
                persistence.available if persistence is not None else None
            ),
        }


def _discovery_component_ids() -> list[str]:
    from .bridge import build_discovery_components

    return build_discovery_components()

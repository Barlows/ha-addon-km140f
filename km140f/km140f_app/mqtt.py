"""Thread-safe MQTT publishing with latest-value buffering."""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

import paho.mqtt.client as mqtt

from .config import Config
from .discovery import HA_STATUS_TOPIC, bridge_availability_topic

log = logging.getLogger("km140f.mqtt")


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

    # The Last Will covers the whole add-on. Individual monitor availability is
    # published separately, so HA requires both before an entity is available.
    client.will_set(bridge_availability_topic(config.device_id), "offline", retain=True)
    return client


class MqttPublisher:
    """Thread-safe MQTT publishing with reconnect buffering of latest values.

    The buffer keeps only the newest payload per topic. On reconnect the
    latest discovery/availability/state values are flushed instead of replaying
    a long queue of stale snapshots. A successful publish also discards any
    older buffered value for that topic so new data is never overwritten by a
    stale replay.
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
        self._defer_flush = False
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
            # The value we just published is newer than anything buffered for
            # this topic, so drop the stale copy before flushing the rest.
            if self._buffer.pop(topic, None) is not None:
                self.metrics["buffer_size"] = len(self._buffer)
            if self._buffer and not self._flushing and not self._defer_flush:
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
                with self._lock:
                    self._defer_flush = True
                try:
                    self._on_connected(self)
                except (OSError, RuntimeError) as exc:
                    log.warning("Post-connect handler failed: %s", exc)
                finally:
                    with self._lock:
                        self._defer_flush = False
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

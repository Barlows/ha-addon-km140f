"""Tests for MQTT publisher buffering, alerts, persistence hooks, and retries."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import paho.mqtt.client as mqtt
import pytest
from conftest import MakeConfig, StubPublisher
from km140f_app.bridge import (
    BridgeManager,
    DeviceBridge,
    MqttPublisher,
)
from km140f_app.config import Config, build_device_specs
from km140f_app.discovery import HA_STATUS_TOPIC


class FakeResult:
    def __init__(self, rc: int = 0) -> None:
        self.rc = rc


class FakeClient:
    def __init__(self, rc: int = 0) -> None:
        self.rc = rc
        self.published: list[tuple[str, str, bool]] = []
        self.subscribed: list[tuple[str, int]] = []
        self.connect_calls: list[tuple[str, int, int]] = []
        self.loop_started = False
        self.disconnected = False
        self.on_connect: Any = None
        self.on_disconnect: Any = None
        self.on_message: Any = None

    def publish(self, topic: str, payload: str, retain: bool = False) -> FakeResult:
        if self.rc != 0:
            return FakeResult(self.rc)
        self.published.append((topic, payload, retain))
        return FakeResult(0)

    def subscribe(self, topic: str, qos: int = 0) -> None:
        self.subscribed.append((topic, qos))

    def connect_async(self, host: str, port: int, keepalive: int = 60) -> None:
        self.connect_calls.append((host, port, keepalive))

    def loop_start(self) -> None:
        self.loop_started = True

    def loop_stop(self) -> None:
        self.loop_started = False

    def disconnect(self) -> None:
        self.disconnected = True


class TestMqttPublisher:
    def test_start_and_stop(self, make_config: MakeConfig) -> None:
        client = FakeClient()
        publisher = MqttPublisher(
            make_config(mqtt_keepalive=45), client=cast(Any, client)
        )
        publisher.start()
        assert client.connect_calls == [("core-mosquitto", 1883, 45)]
        assert client.loop_started is True
        publisher._connected = True
        publisher.stop()
        assert client.disconnected is True
        assert client.loop_started is False

    def test_publish_while_disconnected_buffers_latest_per_topic(
        self, make_config: MakeConfig
    ) -> None:
        client = FakeClient()
        publisher = MqttPublisher(
            make_config(buffer_max_size=2), client=cast(Any, client)
        )
        assert publisher.publish("t/state", "first", retain=True) is False
        assert publisher.publish("t/state", "second", retain=True) is False
        assert publisher.publish("t/alerts", "a1", retain=True) is False
        snap = publisher.snapshot()
        assert snap["connected"] is False
        assert snap["buffer_size"] == 2
        assert snap["metrics"]["messages_buffered"] == 3
        assert snap["metrics"]["messages_dropped"] == 0
        # Adding a third distinct topic evicts the oldest one.
        assert publisher.publish("t/other", "x") is False
        snap = publisher.snapshot()
        assert snap["buffer_size"] == 2
        assert snap["metrics"]["messages_buffered"] == 4
        assert snap["metrics"]["messages_dropped"] == 1

    def test_publish_failure_buffers(self, make_config: MakeConfig) -> None:
        client = FakeClient(rc=4)
        publisher = MqttPublisher(make_config(), client=cast(Any, client))
        publisher._connected = True
        assert publisher.publish("t", "v") is False
        assert publisher.snapshot()["buffer_size"] == 1

    def test_connect_flushes_latest_buffered_values(
        self, make_config: MakeConfig
    ) -> None:
        client = FakeClient()
        publisher = MqttPublisher(make_config(), client=cast(Any, client))
        connected: list[MqttPublisher] = []
        publisher.set_handlers(on_connected=connected.append)
        publisher.publish("t/state", "old")
        publisher.publish("t/state", "new")
        publisher.publish("t/alerts", "ok")
        # Paho CallbackAPIVersion.VERSION2 passes 5 positional args.
        publisher._handle_connect(cast(mqtt.Client, client), None, None, 0, None)
        assert connected == [publisher]
        assert publisher.connected is True
        assert client.subscribed == [(HA_STATUS_TOPIC, 1)]
        assert client.published == [
            ("t/state", "new", False),
            ("t/alerts", "ok", False),
        ]
        assert publisher.snapshot()["buffer_size"] == 0
        assert publisher.snapshot()["metrics"]["messages_published"] == 2

    def test_connect_failure_does_not_mark_connected(
        self, make_config: MakeConfig
    ) -> None:
        client = FakeClient()
        publisher = MqttPublisher(make_config(), client=cast(Any, client))
        publisher._handle_connect(cast(mqtt.Client, client), None, None, 5, None)
        assert publisher.connected is False
        assert client.subscribed == []

    def test_disconnect_v2_signature_updates_state(
        self, make_config: MakeConfig
    ) -> None:
        client = FakeClient()
        publisher = MqttPublisher(make_config(), client=cast(Any, client))
        publisher._handle_connect(cast(mqtt.Client, client), None, None, 0, None)
        publisher._handle_disconnect(cast(mqtt.Client, client), None, None, 0, None)
        assert publisher.connected is False
        publisher._handle_connect(cast(mqtt.Client, client), None, None, 0, None)
        publisher._handle_disconnect(cast(mqtt.Client, client), None, None, 7, None)
        assert publisher.connected is False

    def test_birth_message_invokes_handler(self, make_config: MakeConfig) -> None:
        client = FakeClient()
        publisher = MqttPublisher(make_config(), client=cast(Any, client))
        births: list[bool] = []
        publisher.set_handlers(on_birth=lambda _pub: births.append(True))
        message = type("Msg", (), {"payload": b"online"})()
        publisher._handle_message(cast(mqtt.Client, client), None, message)
        assert births == [True]
        message_offline = type("Msg", (), {"payload": b"offline"})()
        publisher._handle_message(cast(mqtt.Client, client), None, message_offline)
        assert births == [True]

    def test_publish_success_flushes_pending_buffer(
        self, make_config: MakeConfig
    ) -> None:
        client = FakeClient()
        publisher = MqttPublisher(make_config(), client=cast(Any, client))
        publisher.publish("t/old", "1")
        publisher._connected = True
        assert publisher.publish("t/new", "2") is True
        assert ("t/old", "1", False) in client.published
        assert ("t/new", "2", False) in client.published
        assert publisher.snapshot()["buffer_size"] == 0


class TestDeviceBridgePublishing:
    def _bridge(self, config: Config, publisher: StubPublisher) -> DeviceBridge:
        spec = build_device_specs(config)[0]
        return DeviceBridge(spec, config, publisher)  # type: ignore[arg-type]

    def test_state_published_on_change_and_heartbeat(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config()
        stub = StubPublisher()
        bridge = self._bridge(config, stub)
        data = {"voltage": 12.5, "current": 1.0, "soc": 80.0}
        bridge.publish_state(data)
        assert len(stub.payloads_for(bridge.state_topic)) == 1
        bridge.state.last_heartbeat_time = time.monotonic()
        bridge.publish_state(data)
        assert len(stub.payloads_for(bridge.state_topic)) == 1
        bridge.publish_state({**data, "voltage": 12.6})
        assert len(stub.payloads_for(bridge.state_topic)) == 2
        # Heartbeat timeout forces republish even without changes.
        bridge.state.last_heartbeat_time = (
            time.monotonic() - config.throttle_heartbeat_interval - 1
        )
        bridge.publish_state({**data, "voltage": 12.6})
        assert len(stub.payloads_for(bridge.state_topic)) == 3
        payload = stub.last_json(bridge.state_topic)
        assert payload["voltage"] == 12.6
        assert payload["current"] == 1.0

    def test_nominal_voltage_injected_into_state(self, make_config: MakeConfig) -> None:
        config = make_config()
        stub = StubPublisher()
        bridge = self._bridge(config, stub)
        bridge.update_voltage_class(52.0)
        bridge.update_voltage_class(52.0)
        bridge.state.last_heartbeat_time = time.monotonic()
        bridge.publish_state({"current": 1.0})
        assert stub.last_json(bridge.state_topic)["nominal_voltage"] == 48.0

    def test_failed_publish_writes_fallback_file(
        self, make_config: MakeConfig, tmp_path: Path
    ) -> None:
        fallback = tmp_path / "nested" / "fallback.jsonl"
        config = make_config(fallback_file_path=str(fallback), fallback_max_bytes=10)
        failing = StubPublisher(connected=False)
        bridge = self._bridge(config, failing)
        bridge.publish_state({"voltage": 12.0})
        lines = fallback.read_text().splitlines()
        assert len(lines) == 1
        record = json.loads(lines[0])
        assert record["device_id"] == "junctek_km140f"
        assert record["voltage"] == 12.0
        # A second write beyond the size limit rotates the existing file.
        bridge.state.last_heartbeat_time = 0.0
        bridge.publish_state({"voltage": 12.1})
        assert fallback.with_name("fallback.jsonl.1").exists()

    def test_fallback_write_failure_is_ignored(
        self, make_config: MakeConfig, tmp_path: Path
    ) -> None:
        directory = tmp_path / "adir"
        directory.mkdir()
        config = make_config(fallback_file_path=str(directory))
        bridge = self._bridge(config, StubPublisher(connected=False))
        bridge.publish_state({"voltage": 12.0})
        # No exception raised; state still tracked.
        assert bridge.state.last_published_values["voltage"] == 12.0


class NoopRunBridge(DeviceBridge):
    """Bridge whose TCP loop returns immediately, so start() needs no network."""

    def _run(self) -> None:
        return


class TestAlerts:
    def _bridge(self, config: Config, publisher: StubPublisher) -> DeviceBridge:
        spec = build_device_specs(config)[0]
        return DeviceBridge(spec, config, publisher)  # type: ignore[arg-type]

    def test_alert_keys_stable_and_published_only_on_change(
        self, make_config: MakeConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.WARNING, logger="km140f.bridge")
        config = make_config(alert_soc_min=20.0, alert_cooldown=300)
        stub = StubPublisher()
        bridge = self._bridge(config, stub)
        assert bridge.check_alerts({"soc": 15.0}) == ["soc_low"]
        assert bridge.check_alerts({"soc": 14.0}) == ["soc_low"]
        # Only the first call should have published state transitions.
        assert stub.payloads_for(bridge.alert_state_topic) == ["alert"]
        payload = stub.last_json(bridge.alerts_topic)
        assert payload["active"] is True
        assert payload["alerts"] == ["soc_low"]
        assert list(bridge.state.alerts.keys()) == ["soc_low"]
        assert any("soc_low" in rec.message for rec in caplog.records)
        # Recovered state publishes once.
        assert bridge.check_alerts({"soc": 85.0}) == []
        assert bridge.check_alerts({"soc": 86.0}) == []
        assert stub.payloads_for(bridge.alert_state_topic) == ["alert", "ok"]
        assert stub.last_json(bridge.alerts_topic)["active"] is False

    def test_cooldown_controls_repeat_logging(
        self, make_config: MakeConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.WARNING, logger="km140f.bridge")
        config = make_config(alert_soc_min=20.0, alert_cooldown=300)
        bridge = self._bridge(config, StubPublisher())
        bridge.check_alerts({"soc": 15.0})
        assert len(caplog.records) == 1
        bridge.check_alerts({"soc": 14.0})
        assert len(caplog.records) == 1
        bridge.state.alerts["soc_low"] = time.monotonic() - 301
        bridge.check_alerts({"soc": 13.0})
        assert len(caplog.records) == 2

    def test_none_soc_does_not_alert(self, make_config: MakeConfig) -> None:
        config = make_config(alert_soc_min=20.0)
        bridge = self._bridge(config, StubPublisher())
        assert bridge.check_alerts({"soc": None}) == []

    def test_alerts_disabled(self, make_config: MakeConfig) -> None:
        config = make_config(enable_alerts=False)
        stub = StubPublisher()
        bridge = self._bridge(config, stub)
        assert bridge.check_alerts({"soc": 1.0}) == []
        assert stub.payloads_for(bridge.alert_state_topic) == ["ok"]
        assert stub.last_json(bridge.alerts_topic)["active"] is False

    def test_explicit_nominal_override_works_with_alerts_disabled(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(enable_alerts=False, nominal_voltage=24.0)
        stub = StubPublisher()
        bridge = self._bridge(config, stub)
        bridge.handle_data({"voltage": 26.0, "soc": 80.0}, "battery")
        assert bridge.state.nominal_voltage == 24.0
        assert stub.last_json(bridge.state_topic)["nominal_voltage"] == 24.0
        assert bridge.build_diagnostics()["nominal_voltage"] == 24.0
        assert stub.payloads_for(bridge.alert_state_topic) == ["ok"]

    def test_auto_nominal_detection_works_with_alerts_disabled(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(enable_alerts=False)
        stub = StubPublisher()
        bridge = self._bridge(config, stub)
        bridge.handle_data({"voltage": 52.0, "soc": 80.0}, "battery")
        assert bridge.state.nominal_voltage == 0.0
        bridge.handle_data({"voltage": 52.0, "soc": 80.0}, "battery")
        assert bridge.state.nominal_voltage == 48.0
        assert stub.last_json(bridge.state_topic)["nominal_voltage"] == 48.0
        assert bridge.build_diagnostics()["nominal_voltage"] == 48.0

    def test_disabled_alerts_clear_retained_state_on_start(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(enable_alerts=False)
        stub = StubPublisher()
        bridge = NoopRunBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        bridge.start()
        assert stub.payloads_for(bridge.alert_state_topic) == ["ok"]
        payload = stub.last_json(bridge.alerts_topic)
        assert payload["active"] is False
        assert payload["count"] == 0
        assert payload["alerts"] == []
        assert payload["details"] == []
        assert "nominal_voltage" in payload
        assert "battery_chemistry" in payload

    def test_disabled_alerts_clear_publishes_only_once(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(enable_alerts=False)
        stub = StubPublisher()
        bridge = self._bridge(config, stub)
        bridge.clear_inactive_alerts()
        bridge.check_alerts({"soc": 1.0})
        bridge.handle_data({"voltage": 12.0, "soc": 80.0}, "battery")
        assert stub.payloads_for(bridge.alert_state_topic) == ["ok"]
        assert len(stub.payloads_for(bridge.alerts_topic)) == 1

    def test_disabled_alerts_reset_latched_alert_state(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(enable_alerts=False)
        stub = StubPublisher()
        bridge = self._bridge(config, stub)
        bridge.state.alert_state = "alert"
        bridge.state.active_alerts = ["soc_low", "voltage_low"]
        bridge._last_alert_signature = ("soc_low", "voltage_low")
        bridge.clear_inactive_alerts()
        assert bridge.state.alert_state == "ok"
        assert bridge.state.active_alerts == []
        assert bridge._last_alert_signature == ()
        assert stub.payloads_for(bridge.alert_state_topic) == ["ok"]
        payload = stub.last_json(bridge.alerts_topic)
        assert payload["active"] is False
        assert payload["count"] == 0
        assert payload["alerts"] == []
        assert payload["details"] == []

    def test_enabled_alerts_never_publish_disabled_reset(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(alert_soc_min=20.0)
        stub = StubPublisher()
        bridge = NoopRunBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        bridge.start()
        assert stub.messages == []
        assert bridge.check_alerts({"soc": 15.0}) == ["soc_low"]
        assert bridge.check_alerts({"soc": 14.0}) == ["soc_low"]
        assert bridge.check_alerts({"soc": 85.0}) == []
        assert stub.payloads_for(bridge.alert_state_topic) == ["alert", "ok"]

    def test_battery_frame_latches_nominal_once_after_two_frames(
        self, make_config: MakeConfig
    ) -> None:
        bridge = self._bridge(make_config(), StubPublisher())
        bridge.handle_data({"voltage": 52.0, "soc": 80.0}, "battery")
        assert bridge.state.nominal_voltage == 0.0
        bridge.handle_data({"voltage": 52.0, "soc": 80.0}, "battery")
        assert bridge.state.nominal_voltage == 48.0

    def test_voltage_class_latches_after_two_observations(
        self, make_config: MakeConfig
    ) -> None:
        bridge = self._bridge(make_config(), StubPublisher())
        bridge.update_voltage_class(12.8)
        assert bridge.state.nominal_voltage == 0.0
        assert bridge.state.volts_min == 0.0
        bridge.update_voltage_class(52.7)
        bridge.update_voltage_class(52.7)
        assert bridge.state.nominal_voltage == 48.0
        assert bridge.state.volts_min == 44.0
        assert bridge.state.volts_max == 57.6

    def test_latched_thresholds_do_not_drift_with_current_reading(
        self, make_config: MakeConfig
    ) -> None:
        stub = StubPublisher()
        bridge = self._bridge(make_config(), stub)
        bridge.update_voltage_class(52.7)
        bridge.update_voltage_class(52.7)
        # A 48 V pack sagging to 40 V is closest to the 36 V band, but must not
        # overwrite the latched 48 V thresholds.
        bridge.update_voltage_class(40.0)
        assert bridge.state.nominal_voltage == 48.0
        assert (bridge.state.volts_min, bridge.state.volts_max) == (44.0, 57.6)
        assert bridge.check_alerts({"voltage": 40.0, "soc": 80.0}) == ["voltage_low"]
        assert bridge.check_alerts({"voltage": 56.0, "soc": 80.0}) == []

    def test_two_consistent_readings_relatch_outside_band(
        self, make_config: MakeConfig
    ) -> None:
        bridge = self._bridge(make_config(), StubPublisher())
        bridge.update_voltage_class(52.7)
        bridge.update_voltage_class(52.7)
        bridge.update_voltage_class(10.0)
        assert bridge.state.nominal_voltage == 48.0
        bridge.update_voltage_class(10.0)
        assert bridge.state.nominal_voltage == 12.0
        assert (bridge.state.volts_min, bridge.state.volts_max) == (11.0, 14.4)

    def test_explicit_thresholds_single_side(self, make_config: MakeConfig) -> None:
        config = make_config(alert_voltage_min=11.5, alert_voltage_max=None)
        stub = StubPublisher()
        bridge = self._bridge(config, stub)
        # Explicit min applies immediately even before the class is latched.
        assert bridge.check_alerts({"voltage": 11.0}) == ["voltage_low"]
        assert stub.last_json(bridge.alerts_topic)["alerts"] == ["voltage_low"]

    def test_first_frame_without_latch_skips_auto_voltage_alert(
        self, make_config: MakeConfig
    ) -> None:
        bridge = self._bridge(make_config(), StubPublisher())
        assert bridge.check_alerts({"voltage": 5.0}) == []


class FakePersistence:
    def __init__(self) -> None:
        self.available = True
        self.inserts: list[tuple[str, dict[str, Any]]] = []
        self.cleanups: list[int] = []

    def insert(self, data: dict[str, Any], device_id: str = "") -> bool:
        self.inserts.append((device_id, data))
        return True

    def cleanup_old_data(self, retention_days: int) -> int:
        self.cleanups.append(retention_days)
        return 0


class TestPersistenceHook:
    def test_handle_data_persists_merged_values_on_interval(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(db_write_interval=60, db_cleanup_interval=60)
        spec = build_device_specs(config)[0]
        persistence = FakePersistence()
        bridge = DeviceBridge(
            spec,
            config,
            StubPublisher(),  # type: ignore[arg-type]
            persistence,  # type: ignore[arg-type]
        )
        bridge.state.last_cleanup_time = time.monotonic()
        bridge.handle_data({"voltage": 12.0, "soc": 80.0})
        bridge.handle_data({"voltage": 12.1, "soc": 79.0})
        assert len(persistence.inserts) == 1
        device_id, merged = persistence.inserts[0]
        assert device_id == spec.device_id
        assert merged["voltage"] == 12.0
        assert merged["soc"] == 80.0
        # Force the interval to elapse and check cleanup runs too.
        bridge.state.last_persist_time = time.monotonic() - 120
        bridge.state.last_cleanup_time = time.monotonic() - 120
        bridge.handle_data({"voltage": 12.2, "soc": 78.0})
        assert len(persistence.inserts) == 2
        assert persistence.cleanups == [config.db_retention_days]

    def test_first_sample_persists_with_fresh_monotonic_clock(
        self, make_config: MakeConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("km140f_app.bridge.time.monotonic", lambda: 5.0)
        config = make_config(db_write_interval=60, db_cleanup_interval=60)
        spec = build_device_specs(config)[0]
        persistence = FakePersistence()
        bridge = DeviceBridge(
            spec,
            config,
            StubPublisher(),  # type: ignore[arg-type]
            persistence,  # type: ignore[arg-type]
        )
        bridge.state.last_persist_time = 0.0
        bridge.state.last_cleanup_time = 0.0
        bridge.handle_data({"voltage": 12.0, "soc": 80.0})
        assert len(persistence.inserts) == 1
        assert persistence.cleanups == [config.db_retention_days]


class FakeStopEvent:
    def __init__(self) -> None:
        self._set = False
        self.waits: list[float] = []

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True

    def wait(self, timeout: float) -> bool:
        self.waits.append(timeout)
        return False


class RetryBridge(DeviceBridge):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.calls = 0

    def _stream(self) -> None:
        self.calls += 1
        if self.calls >= 6:
            self._stop_event.set()
            return
        if self.calls in (3, 5):
            self._session_got_data = True
        raise ConnectionError("boom")


class TestReconnectBackoff:
    def test_backoff_resets_after_successful_data_flow(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(reconnect_delay=5, max_reconnect_delay=300)
        spec = build_device_specs(config)[0]
        bridge = RetryBridge(
            spec,
            config,
            StubPublisher(),
        )
        fake_event = FakeStopEvent()
        bridge._stop_event = fake_event  # type: ignore[assignment]
        bridge._run()
        assert fake_event.waits == [5, 10, 5, 10, 5]
        assert bridge.calls == 6


class TestManager:
    def test_multi_device_discovery_and_availability(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(
            monitor_hosts=("10.0.0.1", "10.0.0.2"),
            device_id="battery",
            device_name="Battery",
        )
        manager = BridgeManager(config)
        stub = StubPublisher()
        bridges = [
            DeviceBridge(spec, config, stub)  # type: ignore[arg-type]
            for spec in build_device_specs(config)
        ]
        manager.bridges = bridges
        bridges[0].state.tcp_connected = True
        manager._on_mqtt_connected(stub)  # type: ignore[arg-type]
        topics = [topic for topic, _payload, _retain in stub.messages]
        assert "homeassistant/device/battery/config" in topics
        assert "homeassistant/device/battery_2/config" in topics
        assert ("battery/availability", "online", True) in stub.messages
        assert ("battery_2/availability", "offline", True) in stub.messages
        assert stub.messages[-1] == ("battery/bridge/availability", "online", True)
        # HA birth republishes discovery and reconciles both devices, including
        # resetting an offline device, before declaring the bridge online.
        stub.messages.clear()
        manager._on_ha_birth(stub)  # type: ignore[arg-type]
        topics = [topic for topic, _payload, _retain in stub.messages]
        assert "homeassistant/device/battery/config" in topics
        assert "homeassistant/device/battery_2/config" in topics
        assert ("battery/availability", "online", True) in stub.messages
        assert ("battery_2/availability", "offline", True) in stub.messages
        assert stub.messages[-1] == ("battery/bridge/availability", "online", True)

    def test_mqtt_connect_resets_stale_device_availability_before_bridge_online(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(
            monitor_hosts=("10.0.0.1", "10.0.0.2"),
            device_id="battery",
        )
        manager = BridgeManager(config)
        stub = StubPublisher()
        bridges = [
            DeviceBridge(spec, config, stub)  # type: ignore[arg-type]
            for spec in build_device_specs(config)
        ]
        bridges[0].state.tcp_connected = True
        bridges[1].state.tcp_connected = False
        manager.bridges = bridges
        manager._on_mqtt_connected(stub)  # type: ignore[arg-type]
        availability_messages = [
            message for message in stub.messages if message[0].endswith("/availability")
        ]
        assert availability_messages == [
            ("battery/availability", "online", True),
            ("battery_2/availability", "offline", True),
            ("battery/bridge/availability", "online", True),
        ]

    def test_snapshot_reports_health_and_metrics(self, make_config: MakeConfig) -> None:
        config = make_config()
        manager = BridgeManager(config)
        stub = StubPublisher()
        bridge = DeviceBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        bridge.state.tcp_connected = True
        bridge.state.last_published_values = {"voltage": 12.0}
        bridge.state.metrics["tcp_reconnects"] = 1
        manager.bridges = [bridge]
        manager.publisher = stub  # type: ignore[assignment]
        snap = manager.snapshot()
        assert snap["healthy"] is True
        assert snap["mqtt_connected"] is True
        assert snap["devices"][0]["device_id"] == "junctek_km140f"
        assert snap["devices"][0]["last_published_values"]["voltage"] == 12.0
        bridge.state.tcp_connected = False
        assert manager.snapshot()["healthy"] is False

    def test_snapshot_without_publisher(self, make_config: MakeConfig) -> None:
        manager = BridgeManager(make_config())
        snap = manager.snapshot()
        assert snap["healthy"] is False
        assert snap["mqtt_connected"] is False
        assert snap["devices"] == []

    def test_reload_rejects_invalid_environment(self, make_config: MakeConfig) -> None:
        manager = BridgeManager(make_config(device_name="Original"))
        assert manager.reload({"MONITOR_PORT": "not-a-port"}) is False
        assert manager.config.device_name == "Original"

    def test_reload_updates_config_when_not_started(
        self, make_config: MakeConfig
    ) -> None:
        manager = BridgeManager(make_config(device_name="Original"))
        assert (
            manager.reload({"DEVICE_NAME": "Updated", "MONITOR_PORT": "8899"}) is True
        )
        assert manager.config.device_name == "Updated"

    def test_reload_without_environ_reads_ha_options(
        self, make_config: MakeConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        manager = BridgeManager(make_config(device_name="Original"))
        monkeypatch.setattr(
            "km140f_app.manager.load_runtime_environ",
            lambda: {"DEVICE_NAME": "From HA options", "MONITOR_PORT": "8899"},
        )
        assert manager.reload() is True
        assert manager.config.device_name == "From HA options"

    def test_reload_fails_safely_when_options_cannot_be_read(
        self, make_config: MakeConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        manager = BridgeManager(make_config(device_name="Original"))

        def fail() -> dict[str, str]:
            raise ValueError("bad /data/options.json")

        monkeypatch.setattr("km140f_app.manager.load_runtime_environ", fail)
        assert manager.reload() is False
        assert manager.config.device_name == "Original"

    def test_reload_marks_old_bridge_and_availability_offline(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(
            monitor_hosts=("10.0.0.1",),
            device_id="battery",
        )
        manager = BridgeManager(config)
        stub = StubPublisher()
        bridge = DeviceBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        bridge.state.tcp_connected = True
        manager.bridges = [bridge]
        manager.publisher = stub  # type: ignore[assignment]
        assert (
            manager.reload({"DEVICE_ID": "new_battery", "MONITOR_HOST": "10.0.0.2"})
            is True
        )
        assert manager.config.device_id == "new_battery"
        assert manager.bridges == []
        assert stub.connected is False
        assert ("battery/availability", "offline", True) in stub.messages
        assert ("battery/bridge/availability", "offline", True) in stub.messages

    def test_reload_keeps_running_components_when_rebuild_fails(
        self, make_config: MakeConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from km140f_app import manager as manager_module

        config = make_config(
            monitor_hosts=("10.0.0.1",),
            device_id="battery",
        )
        manager = BridgeManager(config)
        manager._started = True
        stub = StubPublisher()
        bridge = DeviceBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        bridge.state.tcp_connected = True
        manager.bridges = [bridge]
        manager.publisher = stub  # type: ignore[assignment]

        class FailingPublisher:
            def __init__(self, config: Config) -> None:
                raise RuntimeError(f"invalid TLS configuration for {config.device_id}")

        monkeypatch.setattr(manager_module, "MqttPublisher", FailingPublisher)
        assert (
            manager.reload({"DEVICE_ID": "new_battery", "MONITOR_HOST": "10.0.0.2"})
            is False
        )
        assert manager.config.device_id == "battery"
        assert manager.bridges == [bridge]
        assert manager.publisher is stub
        assert stub.connected is True
        assert not any(payload == "offline" for _t, payload, _r in stub.messages)

    def test_reload_restores_previous_components_when_start_fails(
        self, make_config: MakeConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = make_config(
            monitor_hosts=("10.0.0.1",),
            device_id="battery",
        )
        manager = BridgeManager(config)
        manager._started = True
        stub = StubPublisher()
        bridge = DeviceBridge(
            build_device_specs(config)[0],
            config,
            stub,  # type: ignore[arg-type]
        )
        manager.bridges = [bridge]
        manager.publisher = stub  # type: ignore[assignment]
        start_calls = 0

        def flaky_start(*args: Any) -> None:
            nonlocal start_calls
            start_calls += 1
            if start_calls == 1:
                raise RuntimeError("new components failed to start")

        monkeypatch.setattr(manager, "_start_components_locked", flaky_start)
        assert (
            manager.reload({"DEVICE_ID": "new_battery", "MONITOR_HOST": "10.0.0.2"})
            is False
        )
        assert start_calls == 2
        assert manager.config.device_id == "battery"
        assert manager.bridges
        assert manager.publisher is not None

    def _patch_wiring(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
        from km140f_app import manager as manager_module

        created: list[tuple[str, str]] = []

        class FakePersistence:
            available = True

            def __init__(self, db_path: str, default_device_id: str = "") -> None:
                created.append((db_path, default_device_id))

        class FakePublisher:
            connected = False

            def __init__(self, config: Config) -> None:
                self.config = config

            def set_handlers(self, **handlers: Any) -> None:
                pass

            def start(self) -> None:
                pass

            def stop(self) -> None:
                pass

            def publish(self, *args: Any, **kwargs: Any) -> bool:
                return True

            def snapshot(self) -> dict[str, Any]:
                return {"connected": False, "buffer_size": 0, "metrics": {}}

        class FakeBridge:
            def __init__(
                self, spec: Any, config: Config, publisher: Any, persistence: Any
            ) -> None:
                self.spec = spec
                self.persistence = persistence

            def start(self) -> None:
                pass

            def stop(self) -> None:
                pass

            def publish_diagnostics(self, force: bool = False) -> None:
                pass

            def is_tcp_connected(self) -> bool:
                return False

        monkeypatch.setattr(manager_module, "DataPersistence", FakePersistence)
        monkeypatch.setattr(manager_module, "MqttPublisher", FakePublisher)
        monkeypatch.setattr("km140f_app.bridge.DeviceBridge", FakeBridge)
        return created

    def test_manager_passes_primary_spec_id_to_persistence(
        self,
        make_config: MakeConfig,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        created = self._patch_wiring(monkeypatch)
        config = make_config(
            enable_persistence=True,
            db_path=str(tmp_path / "km140f.db"),
            device_id="battery",
        )
        manager = BridgeManager(config)
        monkeypatch.setattr(manager, "_start_diagnostics_locked", lambda: None)
        manager._build_locked()
        assert created == [(str(tmp_path / "km140f.db"), "battery")]

    def test_manager_passes_primary_override_id_to_persistence(
        self,
        make_config: MakeConfig,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        from km140f_app.config import DeviceOverride

        created = self._patch_wiring(monkeypatch)
        config = make_config(
            enable_persistence=True,
            db_path=str(tmp_path / "km140f.db"),
            device_id="battery",
            device_overrides=(
                DeviceOverride(host="192.168.0.204", device_id="primary_override"),
            ),
        )
        manager = BridgeManager(config)
        monkeypatch.setattr(manager, "_start_diagnostics_locked", lambda: None)
        manager._build_locked()
        assert created == [(str(tmp_path / "km140f.db"), "primary_override")]


class TestMqttOrdering:
    def test_publish_success_discards_older_buffered_value(
        self, make_config: MakeConfig
    ) -> None:
        client = FakeClient()
        publisher = MqttPublisher(make_config(), client=cast(Any, client))
        assert publisher.publish("t/state", "old", retain=True) is False
        publisher._connected = True
        assert publisher.publish("t/state", "new", retain=True) is True
        assert client.published == [("t/state", "new", True)]
        assert publisher.snapshot()["buffer_size"] == 0
        # Flushing does not resurrect the superseded payload.
        publisher.flush()
        assert client.published == [("t/state", "new", True)]

    def test_bridge_will_uses_bridge_availability_topic(
        self, make_config: MakeConfig
    ) -> None:
        from km140f_app.mqtt import build_mqtt_client

        config = make_config(device_id="battery")
        client = build_mqtt_client(config)
        assert client._will_topic == b"battery/bridge/availability"
        assert client._will_payload == b"offline"
        assert client._will_retain is True


class TestAlertCorrectness:
    def _bridge(self, config: Config, publisher: StubPublisher) -> DeviceBridge:
        return DeviceBridge(
            build_device_specs(config)[0],
            config,
            publisher,  # type: ignore[arg-type]
        )

    def test_energy_frame_does_not_clear_battery_alerts(
        self, make_config: MakeConfig
    ) -> None:
        bridge = self._bridge(make_config(alert_soc_min=20.0), StubPublisher())
        bridge.handle_data({"voltage": 52.0, "soc": 15.0}, "battery")
        assert bridge.state.alert_state == "alert"
        assert "soc_low" in bridge.state.active_alerts
        bridge.handle_data({"charge_kwh": 1.5, "discharge_kwh": 2.5}, "energy")
        assert bridge.state.alert_state == "alert"
        assert "soc_low" in bridge.state.active_alerts
        bridge.handle_data({"voltage": 52.0, "soc": 90.0}, "battery")
        assert bridge.state.alert_state == "ok"
        assert bridge.state.active_alerts == []

    def test_soc_hysteresis_requires_recovery_threshold(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(alert_soc_min=20.0, alert_soc_recovery=25.0)
        bridge = self._bridge(config, StubPublisher())
        assert bridge.check_alerts({"soc": 15.0}) == ["soc_low"]
        assert bridge.check_alerts({"soc": 21.0}) == ["soc_low"]
        assert bridge.check_alerts({"soc": 24.9}) == ["soc_low"]
        assert bridge.check_alerts({"soc": 25.0}) == []

    def test_voltage_hysteresis_requires_recovery_margin(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(
            alert_voltage_min=11.0,
            alert_voltage_max=14.5,
            alert_voltage_hysteresis=0.5,
        )
        bridge = self._bridge(config, StubPublisher())
        assert bridge.check_alerts({"voltage": 10.8}) == ["voltage_low"]
        assert bridge.check_alerts({"voltage": 11.2}) == ["voltage_low"]
        assert bridge.check_alerts({"voltage": 11.5}) == []

    def test_lifepo4_chemistry_and_nominal_override(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(battery_chemistry="lifepo4", nominal_voltage=12.0)
        bridge = self._bridge(config, StubPublisher())
        bridge.update_voltage_class(12.8)
        assert bridge.state.nominal_voltage == 12.0
        assert (bridge.state.volts_min, bridge.state.volts_max) == (10.0, 14.6)
        assert bridge.check_alerts({"voltage": 9.9}) == ["voltage_low"]
        assert bridge.check_alerts({"voltage": 14.7}) == ["voltage_high"]

    def test_per_device_override_changes_alert_thresholds(
        self, make_config: MakeConfig
    ) -> None:
        from km140f_app.config import DeviceOverride

        config = make_config(
            monitor_hosts=("10.0.0.1", "10.0.0.2"),
            alert_soc_min=20.0,
            alert_soc_recovery=25.0,
            device_overrides=(
                DeviceOverride(
                    host="10.0.0.2",
                    device_name="Second",
                    alert_soc_min=30.0,
                    alert_soc_recovery=35.0,
                    nominal_voltage=24.0,
                    battery_chemistry="lifepo4",
                ),
            ),
        )
        specs = build_device_specs(config)
        stub = StubPublisher()
        bridge = DeviceBridge(specs[1], config, stub)  # type: ignore[arg-type]
        assert bridge.snapshot()["battery_chemistry"] == "lifepo4"
        assert bridge.check_alerts({"voltage": 26.0, "soc": 28.0}) == ["soc_low"]
        assert bridge.check_alerts({"voltage": 26.0, "soc": 34.0}) == ["soc_low"]
        assert bridge.check_alerts({"voltage": 26.0, "soc": 36.0}) == []
        assert bridge.state.nominal_voltage == 24.0
        assert (bridge.state.volts_min, bridge.state.volts_max) == (20.0, 29.2)

    def test_diagnostics_payload_and_connection_quality(
        self, make_config: MakeConfig
    ) -> None:
        stub = StubPublisher()
        bridge = self._bridge(make_config(), stub)
        bridge.state.tcp_connected = True
        bridge.state.metrics["frames_received"] = 9
        bridge.state.metrics["frames_invalid"] = 1
        bridge.publish_diagnostics(force=True)
        payload = stub.last_json(bridge.diagnostics_topic)
        assert payload["monitor_connected"] == 1
        assert payload["connection_quality"] == 90.0
        assert payload["frames_received"] == 9
        assert payload["frames_invalid"] == 1
        assert payload["database_available"] == 0
        assert bridge.snapshot()["connection_quality"] == 90.0

    def test_diagnostics_interval_throttles_publishing(
        self, make_config: MakeConfig
    ) -> None:
        stub = StubPublisher()
        bridge = self._bridge(make_config(diagnostics_interval=30), stub)
        bridge.publish_diagnostics()
        bridge.publish_diagnostics()
        assert len(stub.payloads_for(bridge.diagnostics_topic)) == 1
        bridge.publish_diagnostics(force=True)
        assert len(stub.payloads_for(bridge.diagnostics_topic)) == 2


class TestBridgeAvailability:
    def test_manager_publishes_bridge_online_and_offline(
        self, make_config: MakeConfig
    ) -> None:
        config = make_config(
            monitor_hosts=("10.0.0.1", "10.0.0.2"),
            device_id="battery",
        )
        manager = BridgeManager(config)
        stub = StubPublisher()
        bridges = [
            DeviceBridge(spec, config, stub)  # type: ignore[arg-type]
            for spec in build_device_specs(config)
        ]
        manager.bridges = bridges
        manager._on_mqtt_connected(stub)  # type: ignore[arg-type]
        topics = [topic for topic, _payload, _retain in stub.messages]
        assert "battery/bridge/availability" in topics
        assert "battery/diagnostics" in topics
        assert "battery_2/diagnostics" in topics
        manager.publisher = stub  # type: ignore[assignment]
        manager.shutdown()
        assert (
            "battery/bridge/availability",
            "offline",
            True,
        ) in stub.messages
        assert ("battery/availability", "offline", True) in stub.messages
        assert ("battery_2/availability", "offline", True) in stub.messages

    def test_mqtt_connect_defers_buffer_flush_until_reconciliation_completes(
        self, make_config: MakeConfig
    ) -> None:
        class DummyResult:
            rc = 0

        class RecordingClient:
            def __init__(self) -> None:
                self.published: list[tuple[str, str, bool]] = []
                self.on_connect: Any = None
                self.on_disconnect: Any = None
                self.on_message: Any = None

            def publish(
                self, topic: str, payload: str, retain: bool = False
            ) -> DummyResult:
                self.published.append((topic, payload, retain))
                return DummyResult()

            def subscribe(self, topic: str, qos: int = 0) -> None:
                del topic, qos

        config = make_config(
            monitor_hosts=("10.0.0.1", "10.0.0.2"),
            device_id="battery",
            enable_persistence=False,
        )
        client = RecordingClient()
        publisher = MqttPublisher(config, client=client)  # type: ignore[arg-type]
        manager = BridgeManager(config)
        manager.publisher = publisher
        manager.bridges = [
            DeviceBridge(spec, config, publisher) for spec in build_device_specs(config)
        ]
        publisher.set_handlers(
            on_connected=manager._on_mqtt_connected,
            on_birth=manager._on_ha_birth,
        )

        # Buffer a stale online availability and a state payload while offline.
        publisher.publish("battery_2/availability", "online", retain=True)
        publisher.publish("battery_2/state", json.dumps({"voltage": 52.0}), retain=True)

        publisher._handle_connect(client, None, None, 0)  # type: ignore[arg-type]

        topics = [topic for topic, _payload, _retain in client.published]
        # Stale buffered availability must be superseded by reconciliation, never sent.
        assert ("battery_2/availability", "online", True) not in client.published
        assert ("battery_2/availability", "offline", True) in client.published
        # Both discovery configs and bridge availability precede buffered state flush.
        assert topics.index("homeassistant/device/battery/config") < topics.index(
            "battery_2/state"
        )
        assert topics.index("homeassistant/device/battery_2/config") < topics.index(
            "battery_2/state"
        )
        assert topics.index("battery/bridge/availability") < topics.index(
            "battery_2/state"
        )


def test_unexpected_error_does_not_end_the_bridge_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = Config(reconnect_delay=1)
    bridge = DeviceBridge(build_device_specs(config)[0], config, MagicMock())
    calls: list[int] = []

    def stream() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OverflowError("bad frame")
        bridge._stop_event.set()

    monkeypatch.setattr(bridge, "_stream", stream)
    monkeypatch.setattr(bridge._stop_event, "wait", lambda _delay: False)
    bridge._run()
    assert len(calls) == 2
    assert bridge.state.last_error == "bad frame"

"""Tests for Home Assistant MQTT discovery payload construction."""

from __future__ import annotations

import json
from typing import Any

from km140f_app.discovery import (
    ALERT_STATE_SENSOR,
    DIAGNOSTIC_SENSORS,
    build_device_discovery,
    discovery_topic,
    legacy_alert_discovery_topic,
    publish_discovery,
)


def _components(payload: dict[str, Any]) -> dict[str, Any]:
    comps = payload["cmps"]
    assert isinstance(comps, dict)
    return comps


class TestDiscoveryPayload:
    def test_all_components_have_unique_ids(self) -> None:
        payload = build_device_discovery("dev1", "Dev 1", "1.2.3")
        ids = [c["unique_id"] for c in _components(payload).values()]
        assert len(ids) == len(set(ids))

    def test_alert_state_declared_once_with_dedicated_topic(self) -> None:
        payload = build_device_discovery("dev1", "Dev 1", "1.0")
        alert = _components(payload)["alert_state"]
        assert alert["state_topic"] == "dev1/alert_state"
        assert alert["unique_id"] == "dev1_alert_state"
        assert alert["device_class"] == "enum"
        assert alert["options"] == ["ok", "alert"]
        # Plain string payload; no JSON value_template must be applied.
        assert "value_template" not in alert

    def test_other_components_use_unified_state_topic(self) -> None:
        from km140f_app.discovery import DIAGNOSTIC_SENSORS

        payload = build_device_discovery("dev1", "Dev 1", "1.0")
        diagnostic_ids = {sensor["uid"] for sensor in DIAGNOSTIC_SENSORS}
        for uid, component in _components(payload).items():
            if uid == "alert_state":
                continue
            if uid in diagnostic_ids:
                assert component["state_topic"] == "dev1/diagnostics"
                assert component["entity_category"] == "diagnostic"
            else:
                assert component["state_topic"] == "dev1/state"

    def test_set_capacity_is_diagnostic(self) -> None:
        comps = _components(build_device_discovery("dev1", "Dev 1", "1.0"))
        assert comps["set_capacity"]["entity_category"] == "diagnostic"

    def test_live_measurements_are_not_diagnostic(self) -> None:
        comps = _components(build_device_discovery("dev1", "Dev 1", "1.0"))
        for uid in ("voltage", "current", "power", "soc"):
            assert "entity_category" not in comps[uid]

    def test_status_is_enum_with_options(self) -> None:
        comps = _components(build_device_discovery("dev1", "Dev 1", "1.0"))
        status = comps["status"]
        assert status["device_class"] == "enum"
        assert status["options"] == ["Charging", "Discharging"]

    def test_device_info_and_availability(self) -> None:
        payload = build_device_discovery("dev1", "Dev 1", "2.0")
        assert payload["dev"]["identifiers"] == ["dev1"]
        assert payload["dev"]["name"] == "Dev 1"
        assert payload["dev"]["sw_version"] == "2.0"
        topics = [entry["topic"] for entry in payload["availability"]]
        assert topics == [
            "dev1/bridge/availability",
            "dev1/availability",
        ]
        assert payload["state_topic"] == "dev1/state"

    def test_multiple_devices_have_distinct_identities(self) -> None:
        first = build_device_discovery("battery", "Battery", "1.0")
        second = build_device_discovery("battery_2", "Battery 2", "1.0")
        first_ids = {c["unique_id"] for c in _components(first).values()}
        second_ids = {c["unique_id"] for c in _components(second).values()}
        assert first_ids.isdisjoint(second_ids)

    def test_diagnostic_entities_present(self) -> None:
        from km140f_app.discovery import DIAGNOSTIC_SENSORS

        comps = _components(build_device_discovery("dev1", "Dev 1", "1.0"))
        for sensor in DIAGNOSTIC_SENSORS:
            component = comps[sensor["uid"]]
            assert component["state_topic"] == "dev1/diagnostics"
            assert component["entity_category"] == "diagnostic"
            assert component["unique_id"] == f"dev1_{sensor['uid']}"

    def test_shared_bridge_availability_topic_for_secondary_devices(self) -> None:
        payload = build_device_discovery(
            "battery_2", "Battery 2", "1.0", bridge_device_id="battery"
        )
        topics = [entry["topic"] for entry in payload["availability"]]
        assert topics == [
            "battery/bridge/availability",
            "battery_2/availability",
        ]


class TestPublishDiscovery:
    def test_publishes_device_config_and_clears_legacy_topic(self) -> None:
        sent: list[tuple[str, str, bool]] = []

        def publish(topic: str, payload: str, retain: bool) -> bool:
            sent.append((topic, payload, retain))
            return True

        publish_discovery(publish, "dev1", "Dev 1", "1.0")
        assert len(sent) == 2
        topic, payload, retain = sent[0]
        assert topic == discovery_topic("dev1")
        assert retain is True
        data = json.loads(payload)
        assert "alert_state" in data["cmps"]
        legacy_topic, legacy_payload, legacy_retain = sent[1]
        assert legacy_topic == legacy_alert_discovery_topic("dev1")
        assert legacy_payload == ""
        assert legacy_retain is True

    def test_alert_sensor_definition_is_reused(self) -> None:
        assert ALERT_STATE_SENSOR["uid"] == "alert_state"

    def test_json_templates_use_undefined_safe_get_lookup(self) -> None:
        comps = _components(build_device_discovery("dev1", "Dev 1", "1.0"))
        for uid, component in comps.items():
            if uid == "alert_state":
                assert "value_template" not in component
                continue
            template = component["value_template"]
            assert template.startswith("{{ value_json.get('")
            assert template.endswith("') }}")


def test_sensors_require_bridge_and_monitor_but_diagnostics_only_bridge() -> None:
    payload = build_device_discovery("dev_2", "Dev", "1", "dev")
    topics = [entry["topic"] for entry in payload["availability"]]
    assert payload["availability_mode"] == "all"
    assert topics == ["dev/bridge/availability", "dev_2/availability"]
    for uid, component in payload["cmps"].items():
        if uid in {sensor["uid"] for sensor in DIAGNOSTIC_SENSORS}:
            assert [a["topic"] for a in component["availability"]] == topics[:1]
        else:
            assert "availability" not in component

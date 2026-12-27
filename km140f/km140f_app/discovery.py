"""Home Assistant MQTT discovery payloads and topic names."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

# Sensor definitions that are published in the unified state JSON on
# ``<device_id>/state``. Alert State is intentionally NOT in this list: it has
# its own retained topic and state transition, so it is added separately by
# build_device_discovery().
SENSORS: list[dict[str, Any]] = [
    {
        "uid": "voltage",
        "name": "Voltage",
        "key": "voltage",
        "unit": "V",
        "device_class": "voltage",
        "state_class": "measurement",
        "precision": 2,
    },
    {
        "uid": "current",
        "name": "Current",
        "key": "current",
        "unit": "A",
        "device_class": "current",
        "state_class": "measurement",
        "precision": 2,
    },
    {
        "uid": "power",
        "name": "Power",
        "key": "power",
        "unit": "W",
        "device_class": "power",
        "state_class": "measurement",
        "precision": 2,
    },
    {
        "uid": "remaining_capacity",
        "name": "Remaining Capacity",
        "key": "remaining_capacity",
        "unit": "Ah",
        "icon": "mdi:battery-charging",
        "state_class": "measurement",
        "precision": 3,
    },
    {
        "uid": "time_remaining",
        "name": "Time Remaining",
        "key": "time_remaining",
        "unit": "min",
        "device_class": "duration",
        "state_class": "measurement",
        "precision": 0,
    },
    {
        "uid": "nominal_voltage",
        "name": "Nominal Voltage",
        "key": "nominal_voltage",
        "unit": "V",
        "icon": "mdi:sine-wave",
        "state_class": "measurement",
        "precision": 0,
    },
    {
        "uid": "set_capacity",
        "name": "Set Capacity",
        "key": "set_capacity",
        "unit": "Ah",
        "icon": "mdi:battery-charging-100",
        "state_class": "measurement",
        "precision": 1,
        # Configuration value rather than a live measurement. Change it on the
        # monitor itself; this entity only reflects what the device reports.
        "entity_category": "diagnostic",
    },
    {
        "uid": "soc",
        "name": "State of Charge",
        "key": "soc",
        "unit": "%",
        "device_class": "battery",
        "state_class": "measurement",
        "precision": 1,
    },
    {
        "uid": "charge_kwh",
        "name": "Total Energy Charged",
        "key": "charge_kwh",
        "unit": "kWh",
        "device_class": "energy",
        "state_class": "total_increasing",
        "precision": 3,
    },
    {
        "uid": "discharge_kwh",
        "name": "Total Energy Discharged",
        "key": "discharge_kwh",
        "unit": "kWh",
        "device_class": "energy",
        "state_class": "total_increasing",
        "precision": 3,
    },
]

TEXT_SENSORS: list[dict[str, Any]] = [
    {
        "uid": "status",
        "name": "Status",
        "key": "status",
        "icon": "mdi:battery-arrow-up-outline",
        "device_class": "enum",
        "options": ["Charging", "Discharging"],
    },
]

ALERT_STATE_SENSOR: dict[str, Any] = {
    "uid": "alert_state",
    "name": "Alert State",
    "key": "alert_state",
    "icon": "mdi:alert-circle-outline",
    "device_class": "enum",
    "options": ["ok", "alert"],
}

# Diagnostic entities read from the dedicated <device_id>/diagnostics JSON
# topic. They expose operational information that was previously only visible
# in the add-on log or Prometheus output.
DIAGNOSTIC_SENSORS: list[dict[str, Any]] = [
    {
        "uid": "monitor_connected",
        "name": "Monitor Connected",
        "key": "monitor_connected",
        "icon": "mdi:lan-connect",
        "precision": 0,
    },
    {
        "uid": "last_valid_reading_age",
        "name": "Last Valid Reading Age",
        "key": "last_valid_reading_age",
        "unit": "s",
        "device_class": "duration",
        "state_class": "measurement",
        "icon": "mdi:timer-outline",
        "precision": 1,
    },
    {
        "uid": "connection_quality",
        "name": "Connection Quality",
        "key": "connection_quality",
        "unit": "%",
        "state_class": "measurement",
        "icon": "mdi:signal",
        "precision": 1,
    },
    {
        "uid": "tcp_reconnects",
        "name": "TCP Reconnects",
        "key": "tcp_reconnects",
        "state_class": "total_increasing",
        "icon": "mdi:lan-disconnect",
        "precision": 0,
    },
    {
        "uid": "frames_received",
        "name": "Frames Received",
        "key": "frames_received",
        "state_class": "total_increasing",
        "icon": "mdi:counter",
        "precision": 0,
    },
    {
        "uid": "frames_invalid",
        "name": "Invalid Frames",
        "key": "frames_invalid",
        "state_class": "total_increasing",
        "icon": "mdi:alert-octagon-outline",
        "precision": 0,
    },
    {
        "uid": "mqtt_reconnects",
        "name": "MQTT Reconnects",
        "key": "mqtt_reconnects",
        "state_class": "total_increasing",
        "icon": "mdi:lan-pending",
        "precision": 0,
    },
    {
        "uid": "buffered_messages",
        "name": "Buffered Messages",
        "key": "buffered_messages",
        "state_class": "measurement",
        "icon": "mdi:email-multiple-outline",
        "precision": 0,
    },
    {
        "uid": "dropped_messages",
        "name": "Dropped Messages",
        "key": "dropped_messages",
        "state_class": "total_increasing",
        "icon": "mdi:email-remove-outline",
        "precision": 0,
    },
    {
        "uid": "database_available",
        "name": "Database Available",
        "key": "database_available",
        "icon": "mdi:database-check-outline",
        "precision": 0,
    },
    {
        "uid": "uptime",
        "name": "Add-on Uptime",
        "key": "uptime",
        "unit": "s",
        "device_class": "duration",
        "state_class": "total_increasing",
        "icon": "mdi:clock-outline",
        "precision": 0,
    },
]

HA_STATUS_TOPIC = "homeassistant/status"


def state_topic(device_id: str) -> str:
    return f"{device_id}/state"


def diagnostics_topic(device_id: str) -> str:
    return f"{device_id}/diagnostics"


def availability_topic(device_id: str) -> str:
    return f"{device_id}/availability"


def bridge_availability_topic(device_id: str) -> str:
    """Add-on-wide availability topic used by the MQTT Last Will."""
    return f"{device_id}/bridge/availability"


def alert_state_topic(device_id: str) -> str:
    return f"{device_id}/alert_state"


def alerts_topic(device_id: str) -> str:
    return f"{device_id}/alerts"


def discovery_topic(device_id: str) -> str:
    return f"homeassistant/device/{device_id}/config"


def legacy_alert_discovery_topic(device_id: str) -> str:
    """Old separate alert discovery topic; cleared because it duplicated IDs."""
    return f"homeassistant/device/{device_id}_alerts/config"


def build_component(
    sensor: dict[str, Any], device_id: str, platform: str = "sensor"
) -> dict[str, Any]:
    """Build a single MQTT discovery component config."""
    topic = sensor.get("state_topic") or state_topic(device_id)
    component: dict[str, Any] = {
        "p": platform,
        "name": sensor["name"],
        "unique_id": f"{device_id}_{sensor['uid']}",
        "state_topic": topic,
        "value_template": f"{{{{ value_json.get('{sensor['key']}') }}}}",
    }

    if sensor.get("device_class"):
        component["device_class"] = sensor["device_class"]
    if sensor.get("unit"):
        component["unit_of_measurement"] = sensor["unit"]
    if sensor.get("state_class"):
        component["state_class"] = sensor["state_class"]
    if sensor.get("icon"):
        component["icon"] = sensor["icon"]
    if sensor.get("entity_category"):
        component["entity_category"] = sensor["entity_category"]
    if sensor.get("precision") is not None:
        component["suggested_display_precision"] = sensor["precision"]
    if sensor.get("options"):
        component["options"] = list(sensor["options"])

    return component


def build_device_discovery(
    device_id: str,
    device_name: str,
    sw_version: str,
    bridge_device_id: str | None = None,
) -> dict[str, Any]:
    """Build the single device discovery payload covering all entities.

    ``bridge_device_id`` selects the add-on-wide availability topic. It is
    shared by every monitor so the single MQTT Last Will covers them all.
    """
    device_info = {
        "identifiers": [device_id],
        "name": device_name,
        "manufacturer": "Junctek",
        "model": "KM140F",
        "sw_version": sw_version,
    }
    origin_info = {
        "name": "Junctek KM140F Add-on",
        "sw_version": sw_version,
        "support_url": "https://github.com/Barlows/ha-addon-km140f/issues",
    }

    bridge_availability = {
        "topic": bridge_availability_topic(bridge_device_id or device_id),
        "payload_available": "online",
        "payload_not_available": "offline",
    }

    components: dict[str, Any] = {}
    for sensor in SENSORS:
        components[sensor["uid"]] = build_component(sensor, device_id)
    for sensor in TEXT_SENSORS:
        components[sensor["uid"]] = build_component(sensor, device_id)

    for sensor in DIAGNOSTIC_SENSORS:
        component = build_component(sensor, device_id)
        component["state_topic"] = diagnostics_topic(device_id)
        component["entity_category"] = "diagnostic"
        # Diagnostics report on the monitor, so they only require the add-on to
        # be online. Otherwise "Monitor Connected" could never show 0.
        component["availability"] = [bridge_availability]
        components[sensor["uid"]] = component

    # Alert State reads its dedicated retained topic rather than the throttled
    # sensor JSON stream, and is declared exactly once.
    alert_component = dict(ALERT_STATE_SENSOR)
    alert_component["state_topic"] = alert_state_topic(device_id)
    # The alert state payload is a plain string ("ok"/"alert"), not JSON.
    built_alert = build_component(alert_component, device_id)
    built_alert.pop("value_template", None)
    components["alert_state"] = built_alert

    return {
        "dev": device_info,
        "o": origin_info,
        "cmps": components,
        "state_topic": state_topic(device_id),
        "qos": 1,
        # Both the add-on (Last Will) and the individual monitor must be online.
        # Home Assistant defaults to "latest", where the last message wins.
        "availability_mode": "all",
        "availability": [
            bridge_availability,
            {
                "topic": availability_topic(device_id),
                "payload_available": "online",
                "payload_not_available": "offline",
            },
        ],
    }


def publish_discovery(
    publish: Callable[[str, str, bool], Any],
    device_id: str,
    device_name: str,
    sw_version: str,
    bridge_device_id: str | None = None,
) -> None:
    """Publish device discovery and clear the legacy duplicate alert config."""
    payload = build_device_discovery(
        device_id, device_name, sw_version, bridge_device_id
    )
    publish(discovery_topic(device_id), json.dumps(payload), True)
    # Remove the duplicate config left behind by older versions. Publishing an
    # empty retained payload deletes the retained discovery message in HA.
    publish(legacy_alert_discovery_topic(device_id), "", True)

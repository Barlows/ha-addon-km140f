"""Configuration loading, validation, and device spec tests."""

from __future__ import annotations

from dataclasses import replace

from conftest import Config
from km140f_app.config import build_device_specs, load_config, validate_config


class TestLoadConfig:
    def test_defaults_are_valid(self) -> None:
        config, errors = load_config({})
        assert errors == []
        assert config.monitor_hosts == ("192.168.0.204",)
        assert config.monitor_port == 8899
        assert config.sw_version == "dev"
        assert config.alert_voltage_min is None
        assert config.alert_voltage_max is None
        assert config.http_bind_host == "127.0.0.1"

    def test_custom_values(self) -> None:
        env = {
            "MONITOR_HOST": "10.0.0.5",
            "MONITOR_PORT": "9000",
            "MQTT_HOST": "broker",
            "MQTT_PORT": "1884",
            "MQTT_USER": "u",
            "MQTT_PASS": "p",
            "MQTT_USE_TLS": "yes",
            "MQTT_KEEPALIVE": "45",
            "DEVICE_ID": "km140f-main",
            "DEVICE_NAME": "Main pack",
            "BUILD_VERSION": "9.9.9",
            "POLL_C_INTERVAL": "12",
            "MAX_RECONNECT_DELAY": "120",
            "STALE_TIMEOUT": "90",
            "ENABLE_METRICS": "true",
            "ENABLE_WEB_UI": "0",
            "HTTP_BIND_HOST": "0.0.0.0",
            "ALERT_VOLTAGE_MIN": "11.5",
            "ALERT_VOLTAGE_MAX": "14.5",
            "ALERT_SOC_MIN": "25.5",
            "LOG_LEVEL": "debug",
            "LOG_FORMAT": "JSON",
        }
        config, errors = load_config(env)
        assert errors == []
        assert config.monitor_port == 9000
        assert config.mqtt_use_tls is True
        assert config.mqtt_keepalive == 45
        assert config.device_id == "km140f-main"
        assert config.sw_version == "9.9.9"
        assert config.enable_metrics is True
        assert config.enable_web_ui is False
        assert config.http_bind_host == "0.0.0.0"
        assert config.alert_voltage_min == 11.5
        assert config.alert_voltage_max == 14.5
        assert config.alert_soc_min == 25.5
        assert config.log_level == "DEBUG"
        assert config.log_format == "json"

    def test_monitor_hosts_list_deduped_and_trimmed(self) -> None:
        config, errors = load_config(
            {"MONITOR_HOSTS": " 10.0.0.1, 10.0.0.2 ,10.0.0.1, "}
        )
        assert errors == []
        assert config.monitor_hosts == ("10.0.0.1", "10.0.0.2")

    def test_empty_monitor_hosts_falls_back_to_monitor_host(self) -> None:
        config, _errors = load_config({"MONITOR_HOSTS": "", "MONITOR_HOST": "10.0.0.9"})
        assert config.monitor_hosts == ("10.0.0.9",)

    def test_unparseable_values_reported(self) -> None:
        config, errors = load_config(
            {
                "MONITOR_PORT": "abc",
                "MQTT_USE_TLS": "maybe",
                "ALERT_VOLTAGE_MIN": "low",
                "ALERT_SOC_MIN": "NaN-not",
            }
        )
        assert any("MONITOR_PORT" in e for e in errors)
        assert any("MQTT_USE_TLS" in e for e in errors)
        assert any("ALERT_VOLTAGE_MIN" in e for e in errors)
        assert any("ALERT_SOC_MIN" in e for e in errors)
        assert config.monitor_port == 8899

    def test_single_voltage_threshold_is_allowed(self) -> None:
        config, errors = load_config({"ALERT_VOLTAGE_MIN": "11.0"})
        assert errors == []
        assert config.alert_voltage_min == 11.0
        assert config.alert_voltage_max is None

    def test_battery_profile_and_hysteresis_options(self) -> None:
        config, errors = load_config(
            {
                "BATTERY_CHEMISTRY": "LiFePO4",
                "NOMINAL_VOLTAGE": "12.8",
                "BATTERY_CAPACITY_AH": "280",
                "ALERT_SOC_MIN": "20",
                "ALERT_SOC_RECOVERY": "28",
                "ALERT_VOLTAGE_HYSTERESIS": "0.5",
                "DIAGNOSTICS_INTERVAL": "15",
            }
        )
        assert errors == []
        assert config.battery_chemistry == "lifepo4"
        assert config.nominal_voltage == 12.8
        assert config.battery_capacity_ah == 280.0
        assert config.alert_soc_recovery == 28.0
        assert config.alert_voltage_hysteresis == 0.5
        assert config.diagnostics_interval == 15

    def test_device_overrides_parsed_from_json(self) -> None:
        import json

        config, errors = load_config(
            {
                "MONITOR_HOSTS": "10.0.0.1,10.0.0.2",
                "DEVICE_CONFIG": json.dumps(
                    {
                        "10.0.0.2": {
                            "device_name": "House bank",
                            "nominal_voltage": 24,
                            "battery_chemistry": "lifepo4",
                            "capacity_ah": 200,
                            "alert_soc_min": 30,
                            "alert_soc_recovery": 35,
                        }
                    }
                ),
            }
        )
        assert errors == []
        specs = build_device_specs(config)
        assert specs[1].device_name == "House bank"
        assert specs[1].nominal_voltage == 24.0
        assert specs[1].battery_chemistry == "lifepo4"
        assert specs[1].capacity_ah == 200.0
        assert specs[1].alert_soc_min == 30.0
        assert specs[1].alert_soc_recovery == 35.0

    def test_device_overrides_as_list_by_index(self) -> None:
        import json

        config, errors = load_config(
            {
                "MONITOR_HOSTS": "10.0.0.1,10.0.0.2",
                "DEVICE_CONFIG": json.dumps(
                    [
                        {"device_name": "First"},
                        {"device_name": "Second", "nominal_voltage": 48},
                    ]
                ),
            }
        )
        assert errors == []
        specs = build_device_specs(config)
        assert [spec.device_name for spec in specs] == ["First", "Second"]
        assert specs[1].nominal_voltage == 48.0

    def test_invalid_device_config_is_reported(self) -> None:
        _config, errors = load_config(
            {
                "DEVICE_CONFIG": "{not-json",
                "BATTERY_CHEMISTRY": "unobtainium",
                "NOMINAL_VOLTAGE": "0",
                "ALERT_SOC_RECOVERY": "150",
                "ALERT_VOLTAGE_HYSTERESIS": "-1",
                "DIAGNOSTICS_INTERVAL": "0",
            }
        )
        assert any("DEVICE_CONFIG" in e for e in errors)
        assert any("BATTERY_CHEMISTRY" in e for e in errors)
        assert any("NOMINAL_VOLTAGE" in e for e in errors)
        assert any("ALERT_SOC_RECOVERY" in e for e in errors)
        assert any("ALERT_VOLTAGE_HYSTERESIS" in e for e in errors)
        assert any("DIAGNOSTICS_INTERVAL" in e for e in errors)

    def test_invalid_device_override_fields_are_reported(self) -> None:
        import json

        _config, errors = load_config(
            {
                "DEVICE_CONFIG": json.dumps(
                    {
                        "10.0.0.1": {
                            "nominal_voltage": "not-a-number",
                            "battery_chemistry": "plasma",
                            "alert_soc_min": 101,
                            "alert_soc_recovery": -1,
                        }
                    }
                )
            }
        )
        assert any("nominal_voltage" in e for e in errors)
        assert any("battery_chemistry" in e for e in errors)
        assert any("alert_soc_min" in e for e in errors)
        assert any("alert_soc_recovery" in e for e in errors)

    def test_invalid_override_identity_and_capacity_are_reported(self) -> None:
        import json

        _config, errors = load_config(
            {
                "MONITOR_HOSTS": "10.0.0.1,10.0.0.2",
                "DEVICE_CONFIG": json.dumps(
                    {
                        "10.0.0.1": {
                            "device_id": "bad/id",
                            "device_name": "",
                            "capacity_ah": 0,
                        }
                    }
                ),
            }
        )
        assert any("device_id" in e and "bad/id" in e for e in errors)
        assert any("device_name" in e for e in errors)
        assert any("capacity_ah" in e for e in errors)

    def test_duplicate_effective_device_ids_are_reported(self) -> None:
        import json

        _config, errors = load_config(
            {
                "MONITOR_HOSTS": "10.0.0.1,10.0.0.2",
                "DEVICE_CONFIG": json.dumps(
                    {"10.0.0.2": {"device_id": "junctek_km140f"}}
                ),
            }
        )
        assert any("junctek_km140f" in e and "multiple monitors" in e for e in errors)


class TestValidation:
    def base(self) -> Config:
        config, errors = load_config({})
        assert errors == []
        return config

    def test_bad_ports(self) -> None:
        base = self.base()
        assert validate_config(replace(base, monitor_port=0))
        assert validate_config(replace(base, monitor_port=70000))
        assert validate_config(replace(base, mqtt_port=0))
        assert validate_config(replace(base, metrics_port=0))
        assert validate_config(replace(base, health_check_port=99999))
        assert validate_config(replace(base, web_ui_port=0))

    def test_bad_device_id_and_name(self) -> None:
        base = self.base()
        assert validate_config(replace(base, device_id=""))
        assert validate_config(replace(base, device_id="bad/id"))
        assert validate_config(replace(base, device_id="has space"))
        assert validate_config(replace(base, device_name=""))

    def test_bad_timing_values(self) -> None:
        base = self.base()
        assert validate_config(replace(base, poll_c_interval=0))
        assert validate_config(replace(base, reconnect_delay=0))
        assert validate_config(replace(base, max_reconnect_delay=1, reconnect_delay=5))
        assert validate_config(replace(base, socket_timeout=0))
        assert validate_config(replace(base, socket_timeout=20, stale_timeout=10))
        assert validate_config(replace(base, mqtt_keepalive=0))
        assert validate_config(replace(base, buffer_max_size=0))
        assert validate_config(replace(base, throttle_heartbeat_interval=0))

    def test_bad_mqtt_and_http(self) -> None:
        base = self.base()
        assert validate_config(replace(base, mqtt_host=""))
        assert validate_config(replace(base, http_bind_host=""))
        assert validate_config(replace(base, mqtt_tls_ca_cert="/nonexistent/ca.pem"))

    def test_bad_persistence_and_fallback(self) -> None:
        base = self.base()
        assert validate_config(replace(base, db_path=""))
        assert validate_config(replace(base, db_retention_days=0))
        assert validate_config(replace(base, db_write_interval=0))
        assert validate_config(replace(base, db_cleanup_interval=0))
        assert validate_config(replace(base, fallback_max_bytes=0))

    def test_bad_alert_settings(self) -> None:
        base = self.base()
        assert validate_config(replace(base, alert_soc_min=-1.0))
        assert validate_config(replace(base, alert_soc_min=101.0))
        assert validate_config(replace(base, alert_cooldown=-1))
        assert validate_config(
            replace(base, alert_voltage_min=15.0, alert_voltage_max=12.0)
        )
        assert validate_config(replace(base, alert_voltage_min=-1.0))
        assert validate_config(replace(base, alert_voltage_max=-1.0))

    def test_bad_logging(self) -> None:
        base = self.base()
        assert validate_config(replace(base, log_level="TRACE"))
        assert validate_config(replace(base, log_format="xml"))

    def test_empty_monitor_hosts(self) -> None:
        base = self.base()
        assert validate_config(replace(base, monitor_hosts=()))
        assert validate_config(replace(base, monitor_hosts=("bad host",)))


class TestDeviceSpecs:
    def test_single_device_uses_base_identity(self) -> None:
        config = Config(monitor_hosts=("10.0.0.1",))
        specs = build_device_specs(config)
        assert len(specs) == 1
        assert specs[0].device_id == config.device_id
        assert specs[0].device_name == config.device_name

    def test_multiple_devices_get_suffixes(self) -> None:
        config = Config(
            monitor_hosts=("10.0.0.1", "10.0.0.2", "10.0.0.3"),
            device_id="battery",
            device_name="Battery",
        )
        specs = build_device_specs(config)
        assert [s.host for s in specs] == ["10.0.0.1", "10.0.0.2", "10.0.0.3"]
        assert [s.device_id for s in specs] == ["battery", "battery_2", "battery_3"]
        assert [s.device_name for s in specs] == [
            "Battery",
            "Battery 2",
            "Battery 3",
        ]

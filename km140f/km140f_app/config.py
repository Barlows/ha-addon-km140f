"""Configuration loading and validation for the KM140F bridge."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

TRUE_VALUES = ("true", "1", "yes", "on")
FALSE_VALUES = ("false", "0", "no", "off", "")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_FORMATS = ("text", "json")

# MQTT topic segments and client IDs must not contain wildcards or separators.
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass(frozen=True)
class DeviceSpec:
    """Identity and network location of a single monitor."""

    host: str
    device_id: str
    device_name: str


@dataclass(frozen=True)
class Config:
    """Immutable bridge configuration, built from environment variables."""

    monitor_hosts: tuple[str, ...] = ("192.168.0.204",)
    monitor_port: int = 8899

    mqtt_host: str = "core-mosquitto"
    mqtt_port: int = 1883
    mqtt_user: str = "km140f"
    mqtt_pass: str = ""
    mqtt_use_tls: bool = False
    mqtt_tls_ca_cert: str = ""
    mqtt_keepalive: int = 60

    device_id: str = "junctek_km140f"
    device_name: str = "Junctek KM140F"
    sw_version: str = "dev"

    poll_c_interval: int = 30
    reconnect_delay: int = 5
    max_reconnect_delay: int = 300
    socket_timeout: int = 15
    stale_timeout: int = 60
    throttle_heartbeat_interval: float = 10.0
    buffer_max_size: int = 1000

    enable_metrics: bool = False
    metrics_port: int = 8080
    enable_health_check: bool = True
    health_check_port: int = 8081
    enable_web_ui: bool = True
    web_ui_port: int = 8082
    http_bind_host: str = "127.0.0.1"

    enable_persistence: bool = True
    db_path: str = "/data/km140f.db"
    db_retention_days: int = 30
    db_write_interval: int = 60
    db_cleanup_interval: int = 21600
    fallback_file_path: str = "/data/km140f_fallback.jsonl"
    fallback_max_bytes: int = 10_000_000

    enable_alerts: bool = True
    alert_voltage_min: float | None = None
    alert_voltage_max: float | None = None
    alert_soc_min: float = 20.0
    alert_cooldown: int = 300

    log_level: str = "INFO"
    log_format: str = "text"


def _env_int(env: Mapping[str, str], name: str, default: int, errors: list[str]) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        errors.append(f"{name} must be an integer, got {raw!r}")
        return default


def _env_float(
    env: Mapping[str, str], name: str, default: float, errors: list[str]
) -> float:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        errors.append(f"{name} must be a number, got {raw!r}")
        return default


def _env_optional_float(
    env: Mapping[str, str], name: str, errors: list[str]
) -> float | None:
    raw = env.get(name, "").strip()
    if raw == "":
        return None
    try:
        return float(raw)
    except ValueError:
        errors.append(f"{name} must be a number, got {raw!r}")
        return None


def _env_bool(
    env: Mapping[str, str], name: str, default: bool, errors: list[str]
) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    errors.append(f"{name} must be a boolean (true/false), got {raw!r}")
    return default


def _parse_hosts(env: Mapping[str, str]) -> tuple[str, ...]:
    hosts_raw = env.get("MONITOR_HOSTS", "").strip()
    if hosts_raw:
        hosts = [h.strip() for h in hosts_raw.split(",") if h.strip()]
    else:
        hosts = [env.get("MONITOR_HOST", "192.168.0.204").strip()]
    seen: set[str] = set()
    unique: list[str] = []
    for host in hosts:
        if host and host not in seen:
            seen.add(host)
            unique.append(host)
    return tuple(unique)


def build_device_specs(config: Config) -> list[DeviceSpec]:
    """Create one DeviceSpec per configured monitor host.

    The first monitor keeps the configured device ID and name; additional
    monitors get stable numeric suffixes so their MQTT topics and entities do
    not collide.
    """
    specs: list[DeviceSpec] = []
    for index, host in enumerate(config.monitor_hosts):
        if index == 0:
            device_id = config.device_id
            device_name = config.device_name
        else:
            suffix = index + 1
            device_id = f"{config.device_id}_{suffix}"
            device_name = f"{config.device_name} {suffix}"
        specs.append(
            DeviceSpec(host=host, device_id=device_id, device_name=device_name)
        )
    return specs


def load_config(
    environ: Mapping[str, str] | None = None,
) -> tuple[Config, list[str]]:
    """Read configuration from environment variables and validate it.

    Returns the configuration (with safe defaults for unparseable values) and a
    list of human-readable validation errors. An empty error list means the
    configuration can be used.
    """
    env = os.environ if environ is None else environ
    errors: list[str] = []

    monitor_hosts = _parse_hosts(env)
    sw_version = (env.get("BUILD_VERSION") or env.get("SW_VERSION") or "dev").strip()

    config = Config(
        monitor_hosts=monitor_hosts,
        monitor_port=_env_int(env, "MONITOR_PORT", 8899, errors),
        mqtt_host=env.get("MQTT_HOST", "core-mosquitto").strip(),
        mqtt_port=_env_int(env, "MQTT_PORT", 1883, errors),
        mqtt_user=env.get("MQTT_USER", "km140f"),
        mqtt_pass=env.get("MQTT_PASS", ""),
        mqtt_use_tls=_env_bool(env, "MQTT_USE_TLS", False, errors),
        mqtt_tls_ca_cert=env.get("MQTT_TLS_CA_CERT", "").strip(),
        mqtt_keepalive=_env_int(env, "MQTT_KEEPALIVE", 60, errors),
        device_id=env.get("DEVICE_ID", "junctek_km140f").strip(),
        device_name=env.get("DEVICE_NAME", "Junctek KM140F").strip(),
        sw_version=sw_version,
        poll_c_interval=_env_int(env, "POLL_C_INTERVAL", 30, errors),
        reconnect_delay=_env_int(env, "RECONNECT_DELAY", 5, errors),
        max_reconnect_delay=_env_int(env, "MAX_RECONNECT_DELAY", 300, errors),
        socket_timeout=_env_int(env, "SOCKET_TIMEOUT", 15, errors),
        stale_timeout=_env_int(env, "STALE_TIMEOUT", 60, errors),
        throttle_heartbeat_interval=_env_float(
            env, "THROTTLE_HEARTBEAT_INTERVAL", 10.0, errors
        ),
        buffer_max_size=_env_int(env, "BUFFER_MAX_SIZE", 1000, errors),
        enable_metrics=_env_bool(env, "ENABLE_METRICS", False, errors),
        metrics_port=_env_int(env, "METRICS_PORT", 8080, errors),
        enable_health_check=_env_bool(env, "ENABLE_HEALTH_CHECK", True, errors),
        health_check_port=_env_int(env, "HEALTH_CHECK_PORT", 8081, errors),
        enable_web_ui=_env_bool(env, "ENABLE_WEB_UI", True, errors),
        web_ui_port=_env_int(env, "WEB_UI_PORT", 8082, errors),
        http_bind_host=env.get("HTTP_BIND_HOST", "127.0.0.1").strip(),
        enable_persistence=_env_bool(env, "ENABLE_PERSISTENCE", True, errors),
        db_path=env.get("DB_PATH", "/data/km140f.db").strip(),
        db_retention_days=_env_int(env, "DB_RETENTION_DAYS", 30, errors),
        db_write_interval=_env_int(env, "DB_WRITE_INTERVAL", 60, errors),
        db_cleanup_interval=_env_int(env, "DB_CLEANUP_INTERVAL", 21600, errors),
        fallback_file_path=env.get(
            "FALLBACK_FILE_PATH", "/data/km140f_fallback.jsonl"
        ).strip(),
        fallback_max_bytes=_env_int(env, "FALLBACK_MAX_BYTES", 10_000_000, errors),
        enable_alerts=_env_bool(env, "ENABLE_ALERTS", True, errors),
        alert_voltage_min=_env_optional_float(env, "ALERT_VOLTAGE_MIN", errors),
        alert_voltage_max=_env_optional_float(env, "ALERT_VOLTAGE_MAX", errors),
        alert_soc_min=_env_float(env, "ALERT_SOC_MIN", 20.0, errors),
        alert_cooldown=_env_int(env, "ALERT_COOLDOWN", 300, errors),
        log_level=env.get("LOG_LEVEL", "INFO").strip().upper(),
        log_format=env.get("LOG_FORMAT", "text").strip().lower(),
    )

    errors.extend(validate_config(config))
    return config, errors


def validate_config(config: Config) -> list[str]:
    """Return a list of problems with the given configuration."""
    errors: list[str] = []

    if not config.monitor_hosts:
        errors.append("At least one monitor host must be configured")
    for host in config.monitor_hosts:
        if not host or any(ch.isspace() for ch in host):
            errors.append(f"Invalid monitor host: {host!r}")

    if not (1 <= config.monitor_port <= 65535):
        errors.append(
            f"MONITOR_PORT must be between 1 and 65535, got {config.monitor_port}"
        )
    if not config.mqtt_host:
        errors.append("MQTT_HOST cannot be empty")
    if not (1 <= config.mqtt_port <= 65535):
        errors.append(f"MQTT_PORT must be between 1 and 65535, got {config.mqtt_port}")
    if not (1 <= config.mqtt_keepalive <= 65535):
        errors.append(
            f"MQTT_KEEPALIVE must be between 1 and 65535, got {config.mqtt_keepalive}"
        )
    if config.mqtt_tls_ca_cert and not os.path.isfile(config.mqtt_tls_ca_cert):
        errors.append(
            f"MQTT_TLS_CA_CERT file does not exist: {config.mqtt_tls_ca_cert}"
        )

    if not config.device_id or not DEVICE_ID_RE.match(config.device_id):
        errors.append(
            "DEVICE_ID must contain only letters, digits, '-' or '_' "
            f"(got {config.device_id!r})"
        )
    if not config.device_name:
        errors.append("DEVICE_NAME cannot be empty")

    if config.poll_c_interval < 1:
        errors.append(
            f"POLL_C_INTERVAL must be at least 1 second, got {config.poll_c_interval}"
        )
    if config.reconnect_delay < 1:
        errors.append(
            f"RECONNECT_DELAY must be at least 1 second, got {config.reconnect_delay}"
        )
    if config.max_reconnect_delay < config.reconnect_delay:
        errors.append(
            "MAX_RECONNECT_DELAY must be >= RECONNECT_DELAY "
            f"({config.max_reconnect_delay} < {config.reconnect_delay})"
        )
    if config.socket_timeout < 1:
        errors.append(
            f"SOCKET_TIMEOUT must be at least 1 second, got {config.socket_timeout}"
        )
    if config.stale_timeout < config.socket_timeout:
        errors.append(
            f"STALE_TIMEOUT ({config.stale_timeout}) should be >= "
            f"SOCKET_TIMEOUT ({config.socket_timeout})"
        )
    if config.throttle_heartbeat_interval <= 0:
        errors.append("THROTTLE_HEARTBEAT_INTERVAL must be greater than 0")
    if config.buffer_max_size < 1:
        errors.append(
            f"BUFFER_MAX_SIZE must be at least 1, got {config.buffer_max_size}"
        )

    for name, port in (
        ("METRICS_PORT", config.metrics_port),
        ("HEALTH_CHECK_PORT", config.health_check_port),
        ("WEB_UI_PORT", config.web_ui_port),
    ):
        if not (1 <= port <= 65535):
            errors.append(f"{name} must be between 1 and 65535, got {port}")
    if not config.http_bind_host:
        errors.append("HTTP_BIND_HOST cannot be empty")

    if not config.db_path:
        errors.append("DB_PATH cannot be empty")
    if config.db_retention_days < 1:
        errors.append(
            f"DB_RETENTION_DAYS must be at least 1, got {config.db_retention_days}"
        )
    if config.db_write_interval < 1:
        errors.append(
            f"DB_WRITE_INTERVAL must be at least 1, got {config.db_write_interval}"
        )
    if config.db_cleanup_interval < 1:
        errors.append(
            f"DB_CLEANUP_INTERVAL must be at least 1, got {config.db_cleanup_interval}"
        )
    if config.fallback_max_bytes < 1:
        errors.append(
            f"FALLBACK_MAX_BYTES must be at least 1, got {config.fallback_max_bytes}"
        )

    if not (0.0 <= config.alert_soc_min <= 100.0):
        errors.append(
            f"ALERT_SOC_MIN must be between 0 and 100, got {config.alert_soc_min}"
        )
    if config.alert_cooldown < 0:
        errors.append(f"ALERT_COOLDOWN cannot be negative, got {config.alert_cooldown}")
    if (
        config.alert_voltage_min is not None
        and config.alert_voltage_max is not None
        and config.alert_voltage_min >= config.alert_voltage_max
    ):
        errors.append(
            "ALERT_VOLTAGE_MIN must be lower than ALERT_VOLTAGE_MAX "
            f"({config.alert_voltage_min} >= {config.alert_voltage_max})"
        )
    if config.alert_voltage_min is not None and config.alert_voltage_min < 0:
        errors.append("ALERT_VOLTAGE_MIN cannot be negative")
    if config.alert_voltage_max is not None and config.alert_voltage_max < 0:
        errors.append("ALERT_VOLTAGE_MAX cannot be negative")

    if config.log_level not in LOG_LEVELS:
        errors.append(
            f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}, got {config.log_level!r}"
        )
    if config.log_format not in LOG_FORMATS:
        errors.append(
            f"LOG_FORMAT must be one of {', '.join(LOG_FORMATS)}, got {config.log_format!r}"
        )

    return errors

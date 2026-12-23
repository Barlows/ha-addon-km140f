"""Configuration loading and validation for the KM140F bridge."""

from __future__ import annotations

import json
import math
import os
import re
import ssl
from collections.abc import Mapping
from dataclasses import dataclass

TRUE_VALUES = ("true", "1", "yes", "on")
FALSE_VALUES = ("false", "0", "no", "off", "")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_FORMATS = ("text", "json")

# MQTT topic segments and client IDs must not contain wildcards or separators.
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

BATTERY_CHEMISTRIES = ("auto", "lead_acid", "agm", "gel", "lifepo4", "lithium_ion")

OPTIONS_PATH = "/data/options.json"

# Home Assistant add-on option names use snake_case; the bridge's configuration
# loader uses environment variable names. Keep this mapping in sync with
# config.yaml so SIGHUP reloads observe saved option changes.
OPTIONS_TO_ENV: dict[str, str] = {
    "monitor_host": "MONITOR_HOST",
    "monitor_hosts": "MONITOR_HOSTS",
    "monitor_port": "MONITOR_PORT",
    "mqtt_host": "MQTT_HOST",
    "mqtt_port": "MQTT_PORT",
    "mqtt_user": "MQTT_USER",
    "mqtt_pass": "MQTT_PASS",
    "mqtt_use_tls": "MQTT_USE_TLS",
    "mqtt_tls_ca_cert": "MQTT_TLS_CA_CERT",
    "device_id": "DEVICE_ID",
    "device_name": "DEVICE_NAME",
    "poll_c_interval": "POLL_C_INTERVAL",
    "reconnect_delay": "RECONNECT_DELAY",
    "max_reconnect_delay": "MAX_RECONNECT_DELAY",
    "socket_timeout": "SOCKET_TIMEOUT",
    "stale_timeout": "STALE_TIMEOUT",
    "mqtt_keepalive": "MQTT_KEEPALIVE",
    "buffer_max_size": "BUFFER_MAX_SIZE",
    "log_level": "LOG_LEVEL",
    "log_format": "LOG_FORMAT",
    "http_bind_host": "HTTP_BIND_HOST",
    "enable_metrics": "ENABLE_METRICS",
    "metrics_port": "METRICS_PORT",
    "enable_health_check": "ENABLE_HEALTH_CHECK",
    "health_check_port": "HEALTH_CHECK_PORT",
    "enable_web_ui": "ENABLE_WEB_UI",
    "web_ui_port": "WEB_UI_PORT",
    "enable_persistence": "ENABLE_PERSISTENCE",
    "db_retention_days": "DB_RETENTION_DAYS",
    "db_write_interval": "DB_WRITE_INTERVAL",
    "enable_alerts": "ENABLE_ALERTS",
    "alert_voltage_min": "ALERT_VOLTAGE_MIN",
    "alert_voltage_max": "ALERT_VOLTAGE_MAX",
    "alert_soc_min": "ALERT_SOC_MIN",
    "alert_soc_recovery": "ALERT_SOC_RECOVERY",
    "alert_voltage_hysteresis": "ALERT_VOLTAGE_HYSTERESIS",
    "alert_cooldown": "ALERT_COOLDOWN",
    "battery_chemistry": "BATTERY_CHEMISTRY",
    "nominal_voltage": "NOMINAL_VOLTAGE",
    "battery_capacity_ah": "BATTERY_CAPACITY_AH",
    "diagnostics_interval": "DIAGNOSTICS_INTERVAL",
    "device_config": "DEVICE_CONFIG",
}

# Resolved at container start by the run script so option reloads can still
# fall back to the Supervisor-managed MQTT service when mqtt_host is empty.
SERVICE_MQTT_ENV: tuple[tuple[str, str], ...] = (
    ("KM140F_SERVICE_MQTT_HOST", "MQTT_HOST"),
    ("KM140F_SERVICE_MQTT_PORT", "MQTT_PORT"),
    ("KM140F_SERVICE_MQTT_USER", "MQTT_USER"),
    ("KM140F_SERVICE_MQTT_PASS", "MQTT_PASS"),
)


@dataclass(frozen=True)
class DeviceOverride:
    """Optional per-monitor overrides, keyed by host or configured index."""

    host: str = ""
    index: int | None = None
    device_id: str | None = None
    device_name: str | None = None
    nominal_voltage: float | None = None
    battery_chemistry: str | None = None
    capacity_ah: float | None = None
    alert_soc_min: float | None = None
    alert_soc_recovery: float | None = None


@dataclass(frozen=True)
class DeviceSpec:
    """Identity, network location, and battery profile of a single monitor."""

    host: str
    device_id: str
    device_name: str
    nominal_voltage: float | None = None
    battery_chemistry: str | None = None
    capacity_ah: float | None = None
    alert_soc_min: float | None = None
    alert_soc_recovery: float | None = None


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
    alert_soc_recovery: float = 25.0
    alert_voltage_hysteresis: float = 0.2
    alert_cooldown: int = 300

    battery_chemistry: str = "auto"
    nominal_voltage: float | None = None
    battery_capacity_ah: float | None = None
    device_overrides: tuple[DeviceOverride, ...] = ()

    diagnostics_interval: int = 30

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
        value = float(raw.strip())
    except ValueError:
        errors.append(f"{name} must be a number, got {raw!r}")
        return default
    if not math.isfinite(value):
        errors.append(f"{name} must be a finite number, got {raw!r}")
        return default
    return value


def _env_optional_float(
    env: Mapping[str, str], name: str, errors: list[str]
) -> float | None:
    raw = env.get(name, "").strip()
    if raw == "":
        return None
    try:
        value = float(raw)
    except ValueError:
        errors.append(f"{name} must be a number, got {raw!r}")
        return None
    if not math.isfinite(value):
        errors.append(f"{name} must be a finite number, got {raw!r}")
        return None
    return value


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


def _parse_device_overrides(
    env: Mapping[str, str], errors: list[str]
) -> tuple[DeviceOverride, ...]:
    """Parse the optional ``DEVICE_CONFIG`` JSON per-monitor overrides."""
    raw = env.get("DEVICE_CONFIG", "").strip()
    if not raw:
        return ()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        errors.append(f"DEVICE_CONFIG must be valid JSON: {exc.msg}")
        return ()

    entries: list[tuple[str, int | None, Mapping[str, object]]] = []
    if isinstance(data, dict):
        for key, value in data.items():
            if not isinstance(value, dict):
                errors.append(f"DEVICE_CONFIG[{key!r}] must be an object")
                continue
            index = int(key) if str(key).isdigit() else None
            entries.append((str(key), index, value))
    elif isinstance(data, list):
        for index, value in enumerate(data):
            if not isinstance(value, dict):
                errors.append(f"DEVICE_CONFIG[{index}] must be an object")
                continue
            host = str(value.get("host", ""))
            entries.append((host, index if not host else None, value))
    else:
        errors.append("DEVICE_CONFIG must be a JSON object or array")
        return ()

    def opt_float(section: Mapping[str, object], key: str, name: str) -> float | None:
        raw_value = section.get(name)
        if raw_value is None or raw_value == "":
            return None
        try:
            parsed = float(str(raw_value))
        except ValueError:
            errors.append(f"DEVICE_CONFIG[{key!r}].{name} must be a number")
            return None
        if not math.isfinite(parsed):
            errors.append(f"DEVICE_CONFIG[{key!r}].{name} must be a finite number")
            return None
        return parsed

    def opt_str(section: Mapping[str, object], name: str) -> str | None:
        raw_value = section.get(name)
        if raw_value is None:
            return None
        return str(raw_value).strip()

    overrides: list[DeviceOverride] = []
    for key, index, value in entries:
        host = str(value.get("host", key)).strip()
        chemistry = opt_str(value, "battery_chemistry")
        if chemistry == "":
            chemistry = None
        if chemistry is not None:
            chemistry = chemistry.lower()
            if chemistry not in BATTERY_CHEMISTRIES:
                errors.append(
                    f"DEVICE_CONFIG[{key!r}].battery_chemistry must be one of "
                    f"{', '.join(BATTERY_CHEMISTRIES)}"
                )
                chemistry = None

        overrides.append(
            DeviceOverride(
                host=host,
                index=index,
                device_id=opt_str(value, "device_id"),
                device_name=opt_str(value, "device_name"),
                nominal_voltage=opt_float(value, key, "nominal_voltage"),
                battery_chemistry=chemistry,
                capacity_ah=opt_float(value, key, "capacity_ah"),
                alert_soc_min=opt_float(value, key, "alert_soc_min"),
                alert_soc_recovery=opt_float(value, key, "alert_soc_recovery"),
            )
        )
    return tuple(overrides)


def build_device_specs(config: Config) -> list[DeviceSpec]:
    """Create one DeviceSpec per configured monitor host.

    The first monitor keeps the configured device ID and name; additional
    monitors get stable numeric suffixes so their MQTT topics and entities do
    not collide. Per-monitor overrides from ``DEVICE_CONFIG`` are applied by
    host first, then by configured index.
    """
    by_host = {o.host: o for o in config.device_overrides if o.host}
    by_index = {o.index: o for o in config.device_overrides if o.index is not None}
    specs: list[DeviceSpec] = []
    for index, host in enumerate(config.monitor_hosts):
        override = by_host.get(host) or by_index.get(index)
        if index == 0:
            device_id = config.device_id
            device_name = config.device_name
        else:
            suffix = index + 1
            device_id = f"{config.device_id}_{suffix}"
            device_name = f"{config.device_name} {suffix}"
        if override is not None:
            device_id = override.device_id or device_id
            device_name = override.device_name or device_name
        specs.append(
            DeviceSpec(
                host=host,
                device_id=device_id,
                device_name=device_name,
                nominal_voltage=(
                    override.nominal_voltage if override is not None else None
                ),
                battery_chemistry=(
                    override.battery_chemistry if override is not None else None
                ),
                capacity_ah=(override.capacity_ah if override is not None else None),
                alert_soc_min=(
                    override.alert_soc_min if override is not None else None
                ),
                alert_soc_recovery=(
                    override.alert_soc_recovery if override is not None else None
                ),
            )
        )
    return specs


def load_runtime_environ(
    options_path: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Merge Home Assistant add-on options over the process environment.

    In the add-on, options live in ``/data/options.json`` and can change while
    the process environment stays fixed. Missing option files are expected for
    Docker/development runs and leave the environment untouched. A present but
    unreadable or malformed options file is an error so callers fail safely.
    """
    base = dict(os.environ if environ is None else environ)
    merged = dict(base)
    path = OPTIONS_PATH if options_path is None else options_path
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return merged
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read add-on options {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(  # noqa: TRY004 - malformed options share one error path
            f"Add-on options {path} must contain a JSON object"
        )
    for option, env_name in OPTIONS_TO_ENV.items():
        if option not in data:
            continue
        value = data[option]
        if isinstance(value, bool):
            merged[env_name] = "true" if value else "false"
        elif value is None:
            merged[env_name] = ""
        elif isinstance(value, (dict, list)):
            merged[env_name] = json.dumps(value)
        else:
            merged[env_name] = str(value)

    # An empty mqtt_host means "use the Supervisor MQTT service". The run
    # script resolves its credentials into SERVICE_MQTT_ENV at startup, so do
    # not let empty/default options overwrite those resolved values.
    if "mqtt_host" in data and not str(data.get("mqtt_host") or "").strip():
        if base.get("KM140F_SERVICE_MQTT_HOST", "").strip():
            for source, target in SERVICE_MQTT_ENV:
                if source in base:
                    merged[target] = base[source]
        else:
            merged["MQTT_HOST"] = "core-mosquitto"
    return merged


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
    battery_chemistry = env.get("BATTERY_CHEMISTRY", "auto").strip().lower()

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
        alert_soc_recovery=_env_float(env, "ALERT_SOC_RECOVERY", 25.0, errors),
        alert_voltage_hysteresis=_env_float(
            env, "ALERT_VOLTAGE_HYSTERESIS", 0.2, errors
        ),
        alert_cooldown=_env_int(env, "ALERT_COOLDOWN", 300, errors),
        battery_chemistry=battery_chemistry,
        nominal_voltage=_env_optional_float(env, "NOMINAL_VOLTAGE", errors),
        battery_capacity_ah=_env_optional_float(env, "BATTERY_CAPACITY_AH", errors),
        device_overrides=_parse_device_overrides(env, errors),
        diagnostics_interval=_env_int(env, "DIAGNOSTICS_INTERVAL", 30, errors),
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
    if config.mqtt_tls_ca_cert:
        if not os.path.isfile(config.mqtt_tls_ca_cert):
            errors.append(
                f"MQTT_TLS_CA_CERT file does not exist: {config.mqtt_tls_ca_cert}"
            )
        else:
            try:
                ssl.create_default_context(cafile=config.mqtt_tls_ca_cert)
            except (OSError, ssl.SSLError, ValueError) as exc:
                errors.append(
                    "MQTT_TLS_CA_CERT is not a valid CA certificate file: "
                    f"{config.mqtt_tls_ca_cert} ({exc})"
                )

    if not config.device_id or not DEVICE_ID_RE.fullmatch(config.device_id):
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

    http_port_owners: dict[int, str] = {}
    for name, enabled, port in (
        ("METRICS_PORT", config.enable_metrics, config.metrics_port),
        ("HEALTH_CHECK_PORT", config.enable_health_check, config.health_check_port),
        ("WEB_UI_PORT", config.enable_web_ui, config.web_ui_port),
    ):
        if not enabled:
            continue
        previous = http_port_owners.get(port)
        if previous is not None:
            errors.append(
                f"{name} uses port {port}, which is already used by {previous}; "
                "enabled HTTP services must use distinct ports"
            )
        else:
            http_port_owners[port] = name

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
    if not (0.0 <= config.alert_soc_recovery <= 100.0):
        errors.append(
            "ALERT_SOC_RECOVERY must be between 0 and 100, "
            f"got {config.alert_soc_recovery}"
        )
    if config.alert_voltage_hysteresis < 0:
        errors.append(
            "ALERT_VOLTAGE_HYSTERESIS cannot be negative, "
            f"got {config.alert_voltage_hysteresis}"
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

    if config.battery_chemistry not in BATTERY_CHEMISTRIES:
        errors.append(
            f"BATTERY_CHEMISTRY must be one of {', '.join(BATTERY_CHEMISTRIES)}, "
            f"got {config.battery_chemistry!r}"
        )
    if config.nominal_voltage is not None and config.nominal_voltage <= 0:
        errors.append("NOMINAL_VOLTAGE must be greater than 0")
    if config.battery_capacity_ah is not None and config.battery_capacity_ah <= 0:
        errors.append("BATTERY_CAPACITY_AH must be greater than 0")
    if config.diagnostics_interval < 1:
        errors.append(
            f"DIAGNOSTICS_INTERVAL must be at least 1 second, "
            f"got {config.diagnostics_interval}"
        )
    for override in config.device_overrides:
        label = (
            repr(override.host)
            if override.host
            else (str(override.index) if override.index is not None else "?")
        )
        if override.device_id is not None and (
            not override.device_id or not DEVICE_ID_RE.fullmatch(override.device_id)
        ):
            errors.append(
                f"DEVICE_CONFIG[{label}].device_id must contain only letters, "
                f"digits, '-' or '_' (got {override.device_id!r})"
            )
        if override.device_name is not None and not override.device_name:
            errors.append(f"DEVICE_CONFIG[{label}].device_name cannot be empty")
        if override.nominal_voltage is not None and override.nominal_voltage <= 0:
            errors.append(f"DEVICE_CONFIG[{label}].nominal_voltage must be > 0")
        if (
            override.battery_chemistry is not None
            and override.battery_chemistry not in BATTERY_CHEMISTRIES
        ):
            errors.append(f"DEVICE_CONFIG[{label}].battery_chemistry is invalid")
        if override.capacity_ah is not None and override.capacity_ah <= 0:
            errors.append(f"DEVICE_CONFIG[{label}].capacity_ah must be > 0")
        if override.alert_soc_min is not None and not (
            0.0 <= override.alert_soc_min <= 100.0
        ):
            errors.append(f"DEVICE_CONFIG[{label}].alert_soc_min must be 0-100")
        if override.alert_soc_recovery is not None and not (
            0.0 <= override.alert_soc_recovery <= 100.0
        ):
            errors.append(f"DEVICE_CONFIG[{label}].alert_soc_recovery must be 0-100")

    seen_device_ids: set[str] = set()
    for spec in build_device_specs(config):
        if spec.device_id in seen_device_ids:
            errors.append(
                f"Effective device_id {spec.device_id!r} is used by multiple "
                "monitors; assign unique device_id overrides"
            )
        seen_device_ids.add(spec.device_id)

    if config.log_level not in LOG_LEVELS:
        errors.append(
            f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}, got {config.log_level!r}"
        )
    if config.log_format not in LOG_FORMATS:
        errors.append(
            f"LOG_FORMAT must be one of {', '.join(LOG_FORMATS)}, got {config.log_format!r}"
        )

    return errors

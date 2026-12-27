# Junctek KM140F — Home Assistant Add-on

TCP → MQTT bridge for the **Junctek KM140F** battery monitor connected via a WiFi module (port 8899).

The add-on connects to the monitor over TCP, parses the push data stream (`:A=` lines) and energy totals (`:C=` lines), and publishes everything to Home Assistant via **MQTT Discovery** — no manual entity configuration needed.

---

## Installation

1. In Home Assistant go to **Settings → Add-ons → Add-on Store**
2. Click **⋮ (three dots) → Repositories**
3. Add `https://github.com/Barlows/ha-addon-km140f`
4. Find **Junctek KM140F** in the store and click **Install**

---

## Prerequisites

- Junctek KM140F with a WiFi module (known IP address, port 8899)
- **Mosquitto** MQTT broker add-on installed and running. When `mqtt_host` is left empty, the add-on automatically uses the Supervisor-managed MQTT service credentials.

---

## Configuration

| Option | Default | Description |
| --- | --- | --- |
| `monitor_host` | `192.168.0.204` | IP address of the KM140F WiFi module |
| `monitor_hosts` | *(empty)* | Optional comma-separated list of monitor hosts for multiple devices. Overrides `monitor_host` when set. Additional devices get IDs `<device_id>_2`, `<device_id>_3`, ... |
| `monitor_port` | `8899` | TCP port (fixed by Junctek) |
| `mqtt_host` | *(empty)* | MQTT broker hostname. Leave empty to auto-detect the Supervisor MQTT service (falls back to `core-mosquitto`) |
| `mqtt_port` | `1883` | MQTT broker port (used when `mqtt_host` is set manually) |
| `mqtt_user` | *(empty)* | MQTT username (if auth enabled and not using Supervisor discovery) |
| `mqtt_pass` | *(empty)* | MQTT password |
| `mqtt_use_tls` | `false` | Enable TLS encryption for the MQTT connection |
| `mqtt_tls_ca_cert` | *(empty)* | Path to a custom CA certificate (optional; e.g. `/ssl/ca.crt` via the read-only `/ssl` mount; contents are validated at startup and reload) |
| `device_id` | `junctek_km140f` | Unique device ID (used as the MQTT topic prefix; letters, digits, `-`, `_` only) |
| `device_name` | `Junctek KM140F` | Friendly name shown in Home Assistant |
| `poll_c_interval` | `30` | How often to request `:C=` energy totals (seconds) |
| `reconnect_delay` | `5` | Initial delay between TCP reconnection attempts (seconds) |
| `max_reconnect_delay` | `300` | Maximum exponential backoff delay (seconds) |
| `socket_timeout` | `15` | TCP socket timeout (seconds) |
| `stale_timeout` | `60` | Reconnect if no data is received for this many seconds |
| `mqtt_keepalive` | `60` | MQTT keepalive interval (seconds) |
| `buffer_max_size` | `1000` | Maximum number of topics buffered while MQTT is unavailable |
| `log_level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR` |
| `log_format` | `text` | `text` or `json` structured logs |
| `http_bind_host` | `127.0.0.1` | Bind address for the health/metrics/web UI HTTP servers. Set to `0.0.0.0` to expose them on the LAN (no authentication!). IPv6 literals such as `::1` and `::` are supported. Enabled HTTP services must use distinct ports |
| `enable_metrics` | `false` | Enable Prometheus metrics on `metrics_port` |
| `metrics_port` | `8080` | Prometheus metrics port |
| `enable_health_check` | `true` | Enable the HTTP health endpoint on `health_check_port` |
| `health_check_port` | `8081` | Health check port (`/health`) |
| `enable_web_ui` | `true` | Enable the simple live web UI on `web_ui_port` |
| `web_ui_port` | `8082` | Web UI port |
| `enable_persistence` | `true` | Store historical samples in SQLite at `/data/km140f.db` |
| `db_retention_days` | `30` | Number of days of history to retain |
| `db_write_interval` | `60` | Minimum seconds between persisted samples |
| `enable_alerts` | `true` | Enable threshold alerts |
| `alert_voltage_min` | *(empty)* | Explicit low-voltage alert threshold (V). Leave empty to use auto-detected pack voltage class |
| `alert_voltage_max` | *(empty)* | Explicit high-voltage alert threshold (V). May be set independently of `alert_voltage_min` |
| `alert_soc_min` | `20.0` | Low state-of-charge alert threshold (%) |
| `alert_soc_recovery` | `25.0` | SOC (%) the battery must recover to before the low-SOC alert clears (hysteresis) |
| `alert_voltage_hysteresis` | `0.2` | Voltage margin (V) before a low/high-voltage alert clears |
| `alert_cooldown` | `300` | Seconds between repeated alert log entries |
| `battery_chemistry` | `auto` | `auto`, `lead_acid`, `agm`, `gel`, `lifepo4`, or `lithium_ion` — selects voltage threshold profile |
| `nominal_voltage` | *(empty)* | Override the nominal pack voltage (e.g. `12.8` or `24`) instead of auto-detecting. Recommended for 36 V and 48 V packs, whose voltage ranges overlap |
| `battery_capacity_ah` | *(empty)* | Optional battery capacity (Ah) metadata included in diagnostics and fallback snapshots |
| `diagnostics_interval` | `30` | Seconds between retained diagnostic payloads on `<device_id>/diagnostics` |
| `device_config` | *(empty)* | JSON per-device overrides (keyed by host or index; see below) |
| ~~`sw_version`~~ | — | *Removed in v2.3.1 — now derived from the add-on version automatically* |

Additional environment-only options for Docker/development use: `db_path`, `db_cleanup_interval`, `fallback_file_path` (default `/data/km140f_fallback.jsonl`), `fallback_max_bytes`, `throttle_heartbeat_interval`.

`device_config` accepts a JSON object keyed by monitor host (or numeric index) or a JSON array, e.g.:

```json
{"10.0.0.2": {"device_name": "House bank", "nominal_voltage": 24, "battery_chemistry": "lifepo4", "capacity_ah": 200, "alert_soc_min": 30, "alert_soc_recovery": 35}}
```

Supported per-device fields: `host`, `device_id`, `device_name`, `nominal_voltage`, `battery_chemistry`, `capacity_ah`, `alert_soc_min`, `alert_soc_recovery`.

---

## Entities created in Home Assistant

| Entity | Unit | Notes |
| --- | --- | --- |
| Voltage | V |  |
| Current | A | positive = charging, negative = discharging |
| Power | W | positive = charging, negative = discharging |
| Remaining Capacity | Ah |  |
| Time Remaining | min | to full discharge or charge (duration sensor) |
| Nominal Voltage | V | auto-detected pack size (latched after two consistent readings) |
| Alert State | — | `ok` or `alert` (dedicated retained topic `<device_id>/alert_state`) |
| Set Capacity | Ah | configured in the monitor (diagnostic entity) |
| State of Charge | % | calculated from Remaining / Set Capacity; unknown when capacity is 0 |
| Total Energy Charged | kWh | cumulative, from `:C=` |
| Total Energy Discharged | kWh | cumulative, from `:C=` |
| Status | enum | `Charging` or `Discharging` |
| Monitor Connected, Last Valid Reading Age, Connection Quality, TCP Reconnects, Frames Received/Invalid, MQTT Reconnects, Buffered/Dropped Messages, Database Available, Add-on Uptime | diagnostics | Published to retained `<device_id>/diagnostics` topic |

---

## Features

- **Automatic discovery**: Sensors are created automatically via a single MQTT device-discovery message per device
- **Recovers after HA restart**: Re-publishes discovery on the Home Assistant birth message
- **Staleness watchdog**: Automatically reconnects if no valid battery (`:A=`) data is received for `stale_timeout` seconds; malformed or energy-only traffic does not mask a dead sensor
- **Exponential backoff**: Reconnection delay increases gradually up to `max_reconnect_delay`, and resets after a healthy data session
- **MQTT TLS support**: Optional TLS encryption for secure MQTT connections; custom CA files are validated as certificate bundles at startup and reload
- **Robust parsing**: Handles `\r\n` line endings, extra fields, malformed data, and oversized unterminated lines
- **Clean shutdown**: Publishes offline status on SIGTERM/SIGINT and disconnects MQTT cleanly
- **Latest-value buffering**: While MQTT is down, the latest payload per topic is buffered and flushed on reconnect (bounded buffer); successful publishes never get overwritten by older buffered values
- **Fallback file**: If MQTT publishing fails, state snapshots are appended to a size-capped JSONL fallback file
- **Health check endpoint**: HTTP endpoint at `/health` (port 8081) with per-device connection state
- **Prometheus metrics**: Metrics at `/metrics` (port 8080, enable with `enable_metrics`)
- **Multiple device support**: Configure multiple KM140F devices via `monitor_hosts`; each gets separate MQTT topics, discovery, alerts, and DB rows
- **Structured logging**: JSON log format support via `log_format: json`
- **Configuration validation**: Validates all options at startup with helpful errors; invalid env values, malformed TLS CA files and duplicate enabled HTTP ports are reported before exiting
- **Docker healthcheck**: `HEALTHCHECK` instruction in Dockerfile
- **Automatic voltage class detection**: Alert thresholds adapt to 12 V / 24 V / 36 V / 48 V packs; thresholds stay tied to the latched class. Set `nominal_voltage` for 36 V and 48 V packs, which overlap between about 40 V and 44.5 V
- **Actionable alerts**: Stable alert keys (`voltage_low`, `voltage_high`, `soc_low`) published to MQTT, with state-change-only publishing, recovery hysteresis, chemistry-specific voltage profiles, and per-device thresholds
- **Time-accurate alerts**: Energy (`:C=`) frames are stored in history but never clear active alerts
- **Configuration hot-reload**: SIGHUP re-reads `/data/options.json` (over the process environment) and rebuilds connections; replacement components are prepared before old ones stop, invalid configuration is rejected with the old configuration kept, and failed HTTP listener changes restore the previous listeners
- **Data persistence**: SQLite storage for historical data (`db_write_interval` downsampling, 30-day retention, automatic schema migration)
- **Web UI**: Responsive dashboard at port 8082 with a telemetry card and voltage history graph per device, plus a Daily Energy table and CSV history download for each configured monitor (device names are HTML-escaped; binds localhost by default)
- **CSV history export**: Download persisted history as CSV via `/api/history.csv`; invalid `device_id` values are rejected with `400`
- **Shared bridge availability**: A single add-on-level availability topic plus per-device availability; sensors need both online, diagnostics need only the add-on, and both are reset explicitly on MQTT connect and HA restart so stale retained `online` values cannot survive an ungraceful restart
- **Alert-independent nominal voltage**: Detected or configured nominal voltage is published even when `enable_alerts` is `false`
- **Docker Compose**: Easy local development with `docker compose up`

### HTTP endpoints

All HTTP servers bind to `http_bind_host` (`127.0.0.1` by default, IPv4 or IPv6) and have no authentication. Enabled health, metrics and web UI services must use distinct ports.

- `GET /health` (port 8081) — JSON health status; returns `503` unless MQTT and all devices are connected
- `GET /metrics` (port 8080, when `enable_metrics` is enabled) — Prometheus text metrics
- `GET /` (port 8082) — live dashboard including per-device diagnostics, connection quality, voltage chart, and daily energy
- `GET /api/data` (port 8082) — latest published values keyed by device ID
- `GET /api/history?limit=100&device_id=<id>` (port 8082) — recent persisted rows (requires persistence enabled)
- `GET /api/history.csv?limit=100&device_id=<id>` (port 8082) — CSV export of persisted history
- `GET /api/energy?days=7&device_id=<id>` (port 8082) — daily charged/discharged kWh aggregated per device from cumulative totals (local calendar days, counter-reset safe)

---

## Protocol notes

The KM140F WiFi module streams data automatically without polling. Push format (confirmed by field-testing against display readings):

```
:A=<voltage*100>,<current*1000>,<direction>,<minutes>,<ah*1000>,<capacity*10>,...
:C=<charged_kwh*1000>,<discharged_kwh*1000>,...
```

Direction: `0` = discharging, `1` = charging. Values with an invalid direction are rejected.

---

## Releases

| Version | Description |
| --- | --- |
| [v2.6.4](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.6.4) | 24 V packs no longer detected as 36 V while charging, disconnected monitors stay unavailable in Home Assistant, bridge thread survives malformed frames |
| [v2.6.3](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.6.3) | Standalone Docker/Compose boot fix, `/ssl` read-only mount for custom TLS CAs, undefined-safe MQTT discovery templates, deferred reconnect buffer flush, HTTP reload recovery, non-finite float validation, `[::]` healthcheck fix |
| [v2.6.2](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.6.2) | TLS CA validation, atomic SIGHUP reload with rollback, transactional HTTP listener startup/reload, duplicate HTTP port validation, IPv6 HTTP bind support |
| [v2.6.1](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.6.1) | Reset retained availability on connect/HA restart, nominal voltage tracking with alerts disabled, CSV/API device_id and header hardening, `/data/options.json` SIGHUP reload, per-device web energy cards and CSV links, Docker image CI validation |
| [v2.6.0](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.6.0) | Alert correctness (energy frames no longer clear alerts), MQTT newest-wins ordering, shared bridge availability and reload offline cleanup, valid-frame stale detection, battery chemistry profiles, alert hysteresis, nominal-voltage/capacity overrides, per-device config validation, diagnostics entities, history graph, per-device daily energy API with reset/window handling, CSV export, connection quality, config-aware IPv6-capable healthcheck, `bridge` split into `mqtt`/`alerts`/`manager` modules |
| [v2.5.0](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.5.0) | Reliability overhaul: fixed paho v2 disconnect callback, working multi-device support, alert discovery/dedup fixes, voltage-class latching, reconnect backoff reset, metrics/fallback/reload fixes, HA MQTT service discovery, security hardening, modular package + 91% test coverage |
| [v2.4.3](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.4.3) | Fix pre-commit/CI tool version drift |
| [v2.4.2](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.4.2) | Mypy fixes in tests and CI coverage alignment |
| [v2.4.1](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.4.1) | Set Capacity moved to diagnostics |
| [v2.4.0](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.4.0) | Auto voltage class detection, actionable alerts, duration sensor |
| [v2.3.1](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.3.1) | Firmware version now tracks the actual add-on version |
| [v2.3.0](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.3.0) | HA restart recovery, DB cleanup, device discovery, doubled-name fix |
| [v2.2.3](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.2.3) | BrokenPipeError fix, 48V alert thresholds |
| [v2.2.2](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.2.2) | Type annotations for mypy compliance |
| [v2.2.1](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.2.1) | Fix pre-commit and Snyk CI workflows |
| [v2.2.0](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.2.0) | Config hot-reload, SQLite persistence, alerts, web UI, Docker Compose |
| [v2.1.1](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.1.1) | Ruff cleanup in tests |
| [v2.1.0](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.1.0) | Data buffering, health checks, metrics, multi-device support |
| [v2.0.3](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.0.3) | Docker build fix |
| [v2.0.2](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.0.2) | Reliability & developer experience |
| [v2.0.1](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.0.1) | Mypy type annotation fix |
| [v2.0.0](https://github.com/Barlows/ha-addon-km140f/releases/tag/v2.0.0) | Major improvements: staleness watchdog, exponential backoff, MQTT TLS, full config exposure, unit tests, CI/CD |
| [v1.0.0](https://github.com/Barlows/ha-addon-km140f/releases/tag/v1.0.0) | Initial release |

---

## License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.
